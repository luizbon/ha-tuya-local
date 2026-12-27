"""Device profiles: how a device's DPS map onto Home Assistant features."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from homeassistant.const import Platform

from . import colour
from .const import (
    CONF_DATAPOINTS,
    CONF_MAX_KELVIN,
    CONF_MIN_KELVIN,
    CONF_PROFILE,
    DEFAULT_MAX_KELVIN,
    DEFAULT_MIN_KELVIN,
)


@dataclass(frozen=True)
class LightMapping:
    power_dp: str
    brightness_dp: str | None = None
    brightness_range: tuple[int, int] = (10, 1000)  # device values for min..max
    color_temp_dp: str | None = None
    color_temp_range: tuple[int, int] = (0, 1000)  # device values, 0 is warmest
    min_kelvin: int = DEFAULT_MIN_KELVIN  # warmest
    max_kelvin: int = DEFAULT_MAX_KELVIN  # coolest
    mode_dp: str | None = None  # "white" / "colour" / "scene" / "music"
    colour_dp: str | None = None  # hex string, see colour.py
    colour_format: str | None = None  # hint from the cloud; the live value wins


# The two layouts Tuya lights use (TinyTuya calls them type A and type B).
OLD_LAYOUT = {"power": "1", "mode": "2", "brightness": "3", "color_temp": "4", "colour": "5"}
NEW_LAYOUT = {"power": "20", "mode": "21", "brightness": "22", "color_temp": "23", "colour": "24"}
OLD_RANGES = {"brightness_range": (25, 255), "color_temp_range": (0, 255)}
MODES = frozenset({"white", "colour", "scene", "music"})


@dataclass(frozen=True)
class Point:
    """One generic entity: a single datapoint the cloud describes, shown as a switch, sensor, number or select."""

    platform: Platform
    dp: str
    code: str
    options: tuple[str, ...] = ()  # select
    minimum: float = 0
    maximum: float = 100
    step: float = 1
    scale: int = 0  # the device value is the shown value times 10**scale
    unit: str | None = None

    @property
    def name(self) -> str:
        return self.code.replace("_", " ").capitalize()

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Point:
        return cls(
            Platform(raw["platform"]),
            str(raw["dp"]),
            str(raw["code"]),
            tuple(raw.get("options", ())),
            raw.get("min", 0),
            raw.get("max", 100),
            raw.get("step", 1),
            int(raw.get("scale", 0)),
            raw.get("unit"),
        )


@dataclass(frozen=True)
class DeviceProfile:
    key: str
    name: str
    platform: Platform | None
    switch_dp: str | None = None
    light: LightMapping | None = None
    points: tuple[Point, ...] = ()

    @property
    def platforms(self) -> list[Platform]:
        if self.platform is not None:
            return [self.platform]
        return sorted({pt.platform for pt in self.points}, key=str)


PROFILES: dict[str, DeviceProfile] = {
    p.key: p
    for p in (
        DeviceProfile("switch", "Switch / plug (DP 1)", Platform.SWITCH, switch_dp="1"),
        DeviceProfile(
            "light_dimmer",
            "Dimmable light (DP 1 power, DP 2 brightness)",
            Platform.LIGHT,
            light=LightMapping(power_dp="1", brightness_dp="2"),
        ),
        DeviceProfile(
            "light_cct",
            "Tunable white light (DP 20 power, 22 brightness, 23 color temp)",
            Platform.LIGHT,
            light=LightMapping(power_dp="20", brightness_dp="22", color_temp_dp="23"),
        ),
        DeviceProfile(
            "light_rgb",
            "Colour light (DP 20 power, 21 mode, 22 brightness, 23 color temp, 24 colour)",
            Platform.LIGHT,
            light=LightMapping(
                power_dp="20", brightness_dp="22", color_temp_dp="23", mode_dp="21", colour_dp="24", colour_format="hsv16"
            ),
        ),
        DeviceProfile("generic", "Generic (entities from the cloud's datapoint list)", None),
    )
}
DEFAULT_PROFILE = "switch"
# What a person can pick by hand; "generic" only makes sense with datapoints read from the cloud.
MANUAL_PROFILES = {k: v for k, v in PROFILES.items() if k != "generic"}


def resolve_profile(data: Mapping[str, Any], options: Mapping[str, Any] | None = None) -> DeviceProfile:
    """The entry's profile, with its datapoints overridden by those detected from the cloud (if any).

    ``options`` (the entry's options) set the light's Kelvin range: they win over stored datapoints, which win
    over the defaults. Entries that stored nothing therefore follow the defaults, with no re-import.
    """
    profile = _resolve_datapoints(data)
    if profile.light is None or not options:
        return profile
    light = replace(
        profile.light,
        min_kelvin=int(options.get(CONF_MIN_KELVIN, profile.light.min_kelvin)),
        max_kelvin=int(options.get(CONF_MAX_KELVIN, profile.light.max_kelvin)),
    )
    return replace(profile, light=light)


def _resolve_datapoints(data: Mapping[str, Any]) -> DeviceProfile:
    base = PROFILES[data.get(CONF_PROFILE, DEFAULT_PROFILE)]
    dps = data.get(CONF_DATAPOINTS)
    if not dps:
        return base
    if base.key == "generic":
        return replace(base, points=tuple(Point.from_dict(raw) for raw in dps.get("entities", ())))
    if base.light is None:
        return replace(base, switch_dp=str(dps["switch"]))
    m = base.light
    light = replace(
        m,
        power_dp=str(dps["power"]),
        brightness_dp=dps.get("brightness"),
        brightness_range=tuple(dps.get("brightness_range", m.brightness_range)),
        color_temp_dp=dps.get("color_temp"),
        color_temp_range=tuple(dps.get("color_temp_range", m.color_temp_range)),
        min_kelvin=int(dps.get("min_kelvin", m.min_kelvin)),
        max_kelvin=int(dps.get("max_kelvin", m.max_kelvin)),
        mode_dp=dps.get("mode"),
        colour_dp=dps.get("colour"),
        colour_format=dps.get("colour_format"),
    )
    return replace(base, light=light)


def _live_layout(m: LightMapping, live: Mapping[str, Any]) -> tuple[str, str] | None:
    """(colour dp, mode dp) of the layout this light's power datapoint belongs to, if the device reports colour on it."""
    for layout in (NEW_LAYOUT, OLD_LAYOUT):
        has_colour = colour.detect_format(live.get(layout["colour"])) is not None
        if m.power_dp == layout["power"] and has_colour and live.get(layout["mode"]) in MODES:
            return layout["colour"], layout["mode"]
    return None


def with_live_colour(m: LightMapping, live: Mapping[str, Any]) -> LightMapping:
    """Turn colour on for a light whose entry predates colour support, by looking at what the device reports.

    Entries imported before colour support store no colour datapoint. Tuya lights use one of two fixed
    layouts, so if the DPs that layout puts colour and mode on hold a colour string and a mode name, the
    light has colour: no re-import needed. The live value also settles the encoding (12 hex digits: hsv16;
    14 or 6: rgb8), which a cloud code name cannot always tell.
    """
    found = (m.colour_dp, m.mode_dp) if m.colour_dp is not None else _live_layout(m, live)
    if found is None:
        return m
    colour_dp, mode_dp = found
    live_format = colour.detect_format(live.get(colour_dp))
    fmt = live_format or m.colour_format or colour.HSV16
    changes: dict[str, Any] = {"colour_dp": colour_dp, "mode_dp": mode_dp, "colour_format": fmt}
    untouched = LightMapping(power_dp="")  # ranges still at their defaults: nothing was detected from the cloud
    if fmt == colour.RGB8 and (m.brightness_range, m.color_temp_range) == (untouched.brightness_range, untouched.color_temp_range):
        changes.update(OLD_RANGES)  # so use the old layout's value ranges
    return replace(m, **changes)


def scale(value: float, src: tuple[int, int], dst: tuple[int, int]) -> int:
    """Linearly map ``value`` from range ``src`` to ``dst``, clamped, rounded."""
    s0, s1 = src
    d0, d1 = dst
    ratio = (min(max(value, min(s0, s1)), max(s0, s1)) - s0) / (s1 - s0)
    return round(d0 + ratio * (d1 - d0))


# -- colour temperature: raw datapoint <-> Kelvin ----------------------------------------------------
# Tuya lights are linear in mireds (1e6 / kelvin), not in Kelvin, and the raw minimum is the warmest end.
# This is the conversion Home Assistant's Tuya integration uses, so both integrations give the same light.


def raw_to_kelvin(m: LightMapping, raw: float) -> int:
    lo, hi = m.color_temp_range
    warm, cool = 1_000_000 / m.min_kelvin, 1_000_000 / m.max_kelvin
    fraction = (min(max(raw, min(lo, hi)), max(lo, hi)) - lo) / (hi - lo)
    return round(1_000_000 / (warm + fraction * (cool - warm)))


def kelvin_to_raw(m: LightMapping, kelvin: float) -> int:
    lo, hi = m.color_temp_range
    warm, cool = 1_000_000 / m.min_kelvin, 1_000_000 / m.max_kelvin
    mired = min(max(1_000_000 / kelvin, min(warm, cool)), max(warm, cool))
    return round(lo + (mired - warm) / (cool - warm) * (hi - lo))
