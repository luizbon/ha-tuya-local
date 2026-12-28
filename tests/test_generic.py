"""EV charger (generic datapoints from cloud metadata): detection from the owner's setup, and the entities."""

import json
from types import SimpleNamespace

import pytest
from homeassistant.const import STATE_UNKNOWN
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tuya_lan import cloud
from custom_components.tuya_lan.const import DOMAIN
from custom_components.tuya_lan.detect import Detection, PointInfo, Unsupported, classify
from custom_components.tuya_lan.profiles import resolve_profile

from .fake_device import FakeDevice

KEY = "0123456789abcdef"


def enum(*options):
    return json.dumps({"range": list(options)})


def integer(minimum, maximum, step=1, scale=0, unit=""):
    return json.dumps({"min": minimum, "max": maximum, "step": step, "scale": scale, "unit": unit})


# The owner's AC charging control box, as its cloud metadata describes it.
POINTS = {
    "switch": PointInfo("Boolean", "{}", True),  # dead
    "status": PointInfo("Enum", enum("charging", "idle"), False),  # dead
    "charging_operation": PointInfo("Enum", enum("OpenCharging", "CloseCharging"), True),
    "device_state": PointInfo("Enum", enum("free", "connected", "charging", "fault"), False),
    "device_consumption": PointInfo("Integer", integer(0, 9999999, 1, 2, "kWh"), False),
    "set10a": PointInfo("Integer", integer(6, 10, 1, 0, "A"), True),
    "temp_current": PointInfo("Integer", integer(-40, 120, 1, 1, "℃"), False),
}
STRATEGY = {
    dp: {"status_code": code, "config_item": {}}
    for dp, code in enumerate(["switch", "status", "charging_operation", "device_state", "device_consumption", "set10a", "temp_current"], 1)
}
DP = {item["status_code"]: str(dp) for dp, item in STRATEGY.items()}


def entities():
    result = classify("cdz", set(POINTS), STRATEGY, POINTS)
    assert isinstance(result, Detection) and result.profile == "generic"
    return {e["code"]: e for e in result.datapoints["entities"]}


def test_charger_entities_follow_the_cloud_datapoint_list():
    e = entities()
    assert e["charging_operation"] == {
        "platform": "select", "dp": DP["charging_operation"], "code": "charging_operation", "options": ["OpenCharging", "CloseCharging"],
    }
    assert e["device_state"]["platform"] == "sensor" and e["device_state"]["dp"] == DP["device_state"]
    assert (e["device_consumption"]["platform"], e["device_consumption"]["unit"], e["device_consumption"]["scale"]) == ("sensor", "kWh", 2)
    assert (e["set10a"]["platform"], e["set10a"]["min"], e["set10a"]["max"], e["set10a"]["unit"]) == ("number", 6, 10, "A")
    assert e["temp_current"]["scale"] == 1 and e["temp_current"]["min"] == -4.0


def test_the_dead_switch_and_status_points_are_not_offered():
    assert "switch" not in entities() and "status" not in entities()


def test_other_categories_keep_their_switch():
    plug = classify("cz", {"switch_1"}, {1: {"status_code": "switch_1", "config_item": {}}}, {"switch_1": PointInfo("Boolean", "{}", True)})
    assert plug == Detection("switch", {"switch": "1"})


def test_types_map_to_entities_and_unshowable_ones_are_skipped():
    points = {
        "relay": PointInfo("Boolean", "{}", True),
        "locked": PointInfo("Boolean", "{}", False),
        "fault": PointInfo("Bitfield", "{}", False),
        "blob": PointInfo("Raw", "{}", False),
        "label": PointInfo("String", "{}", False),
        "free_text": PointInfo("String", "{}", True),
        "mode": PointInfo("Enum", "not json", True),
        "volts": PointInfo("Integer", "not json", False),
    }
    strategy = {i: {"status_code": c, "config_item": {}} for i, c in enumerate(points, 1)}
    got = {e["code"]: e["platform"] for e in classify("cdz", set(points), strategy, points).datapoints["entities"]}
    assert got == {"relay": "switch", "locked": "binary_sensor", "label": "sensor", "mode": "sensor", "volts": "sensor"}


def test_a_charger_with_no_datapoint_numbers_or_nothing_showable_says_why():
    assert classify("cdz", set(POINTS), {}, POINTS) == Unsupported("no_charger_datapoints")
    assert classify("qccdz", {"switch"}, {1: {"status_code": "switch", "config_item": {}}}, {"switch": PointInfo("Boolean", "{}", True)}) == Unsupported("no_charger_datapoints")
    assert "datapoint" in Unsupported("no_charger_datapoints").text


def test_the_cloud_sdk_description_is_turned_into_point_info():
    sdk = SimpleNamespace(
        id="ev1", name="Charger", local_key=KEY, category="cdz", product_name="AC charging control box", sub=False,
        status={"device_state": "free"},
        status_range={"device_state": SimpleNamespace(type="Enum", values=enum("free", "charging"))},
        function={"charging_operation": SimpleNamespace(type="Enum", values=enum("OpenCharging", "CloseCharging"))},
        local_strategy={3: {"status_code": "charging_operation", "config_item": {}}, 4: {"status_code": "device_state", "config_item": {}}},
    )
    result = cloud._describe(sdk).result
    got = {e["code"]: e["platform"] for e in result.datapoints["entities"]}
    assert got == {"charging_operation": "select", "device_state": "sensor"}
    assert "nothing is switched automatically" in result.note


def test_the_lock_reason_explains_why_it_is_not_possible_locally():
    text = classify("ms", {"lock_motor_state"}, {}).text
    assert "sleep" in text and "LAN" in text


# -- the entities ----------------------------------------------------------------------------------


@pytest.fixture(params=["3.3", "3.5"])
async def charger(request):
    d = FakeDevice(KEY, request.param, {DP["device_state"]: "free", DP["device_consumption"]: 1234, DP["set10a"]: 8, DP["temp_current"]: 253})
    await d.start()
    yield d
    await d.stop()


async def setup(hass, device, options=None):
    data = {"host": "127.0.0.1", "port": device.port, "device_id": "ev1", "local_key": KEY, "protocol_version": device.version,
            "profile": "generic", "datapoints": {"entities": list(entities().values())}}
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id="ev1", title="Charger", options=options or {})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def test_profile_lists_one_platform_per_entity_kind():
    profile = resolve_profile({"profile": "generic", "datapoints": {"entities": list(entities().values())}})
    assert {str(p) for p in profile.platforms} == {"select", "sensor", "number"}
    assert resolve_profile({"profile": "generic"}).platforms == []


async def test_sensors_show_scaled_values_with_units_and_classes(hass, charger):
    await setup(hass, charger)
    energy = hass.states.get("sensor.charger_device_consumption")
    assert energy.state == "12.34" and energy.attributes["unit_of_measurement"] == "kWh"
    assert energy.attributes["device_class"] == "energy" and energy.attributes["state_class"] == "total_increasing"
    assert hass.states.get("sensor.charger_device_state").state == "free"
    assert hass.states.get("sensor.charger_temp_current").state == "25.3"


async def test_current_limit_is_a_number_within_the_cloud_range_and_written_unscaled(hass, charger):
    await setup(hass, charger)
    assert hass.states.get("number.charger_set10a").state == "8"
    await hass.services.async_call("number", "set_value", {"entity_id": "number.charger_set10a", "value": 10}, blocking=True)
    assert charger.dps[DP["set10a"]] == 10
    with pytest.raises(Exception, match="range|between|6|10"):
        await hass.services.async_call("number", "set_value", {"entity_id": "number.charger_set10a", "value": 16}, blocking=True)
    assert charger.dps[DP["set10a"]] == 10  # nothing was sent


async def test_start_and_stop_is_a_select_that_writes_only_when_chosen(hass, charger):
    await setup(hass, charger)
    state = hass.states.get("select.charger_charging_operation")
    assert state.state == STATE_UNKNOWN and state.attributes["options"] == ["OpenCharging", "CloseCharging"]
    assert DP["charging_operation"] not in charger.dps  # setting the integration up sent no command
    sent = [d for c, d in charger.received if c in (0x07, 0x0D)]
    assert sent == []
    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.charger_charging_operation", "option": "OpenCharging"}, blocking=True
    )
    assert charger.dps[DP["charging_operation"]] == "OpenCharging"
    assert hass.states.get("select.charger_charging_operation").state == "OpenCharging"


async def test_state_pushed_by_the_device_updates_the_sensors(hass, charger):
    await setup(hass, charger, {"connection": "persistent"})  # pushes need a held connection
    charger.push({DP["device_state"]: "charging", DP["device_consumption"]: 2000})
    for _ in range(50):
        await hass.async_block_till_done()
        if hass.states.get("sensor.charger_device_state").state == "charging":
            break
        import asyncio
        await asyncio.sleep(0.02)
    assert hass.states.get("sensor.charger_device_state").state == "charging"
    assert hass.states.get("sensor.charger_device_consumption").state == "20.0"


async def test_unloading_an_entry_with_several_platforms_works(hass, charger):
    entry = await setup(hass, charger)
    assert await hass.config_entries.async_unload(entry.entry_id)
