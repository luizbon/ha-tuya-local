import asyncio

import pytest

from custom_components.tuya_lan import protocol as p
from custom_components.tuya_lan.client import TuyaLocalClient

from .fake_device import FakeDevice

KEY = "0123456789abcdef"


@pytest.fixture(params=["3.3", "3.4", "3.5"])
async def device(request):
    d = FakeDevice(KEY, request.param, {"1": False, "2": 100})
    await d.start()
    yield d
    await d.stop()


def make_client(device, key=KEY, **kw):
    return TuyaLocalClient("127.0.0.1", "dev", key, device.version, port=device.port, timeout=1, **kw)


async def test_status_and_control(device):
    c = make_client(device)
    await c.connect()
    assert await c.status() == {"1": False, "2": 100}
    await c.set_dps({"1": True})
    assert device.dps["1"] is True
    assert await c.status() == {"1": True, "2": 100}
    await c.close()
    assert not c.connected


async def test_heartbeat_roundtrip(device):
    c = make_client(device)
    await c.connect()
    await c.heartbeat()
    assert any(cmd == p.HEART_BEAT for cmd, _ in device.received)
    await c.close()


async def test_automatic_heartbeat(device):
    c = make_client(device, heartbeat_interval=0.05)
    await c.connect()
    await asyncio.sleep(0.3)
    assert sum(cmd == p.HEART_BEAT for cmd, _ in device.received) >= 2
    assert c.connected
    await c.close()


async def test_push_updates_reach_callback(device):
    got = []
    c = make_client(device, on_status=got.append)
    await c.connect()
    await c.status()  # make sure the device finished its side of the handshake
    device.push({"1": True})
    await asyncio.sleep(0.1)
    assert got == [{"1": True}]
    await c.close()


async def test_disconnect_callback_and_reconnect(device):
    dropped = []
    c = make_client(device, on_disconnect=lambda: dropped.append(1))
    await c.connect()
    device.drop_connections()
    await asyncio.sleep(0.1)
    assert dropped == [1] and not c.connected
    with pytest.raises(p.TuyaConnectionError):
        await c.status()
    await c.connect()
    assert await c.status() == {"1": False, "2": 100}
    await c.close()


async def test_timeout_raises_connection_error(device):
    c = make_client(device)
    await c.connect()
    device.silent = True
    with pytest.raises(p.TuyaConnectionError):
        await c.status()
    assert not c.connected
    await c.close()


async def test_connection_refused_says_unreachable_so_other_versions_are_not_tried():
    c = TuyaLocalClient("127.0.0.1", "dev", KEY, port=1, timeout=1)
    with pytest.raises(p.TuyaUnreachable):
        await c.connect()


@pytest.mark.parametrize("version", ["3.4", "3.5"])
async def test_wrong_key_with_session_key_protocols_is_auth_error(version):
    d = FakeDevice(KEY, version)
    await d.start()
    try:
        c = make_client(d, key="fedcba9876543210")
        with pytest.raises(p.TuyaAuthError):
            await c.connect()
    finally:
        await d.stop()


async def test_command_payload_shapes():
    for version, check in (
        ("3.3", lambda cmd, d: cmd == p.CONTROL and d["dps"] == {"1": True} and d["devId"] == "dev"),
        ("3.4", lambda cmd, d: cmd == p.CONTROL_NEW and d["data"]["dps"] == {"1": True} and d["protocol"] == 5),
        ("3.5", lambda cmd, d: cmd == p.CONTROL_NEW and d["data"]["dps"] == {"1": True} and d["protocol"] == 5),
    ):
        d = FakeDevice(KEY, version)
        await d.start()
        c = make_client(d)
        await c.connect()
        await c.set_dps({"1": True})
        assert check(*d.received[-1])
        await c.close()
        await d.stop()


def _dispatch_client():
    c = TuyaLocalClient("127.0.0.1", "dev", KEY)
    got = []
    c.on_status = got.append
    return c, got


def test_dispatch_ignores_bad_status_and_empty_dps():
    c, got = _dispatch_client()
    st = p.Frame(0, p.STATUS, None, b"")
    c._dispatch(st, b"not json")
    c._dispatch(st, b"")
    c._dispatch(st, b'{"dps":{}}')
    c._dispatch(st, b'{"dps":{"1":true}}')
    assert got == [{"1": True}]


async def test_dispatch_resolves_pending_and_reports_device_errors():
    c, _ = _dispatch_client()
    loop = asyncio.get_running_loop()
    ok, bad, junk = loop.create_future(), loop.create_future(), loop.create_future()
    c._pending[p.DP_QUERY] = ok
    c._dispatch(p.Frame(1, p.DP_QUERY, 0, b""), b'{"dps":{"1":1}}')
    assert ok.result() == {"dps": {"1": 1}}
    c._pending[p.CONTROL] = bad
    c._dispatch(p.Frame(1, p.CONTROL, 1, b""), b"")
    with pytest.raises(p.TuyaProtocolError):
        bad.result()
    c._pending[p.HEART_BEAT] = junk
    c._dispatch(p.Frame(1, p.HEART_BEAT, 0, b""), b"oops")
    with pytest.raises(p.TuyaProtocolError):
        junk.result()
    c._dispatch(p.Frame(1, p.DP_QUERY, 0, b""), b"{}")  # unsolicited: no error


@pytest.mark.parametrize(
    ("err", "kind"),
    [
        (TimeoutError(), p.TuyaConnectionError),
        (p.ChecksumError("x"), p.TuyaAuthError),
        (asyncio.IncompleteReadError(b"", 16), p.TuyaAuthError),
        (OSError("x"), p.TuyaConnectionError),
    ],
)
def test_negotiation_error_mapping(err, kind):
    from custom_components.tuya_lan.client import _negotiation_error

    assert type(_negotiation_error(err)) is kind
    other = ValueError("x")
    assert _negotiation_error(other) is other


async def test_v34_negotiation_times_out_when_device_is_silent():
    async def never_answers(reader, writer):
        await reader.read()  # returns when the client hangs up

    server = await asyncio.start_server(never_answers, "127.0.0.1", 0)
    c = TuyaLocalClient("127.0.0.1", "dev", KEY, "3.4", port=server.sockets[0].getsockname()[1], timeout=0.2)
    with pytest.raises(p.TuyaConnectionError):
        await c.connect()
    server.close()


async def test_pending_requests_fail_when_connection_drops(device):
    c = make_client(device)
    await c.connect()
    device.silent = True
    task = asyncio.create_task(c.status())
    await asyncio.sleep(0.05)
    device.drop_connections()
    with pytest.raises(p.TuyaConnectionError):
        await task


async def test_v35_device_status_query_is_an_empty_object_like_tinytuyas():
    d = FakeDevice(KEY, "3.5", {"1": True})
    await d.start()
    try:
        c = make_client(d)
        await c.connect()
        await c.status()
        assert d.received[-1] == (p.DP_QUERY_NEW, {})
        await c.close()
    finally:
        await d.stop()


async def test_v35_reconnect_negotiates_a_fresh_session_key():
    d = FakeDevice(KEY, "3.5", {"1": False})
    await d.start()
    try:
        c = make_client(d)
        await c.connect()
        first = c._codec.session_key
        await c.close()
        await c.connect()
        assert c._codec.session_key not in (None, first)
        assert await c.status() == {"1": False}
        await c.close()
    finally:
        await d.stop()
