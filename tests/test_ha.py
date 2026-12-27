"""Config flow and entity tests against Home Assistant with a fake device on localhost."""

from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tuya_lan import protocol as p
from custom_components.tuya_lan.const import DOMAIN
from custom_components.tuya_lan.discovery import DiscoveredDevice

from .fake_device import FakeDevice

KEY = "0123456789abcdef"


@pytest.fixture
async def device():
    d = FakeDevice(KEY, "3.3", {"1": False})
    await d.start()
    yield d
    await d.stop()


def entry_data(device, profile="switch"):
    return {"host": "127.0.0.1", "port": device.port, "device_id": "dev1", "local_key": KEY,
            "protocol_version": device.version, "profile": profile}


async def setup_entry(hass, device, profile):
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data(device, profile), unique_id="dev1", title="Lamp")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


# -- config flow ---------------------------------------------------------


async def _to_manual(hass):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert r["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "manual"})


def form_input(**over):
    base = {"name": "Lamp", "host": "127.0.0.1", "device_id": "dev1", "local_key": KEY,
            "protocol_version": "3.3", "profile": "switch"}
    return {**base, **over}


async def test_manual_flow_creates_entry(hass: HomeAssistant, device):
    r = await _to_manual(hass)
    assert r["type"] is FlowResultType.FORM
    with patch("custom_components.tuya_lan.config_flow.DEFAULT_PORT", device.port), \
         patch("custom_components.tuya_lan.config_flow.validate_connection.__defaults__", (device.port,)), \
         patch("custom_components.tuya_lan.async_setup_entry", return_value=True):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], form_input())
    assert r["type"] is FlowResultType.CREATE_ENTRY
    assert r["title"] == "Lamp"
    assert r["data"]["device_id"] == "dev1" and r["data"]["local_key"] == KEY
    assert "name" not in r["data"]


@pytest.mark.parametrize(
    ("exc", "error"),
    [(p.TuyaConnectionError("x"), "cannot_connect"), (p.TuyaAuthError("x"), "invalid_auth")],
)
async def test_manual_flow_errors_then_recovers(hass, exc, error):
    r = await _to_manual(hass)
    with patch("custom_components.tuya_lan.config_flow.validate_connection", side_effect=exc):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], form_input())
    assert r["type"] is FlowResultType.FORM and r["errors"] == {"base": error}
    with patch("custom_components.tuya_lan.config_flow.validate_connection"), \
         patch("custom_components.tuya_lan.async_setup_entry", return_value=True):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], form_input())
    assert r["type"] is FlowResultType.CREATE_ENTRY


async def test_auto_protocol_finds_the_version_the_device_speaks(hass):
    d = FakeDevice(KEY, "3.5", {"1": False})
    await d.start()
    try:
        r = await _to_manual(hass)
        with patch("custom_components.tuya_lan.config_flow.validate_connection.__defaults__", (d.port,)), \
             patch("custom_components.tuya_lan.async_setup_entry", return_value=True):
            r = await hass.config_entries.flow.async_configure(r["flow_id"], form_input(protocol_version="auto"))
    finally:
        await d.stop()
    assert r["type"] is FlowResultType.CREATE_ENTRY and r["data"]["protocol_version"] == "3.5"


async def test_check_connection_auto_tries_newest_first_and_stops_when_unreachable():
    from custom_components.tuya_lan.config_flow import check_connection

    tried = []

    async def fake(host, dev, key, version):
        tried.append(version)
        if version != "3.3":
            raise p.TuyaProtocolError("not this one")

    with patch("custom_components.tuya_lan.config_flow.validate_connection", fake):
        assert await check_connection("h", "d", KEY, "auto") == "3.3"
        assert tried == ["3.5", "3.4", "3.3"]
    tried.clear()
    with patch("custom_components.tuya_lan.config_flow.validate_connection", fake), pytest.raises(p.TuyaProtocolError):
        await check_connection("h", "d", KEY, "3.4")  # a version chosen by hand is tried alone
    assert tried == ["3.4"]
    tried.clear()

    async def unreachable(host, dev, key, version):
        tried.append(version)
        raise p.TuyaUnreachable("no route")

    with patch("custom_components.tuya_lan.config_flow.validate_connection", unreachable), pytest.raises(p.TuyaUnreachable):
        await check_connection("h", "d", KEY, "auto")
    assert tried == ["3.5"]

    async def wrong_key(host, dev, key, version):
        raise p.TuyaAuthError("key") if version == "3.4" else p.TuyaProtocolError("junk")

    with patch("custom_components.tuya_lan.config_flow.validate_connection", wrong_key), pytest.raises(p.TuyaAuthError):
        await check_connection("h", "d", KEY, "auto")


async def test_bad_key_length(hass):
    r = await _to_manual(hass)
    r = await hass.config_entries.flow.async_configure(r["flow_id"], form_input(local_key="short"))
    assert r["errors"] == {"local_key": "invalid_local_key"}


async def test_duplicate_device_aborts(hass):
    MockConfigEntry(domain=DOMAIN, unique_id="dev1", data={}).add_to_hass(hass)
    r = await _to_manual(hass)
    r = await hass.config_entries.flow.async_configure(r["flow_id"], form_input())
    assert r["type"] is FlowResultType.ABORT and r["reason"] == "already_configured"


async def test_discover_prefills_manual_step(hass):
    found = {"dev9": DiscoveredDevice("dev9", "10.0.0.9", "3.4")}
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch("custom_components.tuya_lan.config_flow.async_discover", return_value=found):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "discover"})
        assert r["step_id"] == "discover"
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"device_id": "dev9"})
    assert r["step_id"] == "manual"
    keys = {str(k): k.default() for k in r["data_schema"].schema if hasattr(k, "default")}
    assert keys["host"] == "10.0.0.9" and keys["protocol_version"] == "3.4" and keys["device_id"] == "dev9"


async def test_discover_nothing_falls_back_to_manual(hass):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch("custom_components.tuya_lan.config_flow.async_discover", return_value={}):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "discover"})
    assert r["step_id"] == "manual" and r["errors"] == {"base": "no_devices_found"}


# -- entities ------------------------------------------------------------


async def test_switch_state_transitions(hass, device):
    await setup_entry(hass, device, "switch")
    assert hass.states.get("switch.lamp").state == STATE_OFF
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.lamp"}, blocking=True)
    assert device.dps["1"] is True
    assert hass.states.get("switch.lamp").state == STATE_ON
    device.push({"1": False})  # physical button press
    await hass.async_block_till_done()
    await _wait_state(hass, "switch.lamp", STATE_OFF)


async def _wait_state(hass, entity, state):
    import asyncio
    for _ in range(50):
        await hass.async_block_till_done()
        if hass.states.get(entity).state == state:
            return
        await asyncio.sleep(0.02)
    assert hass.states.get(entity).state == state


async def test_light_brightness_and_color_temp(hass, device):
    device.dps = {"20": False, "22": 10, "23": 0}
    await setup_entry(hass, device, "light_cct")
    assert hass.states.get("light.lamp").state == STATE_OFF
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": "light.lamp", "brightness": 255, "color_temp_kelvin": 6500}, blocking=True
    )
    assert device.dps == {"20": True, "22": 1000, "23": 1000}
    s = hass.states.get("light.lamp")
    assert s.state == STATE_ON and s.attributes["brightness"] == 255 and s.attributes["color_temp_kelvin"] == 6500
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.lamp", "brightness": 128}, blocking=True)
    assert 500 <= device.dps["22"] <= 510
    await hass.services.async_call("light", "turn_off", {"entity_id": "light.lamp"}, blocking=True)
    assert device.dps["20"] is False


async def test_dimmer_light_has_brightness_only(hass, device):
    device.dps = {"1": True, "2": 505}
    await setup_entry(hass, device, "light_dimmer")
    s = hass.states.get("light.lamp")
    assert s.attributes["supported_color_modes"] == ["brightness"]
    assert 126 <= s.attributes["brightness"] <= 130


async def test_entity_unavailable_when_device_unreachable(hass, device):
    entry = await setup_entry(hass, device, "switch")
    device.silent = True
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("switch.lamp").state == STATE_UNAVAILABLE
    device.silent = False
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("switch.lamp").state == STATE_OFF
    assert await hass.config_entries.async_unload(entry.entry_id)


# -- datapoints detected from the cloud ------------------------------------


async def test_entry_with_detected_datapoints_uses_them(hass, device):
    device.dps = {"7": False, "8": 10}
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="dev1",
        title="Lamp",
        data={**entry_data(device, "light_dimmer"), "datapoints": {"power": "7", "brightness": "8", "brightness_range": [1, 255]}},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.lamp", "brightness": 255}, blocking=True)
    assert device.dps == {"7": True, "8": 255}


async def test_switch_entry_with_detected_datapoint(hass, device):
    device.dps = {"3": False}
    entry = MockConfigEntry(domain=DOMAIN, unique_id="dev1", title="Lamp",
                            data={**entry_data(device, "switch"), "datapoints": {"switch": "3"}})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.lamp"}, blocking=True)
    assert device.dps["3"] is True


async def test_watcher_is_shared_and_stopped_with_the_last_entry(hass, device):
    from unittest.mock import patch

    started, stopped = [], []

    class Watcher:
        def __init__(self, on_device, **kwargs):
            self.on_device = on_device

        async def async_start(self):
            started.append(self)

        def stop(self):
            stopped.append(self)

    with patch("custom_components.tuya_lan.DiscoveryWatcher", Watcher):
        one = await setup_entry(hass, device, "switch")
        two = MockConfigEntry(domain=DOMAIN, data={**entry_data(device), "device_id": "dev2"}, unique_id="dev2", title="B")
        two.add_to_hass(hass)
        assert await hass.config_entries.async_setup(two.entry_id)
        await hass.async_block_till_done()
        assert len(started) == 1
        from custom_components.tuya_lan.discovery import DiscoveredDevice

        with patch.object(hass.config_entries, "async_schedule_reload") as reload:
            started[0].on_device(DiscoveredDevice("dev1", "10.1.1.1", "3.3"))  # a broadcast from the moved device
        assert one.data["host"] == "10.1.1.1"
        reload.assert_called_once_with(one.entry_id)
        assert await hass.config_entries.async_unload(one.entry_id)
        assert not stopped
        assert await hass.config_entries.async_unload(two.entry_id)
        assert stopped == started
