"""Coordinator: owns the device connection and distributes state."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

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

_LOGGER = logging.getLogger(__name__)


class TuyaLocalCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Polls the device (which doubles as keep-alive) and applies pushed updates."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: TuyaLocalClient | None = None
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
            return {**(self.data or {}), **await self.client.status()}
        except p.TuyaError as err:
            await self.client.close()
            raise UpdateFailed(f"{self.device_id}: {err}") from err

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
