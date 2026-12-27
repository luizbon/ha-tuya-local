import json

import pytest

from custom_components.tuya_lan.detect import Detection, Unsupported, classify
from custom_components.tuya_lan.profiles import resolve_profile


def strat(**codes):
    """code -> (dp id, (min, max) or None)"""
    out = {}
    for code, (dp, rng) in codes.items():
        item = {"status_code": code, "config_item": {}}
        if rng:
            item["config_item"]["valueDesc"] = json.dumps({"min": rng[0], "max": rng[1]})
        out[int(dp)] = item
    return out


def test_plug_uses_the_switch_datapoint_from_the_cloud():
    r = classify("cz", {"switch_1", "cur_power"}, strat(switch_1=("2", None)))
    assert r == Detection("switch", {"switch": "2"})


def test_tunable_light_gets_ids_and_ranges_from_the_cloud():
    s = strat(switch_led=("20", None), bright_value_v2=("22", (10, 1000)), temp_value_v2=("23", (0, 500)))
    r = classify("dj", {"switch_led", "bright_value_v2", "temp_value_v2"}, s)
    assert r == Detection(
        "light_cct",
        {"power": "20", "brightness": "22", "brightness_range": [10, 1000], "color_temp": "23", "color_temp_range": [0, 500]},
    )


def test_dimmer_and_on_off_light():
    s = strat(switch_led=("1", None), bright_value=("3", (1, 255)))
    assert classify("dj", {"switch_led", "bright_value"}, s) == Detection(
        "light_dimmer", {"power": "1", "brightness": "3", "brightness_range": [1, 255]}
    )
    assert classify("dj", {"switch_led"}, strat(switch_led=("1", None))) == Detection("light_dimmer", {"power": "1"})


def test_bad_value_desc_leaves_the_range_to_the_default():
    s = {20: {"status_code": "switch_led", "config_item": {"valueDesc": "not json"}},
         22: {"status_code": "bright_value_v2", "config_item": {"valueDesc": '{"x": 1}'}}}
    assert classify("dj", {"switch_led", "bright_value_v2"}, s).datapoints == {"power": "20", "brightness": "22"}


def test_no_cloud_datapoints_falls_back_to_profile_defaults_and_says_so():
    r = classify("dj", {"switch_led", "temp_value_v2"}, {})
    assert r == Detection("light_cct", {}, guessed=True)


def test_multi_gang_switch_is_flagged():
    r = classify("kg", {"switch_1", "switch_2"}, strat(switch_1=("1", None), switch_2=("2", None)))
    assert r.datapoints == {"switch": "1"} and "first switch" in r.note


@pytest.mark.parametrize(
    ("category", "codes", "reason"),
    [
        ("ms", {"switch_1"}, "lock"),
        ("cdz", {"switch"}, "no_charger_datapoints"),
        ("cz", {"switch_1", "battery_percentage"}, "battery"),
        ("pir", {"pir"}, "sensor"),
        ("wsdcg", {"va_temperature"}, "sensor"),
        ("fs", {"fan_speed"}, "no_datapoints"),
    ],
)
def test_unsupported_reasons(category, codes, reason):
    r = classify(category, codes, {})
    assert r == Unsupported(reason) and r.text


def test_cloud_metadata_without_the_power_datapoint_is_unsupported():
    assert classify("cz", {"switch_1"}, strat(countdown_1=("9", None))) == Unsupported("no_datapoints")


def test_resolve_profile_uses_detected_datapoints_else_defaults():
    base = resolve_profile({"profile": "light_cct"})
    assert base.light.power_dp == "20"
    d = resolve_profile({"profile": "light_cct", "datapoints": {"power": "5", "brightness": "6", "brightness_range": [1, 100]}})
    assert (d.light.power_dp, d.light.brightness_dp, d.light.color_temp_dp, d.light.brightness_range) == ("5", "6", None, (1, 100))
    assert resolve_profile({"profile": "switch", "datapoints": {"switch": "7"}}).switch_dp == "7"
    assert resolve_profile({}).switch_dp == "1"


# -- colour -----------------------------------------------------------------------------------------


def test_new_format_colour_light_gets_colour_and_mode_datapoints():
    codes = {"switch_led", "work_mode", "bright_value_v2", "temp_value_v2", "colour_data_v2"}
    s = strat(switch_led=("20", None), work_mode=("21", None), bright_value_v2=("22", (10, 1000)), temp_value_v2=("23", (0, 1000)), colour_data_v2=("24", None))
    r = classify("dj", codes, s)
    assert r.profile == "light_rgb"
    assert r.datapoints == {
        "power": "20", "brightness": "22", "brightness_range": [10, 1000], "color_temp": "23", "color_temp_range": [0, 1000],
        "colour": "24", "colour_format": "hsv16", "mode": "21",
    }


def test_old_format_colour_light_is_detected_with_its_own_datapoint_numbers():
    codes = {"switch_led", "work_mode", "bright_value", "temp_value", "colour_data"}
    s = strat(switch_led=("1", None), work_mode=("2", None), bright_value=("3", (25, 255)), temp_value=("4", (0, 255)), colour_data=("5", None))
    r = classify("dj", codes, s)
    assert r.profile == "light_rgb"
    assert (r.datapoints["colour"], r.datapoints["mode"], r.datapoints["colour_format"]) == ("5", "2", "rgb8")
    assert r.datapoints["brightness_range"] == [25, 255]


def test_colour_without_a_white_channel_is_still_a_colour_light():
    r = classify("dj", {"switch_led", "colour_data_v2"}, strat(switch_led=("20", None), colour_data_v2=("24", None)))
    assert r.profile == "light_rgb" and "color_temp" not in r.datapoints and "mode" not in r.datapoints


def test_colour_light_without_cloud_datapoints_is_a_guess_with_the_colour_profile():
    r = classify("dj", {"switch_led", "colour_data_v2", "temp_value_v2"}, {})
    assert r == Detection("light_rgb", {}, guessed=True)
    assert resolve_profile({"profile": "light_rgb"}).light.colour_dp == "24"


def test_white_lights_are_not_given_a_colour_profile():
    r = classify("dj", {"switch_led", "temp_value_v2", "work_mode"}, strat(switch_led=("20", None), temp_value_v2=("23", None), work_mode=("21", None)))
    assert r.profile == "light_cct" and "colour" not in r.datapoints


def test_resolve_profile_carries_colour_datapoints_and_old_entries_have_none():
    d = resolve_profile({"profile": "light_rgb", "datapoints": {"power": "1", "colour": "5", "mode": "2", "colour_format": "rgb8"}})
    assert (d.light.colour_dp, d.light.mode_dp, d.light.colour_format) == ("5", "2", "rgb8")
    old = resolve_profile({"profile": "light_cct", "datapoints": {"power": "20", "brightness": "22"}})
    assert old.light.colour_dp is None
