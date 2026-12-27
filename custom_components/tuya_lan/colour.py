"""Tuya's two hex encodings of a light's colour. Pure functions, no Home Assistant imports.

``hsv16`` (newer firmware, codes ``colour_data_v2``)  ``hhhhssssvvvv``: hue 0-360, saturation and value 0-1000.
``rgb8`` (older firmware, code ``colour_data``)       ``rrggbbhhhhssvv``: red, green, blue 0-255, then hue 0-360,
saturation and value 0-255. Some devices send just ``rrggbb``.

Hue is in degrees, saturation and value are fractions 0..1 on this module's API.
"""

from __future__ import annotations

import colorsys
import string

HSV16 = "hsv16"
RGB8 = "rgb8"
FORMATS = (HSV16, RGB8)

_HEX = set(string.hexdigits)
_LENGTHS = {12: HSV16, 14: RGB8, 6: RGB8}


def detect_format(value: object) -> str | None:
    """The encoding of a live colour value, from its length; None when it is not a colour string."""
    if not isinstance(value, str) or not set(value) <= _HEX:
        return None
    return _LENGTHS.get(len(value))


def decode(value: str, fmt: str) -> tuple[float, float, float] | None:
    """(hue 0-360, saturation 0-1, value 0-1), or None when ``value`` does not fit ``fmt``."""
    if detect_format(value) is None:
        return None
    if fmt == HSV16 and len(value) == 12:
        return min(int(value[0:4], 16), 360), min(int(value[4:8], 16) / 1000, 1.0), min(int(value[8:12], 16) / 1000, 1.0)
    if fmt == RGB8 and len(value) == 14:
        return min(int(value[6:10], 16), 360), int(value[10:12], 16) / 255, int(value[12:14], 16) / 255
    if fmt == RGB8 and len(value) == 6:
        r, g, b = (int(value[i : i + 2], 16) / 255 for i in (0, 2, 4))
        h, s, v = colorsys.rgb_to_hsv(r, g, b)
        return h * 360, s, v
    return None


def encode(hue: float, saturation: float, value: float, fmt: str) -> str:
    """The hex string for a colour. Out of range inputs are clamped."""
    h = min(max(hue, 0.0), 360.0)
    s = min(max(saturation, 0.0), 1.0)
    v = min(max(value, 0.0), 1.0)
    if fmt == HSV16:
        return "%04x%04x%04x" % (round(h), round(s * 1000), round(v * 1000))
    r, g, b = (round(c * 255) for c in colorsys.hsv_to_rgb(h / 360, s, v))
    return "%02x%02x%02x%04x%02x%02x" % (r, g, b, round(h), round(s * 255), round(v * 255))
