"""Smart Life QR import: cloud wrapper (SDK mocked) and the config-flow path. No network."""

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tuya_lan import cloud
from custom_components.tuya_lan import protocol as p
from custom_components.tuya_lan.const import DOMAIN, TUYA_CLIENT_ID, TUYA_SCHEMA
from custom_components.tuya_lan.detect import Detection, Unsupported
from custom_components.tuya_lan.discovery import DiscoveredDevice

SECRET_TOKEN = "SECRET-ACCESS-TOKEN"
SECRET_REFRESH = "SECRET-REFRESH-TOKEN"
KEY = "0123456789abcdef"
INFO = {
    "t": 1, "uid": "u", "expire_time": 7200, "access_token": SECRET_TOKEN, "refresh_token": SECRET_REFRESH,
    "terminal_id": "term", "endpoint": "https://apigw.example", "username": "me@example.com",
}
LOGIN = cloud.CloudLogin("USERCODE", INFO)
PLUG = cloud.CloudDevice("plug1", "Plug", KEY, "cz", "Smart Plug", Detection("switch", {"switch": "2"}))
LAMP = cloud.CloudDevice(
    "lamp1", "Lamp", "fedcba9876543210", "dj", "Bulb",
    Detection("light_cct", {"power": "20", "brightness": "22", "color_temp": "23"}),
)
LOCK = cloud.CloudDevice("lock1", "Door", KEY, "ms", "Lock", Unsupported("lock"))


# -- request_qr / poll_login ---------------------------------------------


def test_request_qr_uses_home_assistant_client_and_schema():
    control = MagicMock()
    control.qr_code.return_value = {"success": True, "result": {"qrcode": "TOK"}}
    assert cloud.request_qr(control, "UC") == ("TOK", None)
    control.qr_code.assert_called_once_with(TUYA_CLIENT_ID, TUYA_SCHEMA, "UC")


def test_request_qr_reports_server_error_and_network_error():
    control = MagicMock()
    control.qr_code.return_value = {"success": False, "msg": "bad code", "code": 1001}
    assert cloud.request_qr(control, "UC") == (None, cloud.CloudError("bad code", "1001"))
    control.qr_code.side_effect = requests.ConnectionError("https://x?token=SECRET")
    token, err = cloud.request_qr(control, "UC")
    assert token is None and "SECRET" not in err.msg


def test_poll_login_success_pending_and_network_error():
    control = MagicMock()
    control.login_result.return_value = (True, INFO)
    login, err = cloud.poll_login(control, "TOK", "UC")
    assert err is None and login == cloud.CloudLogin("UC", INFO)
    control.login_result.assert_called_with("TOK", TUYA_CLIENT_ID, "UC")
    control.login_result.return_value = (False, {"msg": "pending", "code": 2}, )
    assert cloud.poll_login(control, "TOK", "UC") == (None, cloud.CloudError("pending", "2"))
    control.login_result.side_effect = ValueError("bad json")
    assert cloud.poll_login(control, "TOK", "UC")[0] is None


# -- fetch_devices -------------------------------------------------------


def sdk_device(**over):
    base = dict(id="d1", name="Lamp", local_key=KEY, category="dj", product_name="Bulb", sub=False,
                status={"switch_led": True, "temp_value_v2": 3}, status_range={},
                local_strategy={20: {"status_code": "switch_led", "config_item": {}},
                                23: {"status_code": "temp_value_v2", "config_item": {}}})
    return SimpleNamespace(**{**base, **over})


def test_fetch_devices_describes_every_device_and_expires_token():
    devices = {
        "d1": sdk_device(),
        "d2": sdk_device(id="d2", local_key=""),
        "d3": sdk_device(id="d3", sub=True),
        "d4": sdk_device(id="d4", category="cz", status={"switch_1": True},
                         local_strategy={1: {"status_code": "switch_1", "config_item": {}}}),
    }
    with patch("custom_components.tuya_lan.cloud.Manager") as manager_cls:
        manager = manager_cls.return_value
        manager.device_map = devices
        result = {d.device_id: d.result for d in cloud.fetch_devices(LOGIN)}
    assert result["d1"] == Detection("light_cct", {"power": "20", "color_temp": "23"})
    assert result["d2"] == Unsupported("no_key") and result["d3"] == Unsupported("sub")
    assert result["d4"] == Detection("switch", {"switch": "1"})
    args = manager_cls.call_args.args
    assert args[:4] == (TUYA_CLIENT_ID, "USERCODE", "term", "https://apigw.example")
    manager.user_repository.unload.assert_called_once_with("term")


def test_fetch_devices_expires_token_even_when_listing_fails():
    with patch("custom_components.tuya_lan.cloud.Manager") as manager_cls:
        manager = manager_cls.return_value
        manager.update_device_cache.side_effect = requests.ConnectionError("boom")
        with pytest.raises(requests.ConnectionError):
            cloud.fetch_devices(LOGIN)
    manager.user_repository.unload.assert_called_once_with("term")


def test_fetch_devices_survives_failing_unload():
    with patch("custom_components.tuya_lan.cloud.Manager") as manager_cls:
        manager = manager_cls.return_value
        manager.device_map = {}
        manager.user_repository.unload.side_effect = RuntimeError("x")
        assert cloud.fetch_devices(LOGIN) == []


# -- config flow ---------------------------------------------------------
# Order: 1 QR scan (skipped when the account's devices are cached), 2 scan the network,
# 3 tick devices, 4 import them all.

CF = "custom_components.tuya_lan.config_flow"
CACHE = "tuya_lan_account_devices"
LAN = {
    "plug1": DiscoveredDevice("plug1", "192.168.1.50", "3.4"),
    "stranger": DiscoveredDevice("stranger", "192.168.1.99", "3.3"),
    "v35": DiscoveredDevice("v35", "192.168.1.70", "3.5"),
}


def qr_data(result):
    (marker,) = [k for k in result["data_schema"].schema if str(k) == "QR"]
    return result["data_schema"].schema[marker].config["data"]


def defaults(result):
    return {str(k): k.default() for k in result["data_schema"].schema}


def options(result):
    (key,) = [k for k in result["data_schema"].schema if str(k) == "devices"]
    return {o["value"]: o["label"] for o in result["data_schema"].schema[key].config["options"]}


async def menu(hass):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert r["type"] is FlowResultType.MENU and r["menu_options"][0] == "smartlife"
    return r


async def to_pick(hass, devices=(PLUG, LAMP, LOCK), lan=None):
    """Menu -> User Code -> QR -> (cloud mocked) -> network scan (mocked) -> the list."""
    r = await menu(hass)
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "smartlife"})
    assert r["step_id"] == "smartlife"
    with patch.object(cloud, "request_qr", return_value=("QRTOKEN", None)):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"user_code": " UC1 "})
    assert r["step_id"] == "smartlife_scan" and qr_data(r) == "tuyaSmart--qrLogin?token=QRTOKEN"
    with patch.object(cloud, "poll_login", return_value=(LOGIN, None)) as poll, \
         patch.object(cloud, "fetch_devices", return_value=list(devices)), \
         patch(f"{CF}.async_discover", return_value=LAN if lan is None else lan):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert poll.call_args.args[1:] == ("QRTOKEN", "UC1")
    assert r["step_id"] == "smartlife_pick"
    return r


async def to_pick_cached(hass, devices, lan=None):
    """A second import: the account's devices are already cached, so there is no QR step."""
    hass.data[CACHE] = list(devices)
    r = await menu(hass)
    with patch(f"{CF}.async_discover", return_value=LAN if lan is None else lan), \
         patch.object(cloud, "request_qr") as qr:
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "smartlife"})
    qr.assert_not_called()
    assert r["step_id"] == "smartlife_pick"
    return r


async def tick(hass, r, ids, **extra):
    return await hass.config_entries.flow.async_configure(r["flow_id"], {"devices": ids, **extra})


async def test_list_merges_account_and_network_with_a_status_for_each(hass):
    r = await to_pick(hass)
    assert options(r) == {
        "plug1": "Plug (Smart Plug): ready, 192.168.1.50, protocol 3.4",
        "lamp1": "Lamp (Bulb): in your account but not heard on the LAN (off at the wall, on another network or VLAN, or UDP broadcasts blocked): you will be asked for its IP address",
    }
    assert defaults(r)["devices"] == ["plug1"] and defaults(r)["rescan"] is False and defaults(r)["forget_login"] is False
    text = r["description_placeholders"]["skipped"]
    assert "Door (Lock): unsupported: Wi-Fi/battery door locks sleep" in text
    assert "stranger: seen on the LAN at 192.168.1.99, but not in this account" in text
    assert "v35: seen on the LAN" in text


async def test_added_devices_are_listed_as_added_not_offered(hass):
    MockConfigEntry(domain=DOMAIN, unique_id="plug1", data={"host": "192.168.1.50"}).add_to_hass(hass)
    r = await to_pick(hass)
    assert "plug1" not in options(r)
    assert "Plug (Smart Plug): already added" in r["description_placeholders"]["skipped"]


async def test_nothing_ticked_asks_again(hass):
    r = await to_pick(hass)
    r = await tick(hass, r, [])
    assert r["step_id"] == "smartlife_pick" and r["errors"] == {"base": "none_selected"}


async def test_list_is_still_shown_when_nothing_can_be_imported_so_the_network_can_be_rescanned(hass):
    r = await to_pick(hass, [LOCK], lan={})
    assert options(r) == {} and "door locks sleep" in r["description_placeholders"]["skipped"]


async def test_chosen_devices_are_imported_in_one_go_after_a_single_qr_scan(hass, caplog):
    caplog.set_level(logging.DEBUG)
    ok1 = cloud.CloudDevice("a", "Alpha", "aaaaaaaaaaaaaaaa", "cz", "P", Detection("switch", {"switch": "2"}))
    bad = cloud.CloudDevice("b", "Bravo", "bbbbbbbbbbbbbbbb", "cz", "P", Detection("switch", {"switch": "1"}))
    ok2 = cloud.CloudDevice("c", "Charlie", "cccccccccccccccc", "dj", "P", Detection("light_dimmer", {"power": "1"}))
    lan = {n: DiscoveredDevice(n, f"10.0.0.{i}", "3.3") for i, n in enumerate("abc", 1)}
    r = await to_pick(hass, [ok1, bad, ok2], lan)
    assert defaults(r)["devices"] == ["a", "b", "c"]
    seen_args = []

    async def validate(host, dev_id, key, version, *a):
        seen_args.append((host, dev_id, version))
        if dev_id == "b":
            raise p.TuyaConnectionError("down")

    with patch(f"{CF}.validate_connection", side_effect=validate), \
         patch("custom_components.tuya_lan.async_setup_entry", return_value=True):
        r = await tick(hass, r, ["a", "b", "c"])
        await hass.async_block_till_done()
    assert r["type"] is FlowResultType.ABORT and r["reason"] == "bulk_result"
    summary = r["description_placeholders"]["summary"]
    assert summary == "Added: Alpha, Charlie. Not added: Bravo (could not connect to the device)."
    assert sorted(seen_args) == [("10.0.0.1", "a", "3.3"), ("10.0.0.2", "b", "3.3"), ("10.0.0.3", "c", "3.3")]
    entries = {e.unique_id: e for e in hass.config_entries.async_entries(DOMAIN)}
    assert set(entries) == {"a", "c"}
    assert entries["a"].data == {"host": "10.0.0.1", "device_id": "a", "local_key": "aaaaaaaaaaaaaaaa",
                                 "protocol_version": "3.3", "profile": "switch", "datapoints": {"switch": "2"}}
    assert entries["a"].title == "Alpha" and entries["c"].data["datapoints"] == {"power": "1"}
    blob = summary + repr(r) + caplog.text
    assert "aaaaaaaa" not in blob and "cccccccc" not in blob and SECRET_TOKEN not in blob and SECRET_REFRESH not in blob
    assert "me@example.com" not in blob


async def test_qr_result_is_cached_in_memory_without_tokens(hass):
    await to_pick(hass, [PLUG, LAMP])
    cached = hass.data[CACHE]
    assert [d.device_id for d in cached] == ["plug1", "lamp1"]
    assert SECRET_TOKEN not in repr(cached) and SECRET_REFRESH not in repr(cached)


async def test_empty_account_is_cached_too(hass):
    r = await to_pick(hass, [])
    assert hass.data[CACHE] == [] and options(r) == {}


async def test_cloud_failure_aborts_without_leaking_and_caches_nothing(hass):
    r = await menu(hass)
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "smartlife"})
    with patch.object(cloud, "request_qr", return_value=("QRTOKEN", None)):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"user_code": "UC"})
    with patch.object(cloud, "poll_login", return_value=(LOGIN, None)), \
         patch.object(cloud, "fetch_devices", side_effect=requests.ConnectionError(f"?access_token={SECRET_TOKEN}")):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert r["type"] is FlowResultType.ABORT and r["reason"] == "cloud_error"
    assert SECRET_TOKEN not in repr(r) and CACHE not in hass.data


async def test_second_import_skips_the_qr_scan(hass):
    r = await to_pick_cached(hass, [PLUG, LAMP])
    assert list(options(r)) == ["plug1", "lamp1"]
    r = await tick(hass, r, ["plug1"])
    assert r["step_id"] == "smartlife_confirm"  # one device: the single-device confirmation
    d = defaults(r)
    assert d == {"name": "Plug", "host": "192.168.1.50", "protocol_version": "3.4", "profile": "switch"}
    with patch(f"{CF}.validate_connection") as validate, patch("custom_components.tuya_lan.async_setup_entry", return_value=True):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], d)
    assert validate.await_args.args == ("192.168.1.50", "plug1", KEY, "3.4")
    assert r["type"] is FlowResultType.CREATE_ENTRY and r["data"]["datapoints"] == {"switch": "2"}
    assert hass.data[CACHE] == [PLUG, LAMP]  # still cached for the next one


async def test_forget_clears_the_cache_and_asks_for_a_new_qr_scan(hass):
    r = await to_pick_cached(hass, [PLUG])
    r = await tick(hass, r, ["plug1"], forget_login=True)
    assert r["step_id"] == "smartlife" and CACHE not in hass.data
    with patch.object(cloud, "request_qr", return_value=("QRTOKEN2", None)):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"user_code": "UC"})
    assert r["step_id"] == "smartlife_scan" and qr_data(r).endswith("QRTOKEN2")


async def test_cloud_only_device_asks_for_its_ip_then_imports_with_the_others(hass):
    r = await to_pick_cached(hass, [PLUG, LAMP])
    r = await tick(hass, r, ["plug1", "lamp1"])
    assert r["step_id"] == "smartlife_fix" and r["description_placeholders"] == {"device": "Lamp"}
    with patch(f"{CF}.validate_connection") as validate, patch("custom_components.tuya_lan.async_setup_entry", return_value=True):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"host": " 10.0.0.7 ", "protocol_version": "3.3"})
        await hass.async_block_till_done()
    assert r["description_placeholders"]["summary"] == "Added: Plug, Lamp."
    assert sorted(c.args[:2] for c in validate.await_args_list) == [("10.0.0.7", "lamp1"), ("192.168.1.50", "plug1")]


async def test_bulk_import_reports_unexpected_errors_without_details(hass):
    a = cloud.CloudDevice("a", "Alpha", KEY, "cz", "P", Detection("switch", {"switch": "1"}))
    b = cloud.CloudDevice("b", "Bravo", KEY, "cz", "P", Detection("switch", {"switch": "1"}))
    lan = {"a": DiscoveredDevice("a", "10.0.0.1", "3.3"), "b": DiscoveredDevice("b", "10.0.0.2", "3.3")}
    r = await to_pick_cached(hass, [a, b], lan)

    async def validate(host, dev_id, *rest):
        raise RuntimeError(f"secret {KEY}") if dev_id == "a" else p.TuyaAuthError("nope")

    with patch(f"{CF}.validate_connection", side_effect=validate):
        r = await tick(hass, r, ["a", "b"])
    assert r["description_placeholders"]["summary"] == (
        "Added: nothing. Not added: Alpha (unexpected error), Bravo (the device rejected the key or protocol version)."
    )
    assert KEY not in repr(r)


async def test_single_device_connection_errors_keep_the_form(hass):
    r = await to_pick_cached(hass, [PLUG])
    r = await tick(hass, r, ["plug1"])
    form = {"name": "Plug", "host": "10.0.0.2", "protocol_version": "3.3", "profile": "switch"}
    for exc, error in ((p.TuyaAuthError("x"), "invalid_auth"), (p.TuyaConnectionError("x"), "cannot_connect")):
        with patch(f"{CF}.validate_connection", side_effect=exc):
            r = await hass.config_entries.flow.async_configure(r["flow_id"], form)
        assert r["errors"] == {"base": error}
    with patch(f"{CF}.validate_connection"), patch("custom_components.tuya_lan.async_setup_entry", return_value=True):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {**form, "profile": "light_dimmer"})
    assert r["data"]["profile"] == "light_dimmer" and "datapoints" not in r["data"]  # detected ids belong to the detected profile


async def test_rescan_listens_again_without_a_qr_scan_and_keeps_ticks(hass):
    r = await to_pick(hass, [PLUG, LAMP], lan={})
    assert defaults(r)["devices"] == [] and "not heard on the LAN" in options(r)["plug1"]
    with patch.object(cloud, "poll_login") as poll, patch.object(cloud, "request_qr") as qr, \
         patch(f"{CF}.async_discover", return_value={"lamp1": DiscoveredDevice("lamp1", "10.0.0.9", "3.3")}) as disc:
        r = await tick(hass, r, ["lamp1"], rescan=True)
    disc.assert_called_once()
    poll.assert_not_called()
    qr.assert_not_called()
    assert r["step_id"] == "smartlife_pick" and not r.get("errors")
    assert defaults(r)["devices"] == ["lamp1"] and "ready, 10.0.0.9" in options(r)["lamp1"]
    assert "not heard" in options(r)["plug1"]


async def test_scan_updates_the_stored_ip_of_an_added_device_that_moved(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="plug1", data={"host": "192.168.1.10", "device_id": "plug1"})
    entry.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await to_pick(hass)
    assert entry.data["host"] == "192.168.1.50"
    reload.assert_called_once_with(entry.entry_id)


async def test_bad_user_code_shows_server_message(hass):
    r = await menu(hass)
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "smartlife"})
    with patch.object(cloud, "request_qr", return_value=(None, cloud.CloudError("invalid user code", "1004"))):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"user_code": "nope"})
    assert r["step_id"] == "smartlife" and r["errors"] == {"base": "login_error"}
    assert r["description_placeholders"] == {"msg": "invalid user code", "code": "1004"}


async def test_unscanned_code_refreshes_qr_and_retries(hass):
    r = await menu(hass)
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "smartlife"})
    with patch.object(cloud, "request_qr", return_value=("QRTOKEN", None)):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"user_code": "UC"})
    with patch.object(cloud, "poll_login", return_value=(None, cloud.CloudError("not scanned", "5"))), \
         patch.object(cloud, "request_qr", return_value=("QRTOKEN2", None)):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert r["step_id"] == "smartlife_scan" and r["errors"] == {"base": "login_error"}
    assert qr_data(r).endswith("QRTOKEN2")
