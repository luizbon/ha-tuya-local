import json

from custom_components.tuya_lan import protocol as p
from custom_components.tuya_lan.discovery import parse_broadcast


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
    import asyncio
    import socket

    from custom_components.tuya_lan.discovery import async_discover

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

    from custom_components.tuya_lan.discovery import async_discover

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
    import asyncio
    import socket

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
