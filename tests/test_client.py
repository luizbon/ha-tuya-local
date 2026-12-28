import asyncio

import pytest

from custom_components.tuya_lan import protocol as p
from custom_components.tuya_lan.client import TuyaBackingOff, TuyaCommandRefused, TuyaLocalClient, _Session

from .fake_device import FakeDevice

KEY = "0123456789abcdef"


@pytest.fixture(params=["3.3", "3.4", "3.5"])
async def device(request):
    d = FakeDevice(KEY, request.param, {"1": False, "2": 100})
    await d.start()
    yield d
    await d.stop()


def make_client(device, key=KEY, **kw):
    kw.setdefault("retry_first", 0)  # tests reconnect at once; the back-off has its own tests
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
    assert await c.status() == {"1": False, "2": 100}  # a request reconnects by itself
    assert c.connected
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
    return c, _Session(None, None, 0.0), got


def test_dispatch_ignores_bad_status_and_empty_dps():
    c, ses, got = _dispatch_client()
    st = p.Frame(0, p.STATUS, None, b"")
    c._dispatch(ses, st, b"not json")
    c._dispatch(ses, st, b"")
    c._dispatch(ses, st, b'{"dps":{}}')
    c._dispatch(ses, st, b'{"dps":{"1":true}}')
    assert got == [{"1": True}]


async def test_dispatch_resolves_pending_and_reports_device_errors():
    c, ses, _ = _dispatch_client()
    loop = asyncio.get_running_loop()
    ok, bad, junk = loop.create_future(), loop.create_future(), loop.create_future()
    ses.pending[p.DP_QUERY] = ok
    c._dispatch(ses, p.Frame(1, p.DP_QUERY, 0, b""), b'{"dps":{"1":1}}')
    assert ok.result() == {"dps": {"1": 1}}
    ses.pending[p.CONTROL] = bad
    c._dispatch(ses, p.Frame(1, p.CONTROL, 1, b""), b"")
    with pytest.raises(TuyaCommandRefused) as refused:
        bad.result()
    assert refused.value.retcode == 1
    ses.pending[p.HEART_BEAT] = junk
    c._dispatch(ses, p.Frame(1, p.HEART_BEAT, 0, b""), b"oops")
    with pytest.raises(p.TuyaProtocolError):
        junk.result()
    c._dispatch(ses, p.Frame(1, p.DP_QUERY, 0, b""), b"{}")  # unsolicited: no error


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


# -- serialization: connect, request and close never interleave ------------------


async def test_concurrent_requests_on_a_new_client_connect_once_and_all_answer(device):
    c = make_client(device)
    results = await asyncio.gather(*(c.status() for _ in range(8)), c.set_dps({"1": True}), c.heartbeat())
    assert results[0] == {"1": False, "2": 100}
    assert device.dps["1"] is True
    assert c.stats.connects == 1
    await c.close()


async def test_concurrent_connects_share_one_connection(device):
    c = make_client(device)
    await asyncio.gather(*(c.connect() for _ in range(5)))
    assert c.stats.connects == 1
    assert await c.status() == {"1": False, "2": 100}
    await c.close()


async def test_a_request_racing_close_fails_cleanly_and_the_client_stays_usable(device):
    c = make_client(device)
    await c.connect()
    outcomes = await asyncio.gather(c.status(), c.close(), c.status(), c.close(), return_exceptions=True)
    for o in outcomes:  # each either answered or failed with a Tuya error: never an AssertionError or similar
        assert o is None or isinstance(o, (dict, p.TuyaError))
    assert await c.status() == {"1": False, "2": 100}
    await c.close()
    assert not c.connected


async def test_request_racing_a_silent_drop_raises_a_tuya_error_not_an_assertion(device):
    c = make_client(device)
    await c.connect()
    device.silent = True
    first = asyncio.create_task(c.status())  # holds the lock, waiting for an answer that never comes
    await asyncio.sleep(0.05)
    second = asyncio.create_task(c.status())  # queued behind it
    out = await asyncio.gather(first, second, return_exceptions=True)
    assert all(isinstance(o, p.TuyaError) for o in out)
    await c.close()


async def test_an_old_connections_late_failure_does_not_tear_down_the_new_one(device):
    c = make_client(device)
    await c.connect()
    old = c._session
    await c.close()
    await c.connect()
    new = c._session
    await c._teardown(old, notify=True)  # what a stale read loop or heartbeat would do
    assert c._session is new and c.connected
    assert await c.status() == {"1": False, "2": 100}
    await c.close()


# -- return code 1 ------------------------------------------------------------


async def test_a_device_replying_with_return_code_1_is_an_answer_not_a_lost_connection(device):
    c = make_client(device)
    await c.connect()
    device.retcode = 1
    with pytest.raises(TuyaCommandRefused) as e:
        await c.set_dps({"1": True})
    assert e.value.retcode == 1 and not isinstance(e.value, p.TuyaConnectionError)
    assert c.connected  # the device answered, so the connection is not torn down
    device.retcode = 0
    assert await c.status()
    assert c.stats.connects == 1
    await c.close()


async def test_a_return_code_1_to_a_heartbeat_does_not_drop_the_connection(device):
    dropped = []
    c = make_client(device, heartbeat_interval=0.05, on_disconnect=lambda: dropped.append(1))
    await c.connect()
    device.retcode = 1
    await asyncio.sleep(0.3)
    assert c.connected and not dropped
    await c.close()


# -- back-off ------------------------------------------------------------------


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


async def test_failed_connects_back_off_and_do_not_touch_the_network_meanwhile():
    clock = Clock()
    c = TuyaLocalClient("127.0.0.1", "dev", KEY, port=1, timeout=1, retry_first=5, retry_cap=20, clock=clock)
    with pytest.raises(p.TuyaUnreachable):
        await c.connect()
    for _ in range(3):  # inside the wait: refused without opening a socket
        with pytest.raises(TuyaBackingOff):
            await c.connect()
    clock.now += 5
    with pytest.raises(p.TuyaUnreachable):
        await c.connect()
    clock.now += 5  # the wait doubled to 10
    with pytest.raises(TuyaBackingOff):
        await c.connect()
    clock.now += 5
    with pytest.raises(p.TuyaUnreachable):
        await c.connect()


async def test_the_wait_is_capped_and_a_good_exchange_clears_it(device):
    clock = Clock()
    c = make_client(device, retry_first=5, retry_cap=8, clock=clock)
    await c.connect()
    assert await c.status()
    device.drop_connections()
    await asyncio.sleep(0.1)
    with pytest.raises(TuyaBackingOff):  # it just hung up: leave it alone for the first wait
        await c.status()
    clock.now += 5
    assert await c.status()  # answered: the back-off is gone
    await c.close()


async def test_a_timeout_makes_the_next_attempt_wait(device):
    clock = Clock()
    c = make_client(device, retry_first=5, clock=clock)
    assert await c.status()  # a healthy exchange: no wait pending
    device.silent = True
    with pytest.raises(p.TuyaConnectionError):
        await c.status()
    device.silent = False
    with pytest.raises(TuyaBackingOff):
        await c.status()
    clock.now += 5
    assert await c.status()
    await c.close()


# -- heartbeat ---------------------------------------------------------------------


async def test_no_heartbeat_while_the_connection_is_busy(device):
    c = make_client(device, heartbeat_interval=0.3)
    await c.connect()
    for _ in range(8):
        await c.status()
        await asyncio.sleep(0.1)
    assert not any(cmd == p.HEART_BEAT for cmd, _ in device.received)
    await asyncio.sleep(0.6)  # idle now
    assert any(cmd == p.HEART_BEAT for cmd, _ in device.received)
    await c.close()


# -- on demand ---------------------------------------------------------------------


async def test_on_demand_connects_per_request_and_hangs_up(device):
    c = make_client(device, persistent=False, heartbeat_interval=0.05)
    assert await c.status() == {"1": False, "2": 100}
    assert not c.connected
    await c.set_dps({"1": True})
    assert not c.connected and c.stats.connects == 2
    await asyncio.sleep(0.2)
    assert not any(cmd == p.HEART_BEAT for cmd, _ in device.received)  # nothing to keep alive


async def test_on_demand_requests_queued_together_share_one_connection(device):
    c = make_client(device, persistent=False)
    await asyncio.gather(c.status(), c.set_dps({"1": True}), c.status())
    assert c.stats.connects == 1 and not c.connected


# -- logging -------------------------------------------------------------------------


async def test_logs_carry_command_sequence_and_return_code_but_never_payloads_or_keys(device, caplog):
    import logging

    secret = "SECRETVALUE"
    device.dps = {"1": secret}
    c = make_client(device, log_level=logging.INFO)
    with caplog.at_level(logging.DEBUG, logger="custom_components.tuya_lan"):
        await c.connect()
        await c.status()
        await c.set_dps({"1": "OTHERSECRET"})
        device.retcode = 1
        with pytest.raises(TuyaCommandRefused):
            await c.set_dps({"1": "x"})
        await c.close()
    text = caplog.text
    assert "cmd=" in text and "seq=" in text and "ret=1" in text
    assert KEY not in text and secret not in text and "OTHERSECRET" not in text
    assert "dps" not in text and "devId" not in text


async def test_a_non_json_reply_does_not_put_its_bytes_in_the_error():
    with pytest.raises(p.TuyaProtocolError) as e:
        p.parse_json(b"TOPSECRETBYTES")
    assert "TOPSECRET" not in str(e.value)


async def test_close_racing_a_connect_never_reports_a_wrong_key():
    """Before serialization this ended in TuyaAuthError('wrong local key') for a perfectly good key."""
    d = FakeDevice(KEY, "3.4", {"1": False})
    await d.start()
    try:
        c = make_client(d)
        out = await asyncio.gather(c.connect(), c.connect(), c.close(), c.status(), return_exceptions=True)
        assert not any(isinstance(o, p.TuyaAuthError) for o in out)
        await c.close()
        assert not c.connected
    finally:
        await d.stop()
