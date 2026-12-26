"""Find Tuya devices by listening to their UDP broadcasts (ports 6666/6667)."""

from __future__ import annotations

import asyncio
import json
import struct
import logging
from dataclasses import dataclass

from . import protocol as p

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
