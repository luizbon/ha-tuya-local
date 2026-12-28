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
from .client import TuyaBackingOff, TuyaCommandRefused, TuyaLocalClient
from .const import (
    CONF_CONNECTION,
    CONF_HEARTBEAT,
    CONF_LOG_TRAFFIC,
    CONF_SCAN_INTERVAL,
    CONNECTION_ON_DEMAND,
    CONNECTION_PERSISTENT,
    DEFAULT_CONNECTION,
    DEFAULT_HEARTBEAT_SECONDS,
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
            update_interval=timedelta(seconds=entry.options.get(CONF_SCAN_INTERVAL, SCAN_INTERVAL_SECONDS)),
        )
        self.polls = 0  # refreshes attempted since setup
        self.commands = 0  # commands sent from Home Assistant since setup
        self.last_poll: float | None = None
        self.last_command: float | None = None
        self._answering = False  # the device answered the last exchange
        self.device_id: str = entry.data[CONF_DEVICE_ID]
        self.client = client or TuyaLocalClient(
            entry.data[CONF_HOST],
            self.device_id,
            entry.data[CONF_LOCAL_KEY],
            entry.data.get(CONF_PROTOCOL_VERSION, DEFAULT_VERSION),
            port=entry.data.get("port", DEFAULT_PORT),
            persistent=entry.options.get(CONF_CONNECTION, DEFAULT_CONNECTION) == CONNECTION_PERSISTENT,
            heartbeat_interval=entry.options.get(CONF_HEARTBEAT, DEFAULT_HEARTBEAT_SECONDS),
            clock=lambda: self._clock(),  # noqa: PLW0108  (late-bound: tests replace the coordinator's clock)
            log_level=logging.INFO if entry.options.get(CONF_LOG_TRAFFIC) else logging.DEBUG,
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
        return self._answering and (self.client.connected or not self.client.persistent)

    def _handle_push(self, dps: dict[str, Any]) -> None:
        self.async_set_updated_data({**(self.data or {}), **dps})

    def _handle_disconnect(self) -> None:
        # Entities go unavailable now. The next scheduled poll reconnects (after the client's back-off):
        # reconnecting at once is what a device that just hung up least wants.
        self._answering = False
        self.last_update_success = False
        self.async_update_listeners()

    async def _async_update_data(self) -> dict[str, Any]:
        self.polls += 1
        self.last_poll = self._clock()
        self._answering = False
        try:
            data = {**(self.data or {}), **await self.client.status()}
        except (TuyaBackingOff, TuyaCommandRefused) as err:
            # Nothing was sent, or the device answered: it is not lost, so leave the connection and the search alone.
            raise UpdateFailed(f"{self.device_id}: {err}") from err
        except p.TuyaError as err:
            await self.client.close()
            await self._async_search_for_new_host()
            raise UpdateFailed(f"{self.device_id}: {err}") from err
        self._answering = True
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
        self.commands += 1
        self.last_command = self._clock()
        try:
            await self.client.set_dps(dps)
        except (TuyaBackingOff, TuyaCommandRefused) as err:
            raise UpdateFailed(f"{self.device_id}: {err}") from err
        except p.TuyaError as err:
            await self.client.close()
            raise UpdateFailed(f"{self.device_id}: {err}") from err
        self.async_set_updated_data({**(self.data or {}), **dps})

    def activity(self) -> dict[str, Any]:
        """What this entry has done since setup, to tell whether it polls while nothing uses it."""
        now = self._clock()
        ago = lambda t: None if t is None else round(now - t)  # noqa: E731
        return {
            "connection": CONNECTION_PERSISTENT if self.client.persistent else CONNECTION_ON_DEMAND,
            "poll_interval_seconds": self.update_interval.total_seconds() if self.update_interval else None,
            "polls": self.polls,
            "commands_from_home_assistant": self.commands,
            "seconds_since_last_poll": ago(self.last_poll),
            "seconds_since_last_command": ago(self.last_command),
            "polling_while_unused": self.polls > 0 and self.commands == 0,
            "connects": self.client.stats.connects,
            "disconnects": self.client.stats.disconnects,
            "frames_sent_by_command": dict(self.client.stats.commands),
        }

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        await self.client.close()
