import asyncio
import json
import socket

import pytest
import tinytuya
from tinytuya.core import command_types as CT
from tinytuya.core import header as H
from tinytuya.core.message_helper import TuyaMessage, pack_message

from custom_components.tuya_lan import protocol as p
from custom_components.tuya_lan.discovery import (
    DiscoveredDevice,
    DiscoveryWatcher,
    RequestTarget,
    async_discover,
    build_request,
    parse_broadcast,
)


def datagram(info: dict, encrypt=True) -> bytes:
    body = json.dumps(info).encode()
    payload = (b"\x00\x00\x00\x00" + (p.aes_encrypt(p.UDP_DISCOVERY_KEY, body) if encrypt else body))
    return p.build_frame(0, 0, payload, "3.3", b"")


def test_encrypted_and_plain_broadcasts():
    info = {"ip": "192.168.1.9", "gwId": "abc123", "version": "3.4"}
    for enc in (True, False):
        d = parse_broadcast(datagram(info, enc))
        assert (d.device_id, d.host, d.version) == ("abc123", "192.168.1.9", "3.4")


def test_garbage_ignored():
    assert parse_broadcast(b"hello") is None
    assert parse_broadcast(datagram({"nope": 1})) is None


async def test_async_discover_collects_broadcasts(socket_enabled):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("0.0.0.0", 0))
        port = probe.getsockname()[1]
    info = {"ip": "10.1.1.1", "gwId": "zz", "version": "3.3"}

    async def send():
        await asyncio.sleep(0.1)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(datagram(info), ("127.0.0.1", port))
            s.sendto(b"junk", ("127.0.0.1", port))

    sender = asyncio.create_task(send())
    found = await async_discover(timeout=0.4, ports=(port,))
    await sender
    assert list(found) == ["zz"] and found["zz"].host == "10.1.1.1"


async def test_async_discover_survives_unbindable_port(socket_enabled):
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as blocker:
        blocker.bind(("0.0.0.0", 0))  # no SO_REUSEPORT, so our bind must fail
        port = blocker.getsockname()[1]
        assert await async_discover(timeout=0.01, ports=(port,)) == {}


def test_udp_key_matches_tinytuya():
    # TinyTuya: udpkey = md5(b"yGAdlopoPVldABfn"). A wrong constant makes every
    # real (encrypted) broadcast unreadable, which the round-trip tests above cannot catch.
    assert p.UDP_DISCOVERY_KEY.hex() == "6c1ec8e2bb9bb59ab50b0daf649b410a"


# -- following devices that change IP ------------------------------------


def test_update_known_hosts_moves_only_changed_entries(hass):
    from unittest.mock import patch

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.tuya_lan.const import DOMAIN
    from custom_components.tuya_lan.discovery import DiscoveredDevice, async_update_known_hosts

    moved = MockConfigEntry(domain=DOMAIN, unique_id="a", data={"host": "10.0.0.1", "local_key": "k"})
    same = MockConfigEntry(domain=DOMAIN, unique_id="b", data={"host": "10.0.0.2"})
    moved.add_to_hass(hass)
    same.add_to_hass(hass)
    heard = [DiscoveredDevice("a", "10.0.0.9", "3.3"), DiscoveredDevice("b", "10.0.0.2", "3.3"), DiscoveredDevice("z", "10.0.0.3", "3.3")]
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        assert async_update_known_hosts(hass, heard) == ["a"]
    assert moved.data == {"host": "10.0.0.9", "local_key": "k"} and same.data == {"host": "10.0.0.2"}
    reload.assert_called_once_with(moved.entry_id)


async def test_watcher_reports_broadcasts_and_survives_unbindable_ports(socket_enabled):
    from custom_components.tuya_lan.discovery import DiscoveryWatcher

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("0.0.0.0", 0))
        port = probe.getsockname()[1]
    heard = []
    watcher = DiscoveryWatcher(heard.append, ports=(port,))
    await watcher.async_start()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(datagram({"ip": "10.9.9.9", "gwId": "w1", "version": "3.3"}), ("127.0.0.1", port))
            s.sendto(b"junk", ("127.0.0.1", port))
        for _ in range(50):
            if heard:
                break
            await asyncio.sleep(0.02)
    finally:
        watcher.stop()
    assert [(d.device_id, d.host) for d in heard] == [("w1", "10.9.9.9")]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as blocker:
        blocker.bind(("0.0.0.0", 0))  # no SO_REUSEPORT: a second plain bind must fail, and be tolerated
        busy = DiscoveryWatcher(heard.append, ports=(blocker.getsockname()[1],))
        await busy.async_start()
        busy.stop()


# -- protocol 3.5 announcements and the port 7000 request ------------------------------------------
V35 = {"ip": "192.168.1.77", "gwId": "bf35device", "version": "3.5", "encrypt": True}


def tt_announcement(info: dict, retcode=0, pad=b"") -> bytes:
    msg = TuyaMessage(0, CT.UDP_NEW if hasattr(CT, "UDP_NEW") else 0x13, retcode, json.dumps(info).encode() + pad, 0, True, H.PREFIX_6699_VALUE, b"abcdefghijkl")
    return pack_message(msg, hmac_key=tinytuya.udpkey)


@pytest.mark.parametrize("retcode", [0, None])
def test_v35_announcement_written_by_tinytuya_is_understood(retcode):
    d = parse_broadcast(tt_announcement(V35, retcode))
    assert (d.device_id, d.host, d.version) == ("bf35device", "192.168.1.77", "3.5")


def test_v35_announcement_with_trailing_nul_padding_is_understood():
    assert parse_broadcast(tt_announcement(V35, pad=b"\x00\x00")).device_id == "bf35device"


def test_tinytuyas_own_decoder_agrees_with_ours_on_a_v35_announcement():
    data = tt_announcement(V35)
    assert json.loads(tinytuya.decrypt_udp(data))["gwId"] == parse_broadcast(data).device_id


def test_a_v35_datagram_with_the_wrong_key_or_a_flipped_bit_is_ignored():
    good = tt_announcement(V35)
    assert parse_broadcast(good[:-8] + bytes([good[-8] ^ 1]) + good[-7:]) is None
    other = pack_message(TuyaMessage(0, 0x13, 0, json.dumps(V35).encode(), 0, True, H.PREFIX_6699_VALUE, b"abcdefghijkl"), hmac_key=b"k" * 16)
    assert parse_broadcast(other) is None


def test_the_request_is_what_tinytuya_broadcasts_to_port_7000():
    iv = b"abcdefghijkl"
    theirs = pack_message(
        TuyaMessage(0, tinytuya.REQ_DEVINFO, None, json.dumps({"from": "app", "ip": "192.168.1.5"}, separators=(",", ":")).encode(), 0, True, H.PREFIX_6699_VALUE, iv),
        hmac_key=tinytuya.udpkey,
    )
    assert build_request("192.168.1.5", iv) == theirs
    assert json.loads(tinytuya.decrypt_udp(build_request("192.168.1.5"))) == {"from": "app", "ip": "192.168.1.5"}


def test_our_own_request_is_not_mistaken_for_a_device():
    assert parse_broadcast(build_request("192.168.1.5")) is None


def test_a_broadcast_with_a_bad_crc_is_still_accepted_like_tinytuya_does():
    data = bytearray(datagram({"ip": "10.0.0.2", "gwId": "crcdev", "version": "3.4"}))
    data[-8] ^= 0xFF  # corrupt the CRC, keep the suffix
    assert parse_broadcast(bytes(data)).device_id == "crcdev"


class _V35Device(asyncio.DatagramProtocol):
    """Stays quiet until asked, then answers the request with its announcement, like a real v3.5 device."""

    def __init__(self, info):
        self.info, self.requests = info, 0

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        from tinytuya.core.message_helper import unpack_message

        msg = unpack_message(data, hmac_key=tinytuya.udpkey, no_retcode=None)
        if msg.cmd == tinytuya.REQ_DEVINFO and msg.crc_good:
            self.requests += 1
            self.transport.sendto(tt_announcement(self.info), addr)


async def _v35_device(info):
    loop = asyncio.get_running_loop()
    transport, proto = await loop.create_datagram_endpoint(lambda: _V35Device(info), local_addr=("127.0.0.1", 0))
    return transport, proto, transport.get_extra_info("sockname")[1]


async def test_a_quiet_v35_device_is_found_by_asking_it(socket_enabled):
    transport, proto, port = await _v35_device(V35)
    try:
        found = await async_discover(timeout=0.3, ports=(), targets=[RequestTarget("127.0.0.1", "127.0.0.1", port)])
    finally:
        transport.close()
    assert proto.requests >= 1
    assert found["bf35device"] == DiscoveredDevice("bf35device", "192.168.1.77", "3.5")


async def test_the_watcher_keeps_asking_so_a_moved_v35_device_is_followed(socket_enabled):
    transport, proto, port = await _v35_device(V35)
    heard = []
    watcher = DiscoveryWatcher(heard.append, ports=(), targets=[RequestTarget("127.0.0.1", "127.0.0.1", port)], request_every=0.05)
    await watcher.async_start()
    await asyncio.sleep(0.3)
    watcher.stop()
    transport.close()
    assert proto.requests >= 3 and {d.device_id for d in heard} == {"bf35device"}
    await asyncio.sleep(0.1)
    assert proto.requests < 20  # stopped: no more requests


async def test_an_unusable_interface_does_not_break_a_scan(socket_enabled):
    found = await async_discover(timeout=0.05, ports=(), targets=[RequestTarget("203.0.113.1", "203.0.113.255")])
    assert found == {}


# -- searching for a device that stopped answering -----------------------------


def test_backoff_grows_caps_and_resets():
    from custom_components.tuya_lan.discovery import Backoff

    b = Backoff(first=30, factor=2, cap=100)
    assert b.due(0)
    b.failed(0)
    assert not b.due(29) and b.due(30)
    b.failed(30)  # next wait 60
    assert not b.due(89) and b.due(90)
    b.failed(90)  # 120 capped to 100
    assert not b.due(189) and b.due(190)
    b.reset()
    assert b.due(190)
    b.failed(190)
    assert not b.due(219) and b.due(220)  # back to the first wait


async def test_locator_shares_one_scan_between_callers_and_reuses_a_fresh_result():
    from custom_components.tuya_lan.discovery import DiscoveredDevice, HostLocator

    calls = []

    async def scan(**kw):
        calls.append(kw)
        await asyncio.sleep(0)
        return {"a": DiscoveredDevice("a", "10.0.0.5", "3.3")}

    now = [0.0]
    loc = HostLocator(scan, targets=(), timeout=4.0, reuse_for=10.0, clock=lambda: now[0])
    first, second = await asyncio.gather(loc.async_scan(), loc.async_scan())
    assert first == second and set(first) == {"a"} and len(calls) == 1
    assert calls[0]["timeout"] == 4.0 and calls[0]["targets"] == ()
    now[0] = 5.0
    await loc.async_scan()
    assert len(calls) == 1  # still fresh
    now[0] = 11.0
    await loc.async_scan()
    assert len(calls) == 2


async def test_locator_survives_a_failing_scan():
    from custom_components.tuya_lan.discovery import HostLocator

    async def scan(**kw):
        raise OSError("no network")

    assert await HostLocator(scan, targets=()).async_scan() == {}


def test_update_known_hosts_leaves_a_device_that_still_answers_alone(hass):
    from unittest.mock import MagicMock, patch

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.tuya_lan.const import DOMAIN
    from custom_components.tuya_lan.discovery import DiscoveredDevice, async_update_known_hosts

    entry = MockConfigEntry(domain=DOMAIN, unique_id="a", data={"host": "10.0.0.1"})
    entry.add_to_hass(hass)
    entry.runtime_data = MagicMock(healthy=True)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        assert async_update_known_hosts(hass, [DiscoveredDevice("a", "10.0.0.9", "3.3")]) == []
        reload.assert_not_called()
        entry.runtime_data = MagicMock(healthy=False)
        assert async_update_known_hosts(hass, [DiscoveredDevice("a", "10.0.0.9", "3.3")]) == ["a"]
    assert entry.data["host"] == "10.0.0.9"


@pytest.mark.parametrize("bad", ["", "not-an-ip", "0.0.0.0", "255.255.255.255", "127.0.0.1", "224.0.0.1", "fe80::1"])
def test_update_known_hosts_ignores_an_announced_address_that_is_not_a_unicast_ipv4(hass, bad):
    from unittest.mock import patch

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.tuya_lan.const import DOMAIN
    from custom_components.tuya_lan.discovery import DiscoveredDevice, async_update_known_hosts

    entry = MockConfigEntry(domain=DOMAIN, unique_id="a", data={"host": "10.0.0.1"})
    entry.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        assert async_update_known_hosts(hass, [DiscoveredDevice("a", bad, "3.3")]) == []
    assert entry.data["host"] == "10.0.0.1"
    reload.assert_not_called()
