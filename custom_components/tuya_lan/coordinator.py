"""Coordinator: owns the device connection and distributes state."""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import protocol as p
from .client import TuyaLocalClient
from .const import (
    CONF_DEVICE_ID,
    CONF_LOCAL_KEY,
    CONF_PROTOCOL_VERSION,
    DEFAULT_PORT,
    DEFAULT_VERSION,
    DOMAIN,
    SCAN_INTERVAL_SECONDS,
)
from .discovery import Backoff, DiscoveredDevice, async_update_known_hosts

_LOGGER = logging.getLogger(__name__)


class HostLocator(Protocol):
    async def async_scan(self) -> Mapping[str, DiscoveredDevice]: ...


class TuyaLocalCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Polls the device (which doubles as keep-alive) and applies pushed updates."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: TuyaLocalClient | None = None,
        locator: HostLocator | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.data[CONF_DEVICE_ID]}",
            update_interval=timedelta(seconds=SCAN_INTERVAL_SECONDS),
        )
        self.device_id: str = entry.data[CONF_DEVICE_ID]
        self.client = client or TuyaLocalClient(
            entry.data[CONF_HOST],
            self.device_id,
            entry.data[CONF_LOCAL_KEY],
            entry.data.get(CONF_PROTOCOL_VERSION, DEFAULT_VERSION),
            port=entry.data.get("port", DEFAULT_PORT),
            on_status=self._handle_push,
            on_disconnect=self._handle_disconnect,
        )
        self.client.on_status = self._handle_push
        self.client.on_disconnect = self._handle_disconnect
        self._locator = locator
        self._clock = clock
        self._search_backoff = Backoff()

    @property
    def healthy(self) -> bool:
        """The device is answering at its stored address right now."""
        return self.last_update_success and self.client.connected

    def _handle_push(self, dps: dict[str, Any]) -> None:
        self.async_set_updated_data({**(self.data or {}), **dps})

    def _handle_disconnect(self) -> None:
        # Entities go unavailable now; the next refresh reconnects.
        self.last_update_success = False
        self.async_update_listeners()
        self.hass.async_create_task(self.async_request_refresh())

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            if not self.client.connected:
                await self.client.connect()
            data = {**(self.data or {}), **await self.client.status()}
        except p.TuyaError as err:
            await self.client.close()
            await self._async_search_for_new_host()
            raise UpdateFailed(f"{self.device_id}: {err}") from err
        self._search_backoff.reset()
        return data

    async def _async_search_for_new_host(self) -> None:
        """The last known IP did not answer: look for the device on the network, matching by device id only.

        Searches are spaced out with a growing wait, so a device that is simply switched off costs a scan
        now and then, not one per refresh. A found device is applied through the entry (which reloads it).
        """
        now = self._clock()
        if self._locator is None or not self._search_backoff.due(now):
            return
        self._search_backoff.failed(now)
        found = (await self._locator.async_scan()).get(self.device_id)
        if found is not None and not self.healthy:
            async_update_known_hosts(self.hass, [found])

    async def async_set_dps(self, dps: dict[str, Any]) -> None:
        """Send a command, then reflect it in state without waiting for the next poll."""
        try:
            if not self.client.connected:
                await self.client.connect()
            await self.client.set_dps(dps)
        except p.TuyaError as err:
            await self.client.close()
            raise UpdateFailed(f"{self.device_id}: {err}") from err
        self.async_set_updated_data({**(self.data or {}), **dps})

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        await self.client.close()
