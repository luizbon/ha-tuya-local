"""Colour encodings, checked against TinyTuya's BulbDevice helpers."""

import pytest
from tinytuya import BulbDevice

from custom_components.tuya_lan import colour
from custom_components.tuya_lan.profiles import LightMapping, resolve_profile, with_live_colour

CASES = [(0, 1, 1), (120, 1, 1), (240, 0.5, 0.8), (359, 0.25, 0.1), (200, 0, 1), (60, 1, 0.05)]


def fields(hexvalue, widths):
    out, at = [], 0
    for w in widths:
        out.append(int(hexvalue[at : at + w], 16))
        at += w
    return out


@pytest.mark.parametrize(("h", "s", "v"), CASES)
def test_hsv16_encoding_is_within_a_digit_of_tinytuyas(h, s, v):
    ours = fields(colour.encode(h, s, v, colour.HSV16), (4, 4, 4))
    theirs = fields(BulbDevice.hsv_to_hexvalue(h / 360, s, v, "hsv16"), (4, 4, 4))
    assert all(abs(a - b) <= 1 for a, b in zip(ours, theirs, strict=True))


@pytest.mark.parametrize(("h", "s", "v"), CASES)
def test_rgb8_encoding_is_within_a_digit_of_tinytuyas(h, s, v):
    ours = fields(colour.encode(h, s, v, colour.RGB8), (2, 2, 2, 4, 2, 2))
    theirs = fields(BulbDevice.hsv_to_hexvalue(h / 360, s, v, "rgb8"), (2, 2, 2, 4, 2, 2))
    if s == 0:  # white has no hue: TinyTuya re-derives 0, we keep what was asked
        ours[3] = theirs[3] = 0
    assert all(abs(a - b) <= 1 for a, b in zip(ours, theirs, strict=True))


@pytest.mark.parametrize("value", ["00f003e803e8", "0078 03e8 0190".replace(" ", ""), "03e803e803e8"])
def test_hsv16_decoding_equals_tinytuyas(value):
    h, s, v = colour.decode(value, colour.HSV16)
    th, ts, tv = BulbDevice.hexvalue_to_hsv(value, "hsv16")
    assert (h, round(s, 3), round(v, 3)) == pytest.approx((min(th * 360, 360), ts, tv), abs=1e-6)


@pytest.mark.parametrize("value", ["ff0000" + "0000" + "ff" + "ff", "00ff00" + "0078" + "ff" + "80", "8040c0"])
def test_rgb8_decoding_equals_tinytuyas(value):
    h, s, v = colour.decode(value, colour.RGB8)
    th, ts, tv = BulbDevice.hexvalue_to_hsv(value, "rgb8")
    assert (h / 360, s, v) == pytest.approx((th, ts, tv), abs=1e-6)


def test_roundtrip_is_stable_in_both_formats():
    for fmt in colour.FORMATS:
        for h, s, v in CASES:
            h2, s2, v2 = colour.decode(colour.encode(h, s, v, fmt), fmt)
            assert (h2, s2, v2) == pytest.approx((h, s, v), abs=0.01 if fmt == colour.HSV16 else 0.01 + 1 / 255, rel=0.01)


def test_format_is_detected_from_the_length_and_garbage_is_refused():
    assert colour.detect_format("00f003e803e8") == colour.HSV16
    assert colour.detect_format("ff00000000ffff") == colour.RGB8
    assert colour.detect_format("ff0000") == colour.RGB8
    for bad in ("", "xyz", "00f003e803e", 12, None, "white"):
        assert colour.detect_format(bad) is None
    assert colour.decode("00f003e803e8", colour.RGB8) is None  # wrong format for the length


def test_out_of_range_input_is_clamped_not_garbled():
    assert colour.encode(500, 2, -1, colour.HSV16) == "0168" "03e8" "0000"


# -- turning colour on for lights that predate it ---------------------------------------------------

NEW = {"20": True, "21": "colour", "22": 500, "23": 100, "24": "00f003e803e8"}
OLD = {"1": True, "2": "white", "3": 120, "4": 50, "5": "ff00000000ffff"}


def test_a_new_layout_light_gets_colour_from_what_it_reports():
    m = with_live_colour(resolve_profile({"profile": "light_cct"}).light, NEW)
    assert (m.colour_dp, m.mode_dp, m.colour_format) == ("24", "21", colour.HSV16)
    assert m.brightness_range == (10, 1000)


def test_an_old_layout_light_gets_colour_and_the_old_value_ranges():
    stored = {"profile": "light_cct", "datapoints": {"power": "1", "brightness": "3", "color_temp": "4"}}
    m = with_live_colour(resolve_profile(stored).light, OLD)
    assert (m.colour_dp, m.mode_dp, m.colour_format) == ("5", "2", colour.RGB8)
    assert (m.brightness_range, m.color_temp_range) == ((25, 255), (0, 255))


def test_detected_ranges_are_never_overridden_by_the_old_layout_defaults():
    stored = {"profile": "light_cct", "datapoints": {"power": "1", "brightness": "3", "brightness_range": [1, 255], "color_temp": "4"}}
    assert with_live_colour(resolve_profile(stored).light, OLD).brightness_range == (1, 255)


def test_the_live_value_beats_the_cloud_code_name_for_the_encoding():
    stored = {"profile": "light_rgb", "datapoints": {"power": "20", "colour": "24", "mode": "21", "colour_format": "rgb8"}}
    assert with_live_colour(resolve_profile(stored).light, NEW).colour_format == colour.HSV16


def test_lights_without_a_colour_string_stay_white_only():
    plain = {"20": True, "22": 5, "23": 7}
    m = resolve_profile({"profile": "light_cct"}).light
    assert with_live_colour(m, plain) == m
    assert with_live_colour(m, {**plain, "24": "not-a-colour", "21": "white"}) == m
    assert with_live_colour(m, {**plain, "24": "00f003e803e8", "21": "bogus"}) == m  # mode DP must look like a mode
    assert with_live_colour(LightMapping(power_dp="9"), NEW) == LightMapping(power_dp="9")
