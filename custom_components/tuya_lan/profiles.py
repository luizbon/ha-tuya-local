"""Device profiles: how a device's DPS map onto Home Assistant features."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from homeassistant.const import Platform

from .const import CONF_DATAPOINTS, CONF_PROFILE


@dataclass(frozen=True)
class LightMapping:
    power_dp: str
    brightness_dp: str | None = None
    brightness_range: tuple[int, int] = (10, 1000)  # device values for min..max
    color_temp_dp: str | None = None
    color_temp_range: tuple[int, int] = (0, 1000)  # device values, 0 is warmest
    min_kelvin: int = 2700
    max_kelvin: int = 6500


@dataclass(frozen=True)
class DeviceProfile:
    key: str
    name: str
    platform: Platform
    switch_dp: str | None = None
    light: LightMapping | None = None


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
    )
}
DEFAULT_PROFILE = "switch"


def resolve_profile(data: Mapping[str, Any]) -> DeviceProfile:
    """The entry's profile, with its datapoints overridden by those detected from the cloud (if any)."""
    base = PROFILES[data.get(CONF_PROFILE, DEFAULT_PROFILE)]
    dps = data.get(CONF_DATAPOINTS)
    if not dps:
        return base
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
    )
    return replace(base, light=light)


def scale(value: float, src: tuple[int, int], dst: tuple[int, int]) -> int:
    """Linearly map ``value`` from range ``src`` to ``dst``, clamped, rounded."""
    s0, s1 = src
    d0, d1 = dst
    ratio = (min(max(value, min(s0, s1)), max(s0, s1)) - s0) / (s1 - s0)
    return round(d0 + ratio * (d1 - d0))
