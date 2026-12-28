"""Colour temperature: same Kelvin as Home Assistant's Tuya integration, adjustable range, existing entries."""

from types import SimpleNamespace

import pytest
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from tuya_device_handlers.device_wrapper.light import ColorTempWrapper
from tuya_device_handlers.type_information_ex import ColorTempTypeInformationEx

from custom_components.tuya_lan.const import DOMAIN
from custom_components.tuya_lan.profiles import LightMapping, kelvin_to_raw, raw_to_kelvin, resolve_profile

from .fake_device import FakeDevice

KEY = "0123456789abcdef"


def cloud_wrapper(raw_min, raw_max, kelvin=None):
    """Home Assistant's own Tuya colour temperature conversion, the oracle."""
    cls = ColorTempTypeInformationEx
    if kelvin:
        cls = type("Custom", (ColorTempTypeInformationEx,), {"min_kelvin": kelvin[0], "max_kelvin": kelvin[1]})
    info = cls(dpcode="temp_value_v2", type_data="{}", min=raw_min, max=raw_max, scale=0, step=1, unit=None, report_type=None)
    return ColorTempWrapper("temp_value_v2", info)


CASES = [((0, 1000), None), ((0, 255), None), ((0, 1000), (1500, 5000)), ((10, 990), (2700, 6500))]


@pytest.mark.parametrize(("raw_range", "kelvin"), CASES)
def test_local_and_cloud_agree_on_kelvin_for_every_raw_value(raw_range, kelvin):
    wrapper = cloud_wrapper(*raw_range, kelvin)
    m = LightMapping(power_dp="1", color_temp_range=raw_range, **({} if not kelvin else {"min_kelvin": kelvin[0], "max_kelvin": kelvin[1]}))
    for raw in range(raw_range[0], raw_range[1] + 1, 7):
        device = SimpleNamespace(status={"temp_value_v2": raw})
        assert raw_to_kelvin(m, raw) == wrapper.read_device_status(device)


@pytest.mark.parametrize(("raw_range", "kelvin"), CASES)
def test_local_and_cloud_agree_on_the_raw_value_written_for_a_kelvin(raw_range, kelvin):
    wrapper = cloud_wrapper(*raw_range, kelvin)
    lo, hi = kelvin or (2000, 6500)
    m = LightMapping(power_dp="1", color_temp_range=raw_range, min_kelvin=lo, max_kelvin=hi)
    device = SimpleNamespace(status={})
    for k in range(lo, hi + 1, 97):
        assert kelvin_to_raw(m, k) == wrapper._convert_value_to_raw_value(device, k)


def test_the_default_range_is_the_one_the_cloud_integration_uses_not_2700():
    m = LightMapping(power_dp="1")
    assert (m.min_kelvin, m.max_kelvin) == (ColorTempWrapper.MIN_KELVIN, ColorTempWrapper.MAX_KELVIN) == (2000, 6500)
    assert kelvin_to_raw(m, 2000) == 0 and kelvin_to_raw(m, 6500) == 1000
    assert raw_to_kelvin(m, 0) == 2000 and raw_to_kelvin(m, 1000) == 6500


def test_half_way_is_not_the_arithmetic_middle_because_the_scale_is_mireds():
    assert raw_to_kelvin(LightMapping(power_dp="1"), 500) == 3059


def test_out_of_range_kelvin_and_raw_are_clamped():
    m = LightMapping(power_dp="1")
    assert kelvin_to_raw(m, 1000) == 0 and kelvin_to_raw(m, 10000) == 1000
    assert raw_to_kelvin(m, -5) == 2000 and raw_to_kelvin(m, 5000) == 6500


def test_options_beat_stored_datapoints_which_beat_the_defaults():
    data = {"profile": "light_cct", "datapoints": {"power": "20", "color_temp": "23", "min_kelvin": 2200}}
    assert resolve_profile({"profile": "light_cct"}).light.min_kelvin == 2000  # entries that stored nothing
    assert resolve_profile(data).light.min_kelvin == 2200
    assert resolve_profile(data, {"min_kelvin": 1800, "max_kelvin": 5000}).light.max_kelvin == 5000
    assert resolve_profile(data, {"min_kelvin": 1800}).light.min_kelvin == 1800
    assert resolve_profile({"profile": "switch"}, {"min_kelvin": 1800}).light is None


# -- entities and options ---------------------------------------------------------------------------


@pytest.fixture
async def device():
    d = FakeDevice(KEY, "3.3", {"20": True, "22": 500, "23": 0})
    await d.start()
    yield d
    await d.stop()


async def add(hass, device, **extra):
    data = {"host": "127.0.0.1", "port": device.port, "device_id": "dev1", "local_key": KEY, "protocol_version": "3.3",
            "profile": "light_cct", "datapoints": {"power": "20", "brightness": "22", "color_temp": "23"}}
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id="dev1", title="Master", **extra)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_an_entry_saved_by_0_2_0_reaches_2000_k_without_being_re_added(hass, device):
    """No stored Kelvin range and no option: the new default applies as soon as the integration is updated."""
    await add(hass, device)
    s = hass.states.get("light.master")
    assert s.attributes["min_color_temp_kelvin"] == 2000 and s.attributes["max_color_temp_kelvin"] == 6500
    assert s.attributes["color_temp_kelvin"] == 2000  # raw 0
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.master", "color_temp_kelvin": 3059}, blocking=True)
    assert device.dps["23"] == 500


async def test_the_options_flow_changes_the_range_and_reloads_the_light(hass, device):
    entry = await add(hass, device)
    r = await hass.config_entries.options.async_init(entry.entry_id)
    assert r["type"] is FlowResultType.FORM
    defaults = {str(k): k.default() for k in r["data_schema"].schema}
    assert defaults == {
        "connection": "on_demand", "scan_interval": 30, "heartbeat_interval": 10, "log_traffic": False,
        "min_kelvin": 2000, "max_kelvin": 6500,
    }
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"min_kelvin": 1000, "max_kelvin": 5000})
    assert r["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    s = hass.states.get("light.master")
    assert s.attributes["min_color_temp_kelvin"] == 1000 and s.attributes["max_color_temp_kelvin"] == 5000
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.master", "color_temp_kelvin": 1000}, blocking=True)
    assert device.dps["23"] == 0


async def test_the_options_flow_refuses_a_backwards_range_and_keeps_the_form_open(hass, device):
    entry = await add(hass, device)
    r = await hass.config_entries.options.async_init(entry.entry_id)
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"min_kelvin": 5000, "max_kelvin": 3000})
    assert r["type"] is FlowResultType.FORM and r["errors"] == {"base": "kelvin_order"}
    assert entry.options == {}


async def test_devices_without_a_light_still_have_the_connection_options_but_no_kelvin(hass):
    plug = FakeDevice(KEY, "3.3", {"1": False})
    await plug.start()
    try:
        data = {"host": "127.0.0.1", "port": plug.port, "device_id": "p1", "local_key": KEY, "protocol_version": "3.3", "profile": "switch"}
        entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id="p1", title="Plug")
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        r = await hass.config_entries.options.async_init(entry.entry_id)
        assert r["type"] is FlowResultType.FORM
        assert {str(k) for k in r["data_schema"].schema} == {"connection", "scan_interval", "heartbeat_interval", "log_traffic"}
    finally:
        await plug.stop()


async def test_a_moved_device_does_not_trigger_an_extra_options_reload(hass, device):
    entry = await add(hass, device)
    before = hass.states.get("light.master").last_updated
    hass.config_entries.async_update_entry(entry, data={**entry.data, "host": "127.0.0.1"})
    await hass.async_block_till_done()
    assert hass.states.get("light.master").last_updated == before
