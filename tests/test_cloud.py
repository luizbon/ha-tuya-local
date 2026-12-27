"""Smart Life QR import: cloud wrapper (SDK mocked) and the config-flow path. No network."""

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tuya_local import cloud
from custom_components.tuya_local import protocol as p
from custom_components.tuya_local.const import DOMAIN, TUYA_CLIENT_ID, TUYA_SCHEMA
from custom_components.tuya_local.discovery import DiscoveredDevice

SECRET_TOKEN = "SECRET-ACCESS-TOKEN"
SECRET_REFRESH = "SECRET-REFRESH-TOKEN"
KEY = "0123456789abcdef"
INFO = {
    "t": 1, "uid": "u", "expire_time": 7200, "access_token": SECRET_TOKEN, "refresh_token": SECRET_REFRESH,
    "terminal_id": "term", "endpoint": "https://apigw.example", "username": "me@example.com",
}
LOGIN = cloud.CloudLogin("USERCODE", INFO)
PLUG = cloud.CloudDevice("plug1", "Plug", KEY, "cz", "Smart Plug", "switch")
LAMP = cloud.CloudDevice("lamp1", "Lamp", "fedcba9876543210", "dj", "Bulb", "light_cct")


# -- profile suggestion --------------------------------------------------


@pytest.mark.parametrize(
    ("category", "codes", "profile"),
    [
        ("cz", {"switch_1"}, "switch"),
        ("kg", set(), "switch"),
        ("dj", {"switch_led", "bright_value_v2"}, "light_dimmer"),
        ("dj", {"switch_led", "bright_value_v2", "temp_value_v2"}, "light_cct"),
        ("unknown", {"temp_value"}, "switch"),
    ],
)
def test_suggest_profile(category, codes, profile):
    assert cloud.suggest_profile(category, codes) == profile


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
                status={"switch_led": True, "temp_value_v2": 3})
    return SimpleNamespace(**{**base, **over})


def test_fetch_devices_maps_filters_and_expires_token():
    devices = {
        "d1": sdk_device(),
        "d2": sdk_device(id="d2", local_key=""),  # no local key: unusable
        "d3": sdk_device(id="d3", sub=True),  # zigbee/BLE child: no direct LAN endpoint
        "d4": sdk_device(id="d4", category="cz", status={"switch_1": True}),
    }
    with patch("custom_components.tuya_local.cloud.Manager") as manager_cls:
        manager = manager_cls.return_value
        manager.device_map = devices
        result = cloud.fetch_devices(LOGIN)
    assert [(d.device_id, d.profile) for d in result] == [("d1", "light_cct"), ("d4", "switch")]
    args = manager_cls.call_args.args
    assert args[:4] == (TUYA_CLIENT_ID, "USERCODE", "term", "https://apigw.example")
    manager.user_repository.unload.assert_called_once_with("term")


def test_fetch_devices_expires_token_even_when_listing_fails():
    with patch("custom_components.tuya_local.cloud.Manager") as manager_cls:
        manager = manager_cls.return_value
        manager.update_device_cache.side_effect = requests.ConnectionError("boom")
        with pytest.raises(requests.ConnectionError):
            cloud.fetch_devices(LOGIN)
    manager.user_repository.unload.assert_called_once_with("term")


def test_fetch_devices_survives_failing_unload():
    with patch("custom_components.tuya_local.cloud.Manager") as manager_cls:
        manager = manager_cls.return_value
        manager.device_map = {}
        manager.user_repository.unload.side_effect = RuntimeError("x")
        assert cloud.fetch_devices(LOGIN) == []


# -- config flow ---------------------------------------------------------

CF = "custom_components.tuya_local.config_flow"


async def start(hass):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert r["type"] is FlowResultType.MENU and "smartlife" in r["menu_options"]
    return await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "smartlife"})


async def to_scan(hass):
    r = await start(hass)
    with patch.object(cloud, "request_qr", return_value=("QRTOKEN", None)):
        return await hass.config_entries.flow.async_configure(r["flow_id"], {"user_code": " UC1 "})


def qr_data(result):
    (marker,) = [k for k in result["data_schema"].schema if str(k) == "QR"]
    return result["data_schema"].schema[marker].config["data"]


async def test_qr_flow_creates_entry_without_tokens(hass, caplog):
    caplog.set_level(logging.DEBUG)
    r = await to_scan(hass)
    assert r["step_id"] == "smartlife_scan"
    assert qr_data(r) == "tuyaSmart--qrLogin?token=QRTOKEN"
    found = {"plug1": DiscoveredDevice("plug1", "192.168.1.50", "3.4")}
    with patch.object(cloud, "poll_login", return_value=(LOGIN, None)) as poll, \
         patch.object(cloud, "fetch_devices", return_value=[PLUG, LAMP]), \
         patch(f"{CF}.async_discover", return_value=found):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    poll.assert_called_once()
    assert poll.call_args.args[1:] == ("QRTOKEN", "UC1")
    assert r["step_id"] == "smartlife_pick"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"device_id": "plug1"})
    assert r["step_id"] == "smartlife_confirm"
    defaults = {str(k): k.default() for k in r["data_schema"].schema}
    assert defaults == {"name": "Plug", "host": "192.168.1.50", "protocol_version": "3.4", "profile": "switch"}
    assert "local_key" not in defaults  # the key is never sent to the browser
    with patch(f"{CF}.validate_connection") as validate, patch("custom_components.tuya_local.async_setup_entry", return_value=True):
        r = await hass.config_entries.flow.async_configure(
            r["flow_id"], {"name": "Plug", "host": "192.168.1.50", "protocol_version": "3.4", "profile": "switch"}
        )
    validate.assert_awaited_once()
    assert validate.await_args.args == ("192.168.1.50", "plug1", KEY, "3.4")
    assert r["type"] is FlowResultType.CREATE_ENTRY
    assert r["data"] == {"host": "192.168.1.50", "device_id": "plug1", "local_key": KEY,
                         "protocol_version": "3.4", "profile": "switch"}
    blob = repr(r["data"]) + caplog.text
    assert SECRET_TOKEN not in blob and SECRET_REFRESH not in blob and "me@example.com" not in blob


async def test_qr_flow_undiscovered_device_needs_host_and_uses_cloud_profile(hass):
    r = await to_scan(hass)
    with patch.object(cloud, "poll_login", return_value=(LOGIN, None)), \
         patch.object(cloud, "fetch_devices", return_value=[LAMP]), \
         patch(f"{CF}.async_discover", return_value={}):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"device_id": "lamp1"})
    defaults = {str(k): k.default() for k in r["data_schema"].schema}
    assert defaults["host"] == "" and defaults["protocol_version"] == "3.3" and defaults["profile"] == "light_cct"
    with patch(f"{CF}.validate_connection", side_effect=p.TuyaAuthError("x")):
        r = await hass.config_entries.flow.async_configure(
            r["flow_id"], {"name": "Lamp", "host": "10.0.0.2", "protocol_version": "3.3", "profile": "light_cct"}
        )
    assert r["errors"] == {"base": "invalid_auth"}
    with patch(f"{CF}.validate_connection", side_effect=p.TuyaConnectionError("x")):
        r = await hass.config_entries.flow.async_configure(
            r["flow_id"], {"name": "Lamp", "host": "10.0.0.2", "protocol_version": "3.3", "profile": "light_cct"}
        )
    assert r["errors"] == {"base": "cannot_connect"}


async def test_bad_user_code_shows_server_message(hass):
    r = await start(hass)
    with patch.object(cloud, "request_qr", return_value=(None, cloud.CloudError("invalid user code", "1004"))):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"user_code": "nope"})
    assert r["step_id"] == "smartlife" and r["errors"] == {"base": "login_error"}
    assert r["description_placeholders"] == {"msg": "invalid user code", "code": "1004"}


async def test_unscanned_code_refreshes_qr_and_retries(hass):
    r = await to_scan(hass)
    with patch.object(cloud, "poll_login", return_value=(None, cloud.CloudError("not scanned", "5"))), \
         patch.object(cloud, "request_qr", return_value=("QRTOKEN2", None)):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert r["step_id"] == "smartlife_scan" and r["errors"] == {"base": "login_error"}
    assert qr_data(r).endswith("QRTOKEN2")


async def test_cloud_failure_aborts_without_leaking(hass):
    r = await to_scan(hass)
    with patch.object(cloud, "poll_login", return_value=(LOGIN, None)), \
         patch.object(cloud, "fetch_devices", side_effect=requests.ConnectionError(f"?access_token={SECRET_TOKEN}")):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert r["type"] is FlowResultType.ABORT and r["reason"] == "cloud_error"
    assert SECRET_TOKEN not in repr(r)


async def test_already_configured_devices_are_hidden(hass):
    MockConfigEntry(domain=DOMAIN, unique_id="plug1", data={}).add_to_hass(hass)
    r = await to_scan(hass)
    with patch.object(cloud, "poll_login", return_value=(LOGIN, None)), \
         patch.object(cloud, "fetch_devices", return_value=[PLUG, LAMP]), \
         patch(f"{CF}.async_discover", return_value={}):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert list(r["data_schema"].schema[next(iter(r["data_schema"].schema))].container) == ["lamp1"]


async def test_nothing_new_aborts(hass):
    MockConfigEntry(domain=DOMAIN, unique_id="plug1", data={}).add_to_hass(hass)
    r = await to_scan(hass)
    with patch.object(cloud, "poll_login", return_value=(LOGIN, None)), patch.object(cloud, "fetch_devices", return_value=[PLUG]):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert r["type"] is FlowResultType.ABORT and r["reason"] == "no_cloud_devices"
