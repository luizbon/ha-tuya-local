"""Find Tuya devices by listening to their UDP broadcasts (ports 6666/6667)."""

from __future__ import annotations

import asyncio
import json
import struct
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from . import protocol as p
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
PORTS = (6666, 6667)


@dataclass(frozen=True)
class DiscoveredDevice:
    device_id: str
    host: str
    version: str


def parse_broadcast(data: bytes) -> DiscoveredDevice | None:
    """Parse one UDP datagram; None when it is not a usable Tuya broadcast."""
    try:
        header, rest = data[: p.HEADER_LEN], data[p.HEADER_LEN :]
        frame = p.parse_frame(header, rest, "3.3", b"")
        payload = frame.payload
        if not payload.startswith(b"{"):
            payload = p.aes_decrypt(p.UDP_DISCOVERY_KEY, payload)
        info = json.loads(payload)
        return DiscoveredDevice(str(info["gwId"]), str(info["ip"]), str(info.get("version", "3.3")))
    except (p.TuyaError, ValueError, KeyError, TypeError, struct.error):
        return None


class _Listener(asyncio.DatagramProtocol):
    def __init__(self, found: dict[str, DiscoveredDevice]) -> None:
        self.found = found

    def datagram_received(self, data: bytes, addr) -> None:
        if (dev := parse_broadcast(data)) is not None:
            self.found[dev.device_id] = dev


async def async_discover(timeout: float = 6.0, ports: tuple[int, ...] = PORTS) -> dict[str, DiscoveredDevice]:
    """Listen for broadcasts for ``timeout`` seconds. Never raises on socket errors."""
    found: dict[str, DiscoveredDevice] = {}
    transports = [t for port in ports if (t := await _listen(port, found)) is not None]
    try:
        await asyncio.sleep(timeout)
    finally:
        for transport in transports:
            transport.close()
    return found


async def _listen(port: int, found: dict[str, DiscoveredDevice]):
    try:
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _Listener(found), local_addr=("0.0.0.0", port), reuse_port=True
        )
    except OSError as err:
        _LOGGER.debug("cannot listen on UDP %s: %s", port, err)
        return None
    return transport


def async_update_known_hosts(hass: HomeAssistant, devices: Iterable[DiscoveredDevice]) -> list[str]:
    """Point already-added devices at the IP they were just heard on. Returns the device ids changed.

    A moved device is reloaded so the client reconnects to the new address.
    """
    by_id = {e.unique_id: e for e in hass.config_entries.async_entries(DOMAIN)}
    moved = []
    for dev in devices:
        entry = by_id.get(dev.device_id)
        if entry is None or entry.data.get(CONF_HOST) == dev.host:
            continue
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_HOST: dev.host})
        hass.config_entries.async_schedule_reload(entry.entry_id)
        moved.append(dev.device_id)
        _LOGGER.info("device %s moved to a new address; entry updated", dev.device_id)
    return moved


class DiscoveryWatcher:
    """Keeps listening for broadcasts while any entry is loaded, to follow devices that change IP."""

    def __init__(self, on_device: Callable[[DiscoveredDevice], None], ports: tuple[int, ...] = PORTS) -> None:
        self._on_device = on_device
        self._ports = ports
        self._transports: list[asyncio.DatagramTransport] = []

    async def async_start(self) -> None:
        watcher = self

        class _Watch(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr) -> None:
                if (dev := parse_broadcast(data)) is not None:
                    watcher._on_device(dev)

        for port in self._ports:
            try:
                transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                    _Watch, local_addr=("0.0.0.0", port), reuse_port=True
                )
            except OSError as err:
                _LOGGER.debug("cannot watch UDP %s: %s", port, err)
                continue
            self._transports.append(transport)

    def stop(self) -> None:
        for transport in self._transports:
            transport.close()
        self._transports.clear()
