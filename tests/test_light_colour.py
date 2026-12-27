"""RGB colour on lights: new and old Tuya layouts, entries imported before colour existed, protocol 3.5."""

import pytest
from homeassistant.components.light import ColorMode
from homeassistant.const import STATE_ON
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tuya_lan.const import DOMAIN

from .fake_device import FakeDevice

KEY = "0123456789abcdef"
NEW = {"20": True, "21": "white", "22": 500, "23": 500, "24": "00f003e803e8"}
OLD = {"1": True, "2": "white", "3": 128, "4": 100, "5": "ff00000000ffff"}


@pytest.fixture(params=["3.3", "3.5"])
async def device(request):
    d = FakeDevice(KEY, request.param, dict(NEW))
    await d.start()
    yield d
    await d.stop()


async def setup(hass, device, profile, datapoints=None):
    data = {"host": "127.0.0.1", "port": device.port, "device_id": "dev1", "local_key": KEY,
            "protocol_version": device.version, "profile": profile}
    if datapoints:
        data["datapoints"] = datapoints
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id="dev1", title="Lamp")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def call(hass, **data):
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.lamp", **data}, blocking=True)


async def test_colour_light_new_format_reports_and_sets_colour(hass, device):
    await setup(hass, device, "light_rgb")
    s = hass.states.get("light.lamp")
    assert set(s.attributes["supported_color_modes"]) == {"hs", "color_temp"}
    assert s.attributes["color_mode"] == "color_temp"  # work_mode is "white"
    await call(hass, hs_color=[120, 100], brightness=255)
    assert device.dps["21"] == "colour" and device.dps["24"] == "007803e803e8"
    s = hass.states.get("light.lamp")
    assert s.attributes["color_mode"] == "hs" and s.attributes["hs_color"] == (120.0, 100.0) and s.attributes["brightness"] == 255


async def test_brightness_in_colour_mode_changes_the_colour_value_not_the_white_one(hass, device):
    device.dps.update({"21": "colour", "24": "00f003e803e8"})
    await setup(hass, device, "light_rgb")
    await call(hass, brightness=128)
    assert device.dps["22"] == 500  # white brightness untouched
    assert device.dps["24"][:8] == "00f003e8" and 0x1F0 <= int(device.dps["24"][8:], 16) <= 0x1F8
    assert hass.states.get("light.lamp").attributes["brightness"] == 128


async def test_colour_temperature_switches_back_to_white_mode(hass, device):
    device.dps.update({"21": "colour"})
    await setup(hass, device, "light_rgb")
    await call(hass, color_temp_kelvin=6500, brightness=255)
    assert device.dps["21"] == "white" and device.dps["23"] == 1000 and device.dps["22"] == 1000
    assert hass.states.get("light.lamp").attributes["color_mode"] == "color_temp"


async def test_existing_white_only_entries_gain_colour_without_being_re_added(hass, device):
    """An entry saved before colour support: stored datapoints have no colour. The device's own values reveal it."""
    stored = {"power": "20", "brightness": "22", "color_temp": "23"}
    await setup(hass, device, "light_cct", stored)
    s = hass.states.get("light.lamp")
    assert set(s.attributes["supported_color_modes"]) == {"hs", "color_temp"}
    await call(hass, hs_color=[0, 100])
    assert device.dps["21"] == "colour" and device.dps["24"].startswith("0000" "03e8")


async def test_old_format_light_uses_rgb8_and_the_old_datapoints(hass, device):
    device.dps.clear()
    device.dps.update(OLD)
    stored = {"power": "1", "brightness": "3", "color_temp": "4"}
    await setup(hass, device, "light_cct", stored)
    s = hass.states.get("light.lamp")
    assert set(s.attributes["supported_color_modes"]) == {"hs", "color_temp"}
    await call(hass, hs_color=[0, 100], brightness=255)
    value = device.dps["5"]
    assert len(value) == 14 and value[:6] == "ff0000" and value.endswith("ffff") and device.dps["2"] == "colour"
    await call(hass, color_temp_kelvin=2000)
    assert device.dps["2"] == "white" and device.dps["4"] == 0  # old layout: 0..255, warmest is 0


async def test_cloud_detected_colour_datapoints_are_used(hass, device):
    device.dps.clear()
    device.dps.update({"7": True, "8": "white", "9": 300, "10": "0000" "0000" "03e8"})
    stored = {"power": "7", "mode": "8", "brightness": "9", "colour": "10", "colour_format": "hsv16"}
    await setup(hass, device, "light_rgb", stored)
    s = hass.states.get("light.lamp")
    assert s.attributes["supported_color_modes"] == ["hs"]  # colour but no white temperature
    assert s.state == STATE_ON and s.attributes["color_mode"] == ColorMode.HS
    await call(hass, hs_color=[240, 50], brightness=255)
    assert device.dps["10"] == "00f0" "01f4" "03e8" and device.dps["8"] == "colour"


async def test_light_without_colour_is_unchanged(hass, device):
    device.dps.clear()
    device.dps.update({"20": True, "22": 10, "23": 0})
    await setup(hass, device, "light_cct")
    assert hass.states.get("light.lamp").attributes["supported_color_modes"] == ["color_temp"]
