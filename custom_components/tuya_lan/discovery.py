"""Find Tuya devices on the LAN.

Two sources: the broadcasts devices send to UDP ports 6666/6667 (v3.1-v3.4 in 0x55AA frames, v3.5 in
0x6699 AES-GCM frames), and, for v3.5 devices that stay quiet, a request we broadcast to port 7000
(what TinyTuya does) that makes them announce themselves.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import socket
import struct
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass

from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from . import protocol as p
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
PORTS = (6666, 6667, 7000)  # 7000: some firmwares answer the request there
REQUEST_PORT = 7000
REQUEST_EVERY = 2.0  # seconds between requests while scanning
WATCH_REQUEST_EVERY = 60.0
SEARCH_TIMEOUT = 4.0  # how long one search for a device that stopped answering listens
SEARCH_REUSE = 10.0  # several offline devices share one search made within this many seconds
SEARCH_FIRST_WAIT = 30.0  # wait before searching again for the same device; doubles up to the cap
SEARCH_MAX_WAIT = 3600.0


@dataclass(frozen=True)
class DiscoveredDevice:
    device_id: str
    host: str
    version: str


def build_request(local_ip: str, iv: bytes | None = None) -> bytes:
    """The v3.5 "who is there" request, as TinyTuya sends it."""
    body = json.dumps({"from": "app", "ip": local_ip}, separators=(",", ":")).encode()
    return p.build_frame_6699(p.REQ_DEVINFO, 0, body, p.UDP_DISCOVERY_KEY, iv)


def _announcement(data: bytes) -> bytes:
    """The JSON bytes inside one datagram, whatever the framing."""
    prefix = data[:4]
    if prefix in (struct.pack(">I", p.PREFIX), struct.pack(">I", p.PREFIX_6699)):
        header = data[: p.header_len(prefix)]
        _, _, length = p.parse_header(header)
        # UDP frames are not CRC/HMAC checked: the payload either decrypts to JSON or it is dropped.
        rest = data[len(header) : len(header) + length]
        if prefix == struct.pack(">I", p.PREFIX_6699):
            return p.parse_frame_6699(header, rest, p.UDP_DISCOVERY_KEY).payload
        payload = p.parse_frame(header, rest, "3.3", b"", verify=False).payload
        return payload if payload.startswith(b"{") else p.aes_decrypt(p.UDP_DISCOVERY_KEY, payload)
    return data if data.startswith(b"{") else p.aes_decrypt(p.UDP_DISCOVERY_KEY, data)


def parse_broadcast(data: bytes) -> DiscoveredDevice | None:
    """Parse one UDP datagram; None when it is not a usable Tuya announcement (our own request included)."""
    try:
        info = json.loads(_announcement(data).rstrip(b"\x00"))
        return DiscoveredDevice(str(info["gwId"]), str(info["ip"]), str(info.get("version", "3.3")))
    except (p.TuyaError, ValueError, KeyError, TypeError, struct.error, AttributeError):
        return None


@dataclass(frozen=True)
class RequestTarget:
    """One interface to send the port 7000 request from."""

    local_ip: str
    broadcast: str
    port: int = REQUEST_PORT


DEFAULT_TARGETS = (RequestTarget("0.0.0.0", "255.255.255.255"),)


async def async_request_targets(hass: HomeAssistant) -> tuple[RequestTarget, ...]:
    """One target per enabled IPv4 address of the host, from Home Assistant's network helper."""
    from homeassistant.components import network

    try:
        adapters = await network.async_get_adapters(hass)
    except Exception:  # noqa: BLE001 - discovery must never fail because of the network helper
        return DEFAULT_TARGETS
    targets = []
    for adapter in adapters:
        if not adapter["enabled"]:
            continue
        for addr in adapter["ipv4"]:
            net = ipaddress.ip_interface(f"{addr['address']}/{addr['network_prefix']}").network
            if net.num_addresses > 2 and not ipaddress.ip_address(addr["address"]).is_loopback:
                targets.append(RequestTarget(addr["address"], str(net.broadcast_address)))
    return tuple(targets) or DEFAULT_TARGETS


class _Requester:
    """Sends the v3.5 request from each interface and feeds replies to ``on_device``."""

    def __init__(self, targets: Iterable[RequestTarget], on_device: Callable[[DiscoveredDevice], None]) -> None:
        self._targets = tuple(targets)
        self._on_device = on_device
        self._senders: list[tuple[RequestTarget, asyncio.DatagramTransport]] = []

    async def async_start(self) -> None:
        on_device = self._on_device

        class _Reply(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr) -> None:
                if (dev := parse_broadcast(data)) is not None:
                    on_device(dev)

        loop = asyncio.get_running_loop()
        for target in self._targets:
            try:
                transport, _ = await loop.create_datagram_endpoint(
                    _Reply, local_addr=(target.local_ip, 0), family=socket.AF_INET, allow_broadcast=True
                )
            except OSError as err:
                _LOGGER.debug("cannot send discovery requests from %s: %s", target.local_ip, err)
                continue
            self._senders.append((target, transport))

    def send(self) -> None:
        for target, transport in self._senders:
            try:
                transport.sendto(build_request(target.local_ip), (target.broadcast, target.port))
            except OSError as err:
                _LOGGER.debug("discovery request from %s failed: %s", target.local_ip, err)

    def stop(self) -> None:
        for _, transport in self._senders:
            transport.close()
        self._senders.clear()


class _Listener(asyncio.DatagramProtocol):
    def __init__(self, on_device: Callable[[DiscoveredDevice], None]) -> None:
        self._on_device = on_device

    def datagram_received(self, data: bytes, addr) -> None:
        if (dev := parse_broadcast(data)) is not None:
            self._on_device(dev)


async def _listen(port: int, on_device: Callable[[DiscoveredDevice], None]):
    try:
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _Listener(on_device), local_addr=("0.0.0.0", port), reuse_port=True
        )
    except OSError as err:
        _LOGGER.debug("cannot listen on UDP %s: %s", port, err)
        return None
    return transport


async def async_discover(
    timeout: float = 6.0,
    ports: tuple[int, ...] = PORTS,
    targets: Iterable[RequestTarget] | None = None,
) -> dict[str, DiscoveredDevice]:
    """Listen for announcements for ``timeout`` seconds, asking v3.5 devices to speak up. Never raises on socket errors."""
    found: dict[str, DiscoveredDevice] = {}

    def remember(dev: DiscoveredDevice) -> None:
        found[dev.device_id] = dev

    transports = [t for port in ports if (t := await _listen(port, remember)) is not None]
    requester = _Requester(DEFAULT_TARGETS if targets is None else targets, remember)
    await requester.async_start()
    try:
        elapsed = 0.0
        while elapsed < timeout:
            requester.send()
            step = min(REQUEST_EVERY, timeout - elapsed)
            await asyncio.sleep(step)
            elapsed += step
    finally:
        requester.stop()
        for transport in transports:
            transport.close()
    return found


def _usable_host(host: str) -> bool:
    """An announced address is outside data: only a plain unicast IPv4 address may become a device's host."""
    try:
        ip = ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return not (ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip.is_reserved or ip == ipaddress.IPv4Address("255.255.255.255"))


def async_update_known_hosts(hass: HomeAssistant, devices: Iterable[DiscoveredDevice]) -> list[str]:
    """Point already-added devices at the IP they were just heard on. Returns the device ids changed.

    Devices are matched by device id only. One whose connection is healthy is left alone: it answers where it is.
    A moved device is reloaded so the client reconnects to the new address.
    """
    by_id = {e.unique_id: e for e in hass.config_entries.async_entries(DOMAIN)}
    moved = []
    for dev in devices:
        entry = by_id.get(dev.device_id)
        if entry is None or entry.data.get(CONF_HOST) == dev.host or not _usable_host(dev.host):
            continue
        if getattr(getattr(entry, "runtime_data", None), "healthy", False):
            continue
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_HOST: dev.host})
        hass.config_entries.async_schedule_reload(entry.entry_id)
        moved.append(dev.device_id)
        _LOGGER.info("device %s moved to %s; entry updated", dev.device_id, dev.host)
    return moved


class Backoff:
    """How long to leave an offline device alone between searches: first, then doubling up to a cap."""

    def __init__(self, first: float = SEARCH_FIRST_WAIT, factor: float = 2.0, cap: float = SEARCH_MAX_WAIT) -> None:
        self._first, self._factor, self._cap = first, factor, cap
        self.reset()

    def reset(self) -> None:
        self._wait = self._first
        self._not_before = float("-inf")

    def due(self, now: float) -> bool:
        return now >= self._not_before

    def failed(self, now: float) -> None:
        """A search was made at ``now``: no search before the current wait has passed, then wait longer."""
        self._not_before = now + self._wait
        self._wait = min(self._wait * self._factor, self._cap)


class HostLocator:
    """One shared network search for all offline devices: concurrent callers wait for the same scan, and a
    recent result is reused, so many offline devices cost one scan, not one each."""

    def __init__(
        self,
        scan: Callable[..., Awaitable[Mapping[str, DiscoveredDevice]]] | None = None,
        targets: Iterable[RequestTarget] | None = None,
        timeout: float = SEARCH_TIMEOUT,
        reuse_for: float = SEARCH_REUSE,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._scan = scan or async_discover
        self._targets = None if targets is None else tuple(targets)
        self._timeout, self._reuse_for, self._clock = timeout, reuse_for, clock
        self._lock = asyncio.Lock()
        self._result: Mapping[str, DiscoveredDevice] = {}
        self._at: float | None = None

    async def async_scan(self) -> Mapping[str, DiscoveredDevice]:
        """Devices heard (broadcasts plus the v3.5 request), by device id. Never raises."""
        async with self._lock:
            now = self._clock()
            if self._at is not None and now - self._at < self._reuse_for:
                return self._result
            try:
                self._result = await self._scan(timeout=self._timeout, targets=self._targets)
            except Exception as err:  # noqa: BLE001 - a failed search must not break the coordinator
                _LOGGER.debug("device search failed: %s", err)
                self._result = {}
            self._at = self._clock()
            return self._result


class DiscoveryWatcher:
    """Keeps listening for broadcasts while any entry is loaded, to follow devices that change IP."""

    def __init__(
        self,
        on_device: Callable[[DiscoveredDevice], None],
        ports: tuple[int, ...] = PORTS,
        targets: Iterable[RequestTarget] | None = None,
        request_every: float = WATCH_REQUEST_EVERY,
    ) -> None:
        self._on_device = on_device
        self._ports = ports
        self._requester = _Requester(DEFAULT_TARGETS if targets is None else targets, on_device)
        self._request_every = request_every
        self._transports: list[asyncio.DatagramTransport] = []
        self._task: asyncio.Task | None = None

    async def async_start(self) -> None:
        for port in self._ports:
            if (transport := await _listen(port, self._on_device)) is not None:
                self._transports.append(transport)
        await self._requester.async_start()
        self._task = asyncio.create_task(self._ask_periodically())

    async def _ask_periodically(self) -> None:
        # v3.5 devices only announce when asked; this is how an added one is followed to a new IP.
        while True:
            self._requester.send()
            await asyncio.sleep(self._request_every)

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self._requester.stop()
        for transport in self._transports:
            transport.close()
        self._transports.clear()
