"""Decide, from Tuya cloud metadata, whether a device is supported and which datapoints to use.

Pure functions: no I/O, nothing secret. ``local_strategy`` is the SDK's map of datapoint id to
``{"status_code": ..., "config_item": {"valueDesc": "<json>", ...}}`` (empty when the cloud
says the device cannot be controlled locally).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

LIGHT_CATEGORIES = frozenset({"dj", "dd", "xdd", "fwd", "dc", "tgq", "tyndj"})
LOCK_CATEGORIES = frozenset({"ms", "jtmsbh", "jtmspro", "bxx"})
CHARGER_CATEGORIES = frozenset({"cdz", "qccdz"})
SENSOR_CATEGORIES = frozenset(
    {"pir", "mcs", "wsdcg", "ywbj", "rqbj", "jwbj", "sj", "hjjcy", "cobj", "co2bj", "pm25", "ldcg", "mc", "sgbj"}
)
BATTERY_CODES = frozenset({"battery_percentage", "battery_state", "va_battery", "battery"})
SWITCH_CODES = ("switch_1", "switch")
LIGHT_POWER_CODES = ("switch_led",)
BRIGHTNESS_CODES = ("bright_value_v2", "bright_value")
COLOR_TEMP_CODES = ("temp_value_v2", "temp_value")
COLOUR_CODES = ("colour_data_v2", "colour_data")
MODE_CODES = ("work_mode",)
# Datapoints the owner's EV charger lists in the cloud but never uses. Dropped for chargers only.
DEAD_CHARGER_CODES = frozenset({"switch", "status"})

REASONS = {
    "lock": "Wi-Fi/battery door locks sleep and do not keep a LAN connection open, so there is nothing to control locally",
    "battery": "battery-powered devices sleep and cannot be controlled over the LAN",
    "sensor": "sensors are not supported",
    "sub": "sub-device (Zigbee/Bluetooth) with no LAN address of its own",
    "no_key": "the cloud returned no local key",
    "no_datapoints": "no switch or light datapoints found",
    "no_charger_datapoints": "the cloud lists no datapoint of this charger that can be shown (or gave no datapoint numbers)",
}


@dataclass(frozen=True)
class PointInfo:
    """What the cloud says about one datapoint code: its type, its JSON range, and whether it can be written."""

    type: str  # Boolean, Enum, Integer, String, Json, Raw, Bitfield
    values: str = ""
    writable: bool = False


@dataclass(frozen=True)
class Detection:
    """A supported device. ``datapoints`` is stored in the config entry; empty means profile defaults."""

    profile: str
    datapoints: dict[str, Any] = field(default_factory=dict)
    guessed: bool = False  # the cloud gave no datapoint ids, so profile defaults are a guess
    note: str = ""


@dataclass(frozen=True)
class Unsupported:
    reason: str  # key of REASONS, or "version" (set later from the LAN protocol)

    @property
    def text(self) -> str:
        return REASONS[self.reason]


def _first(codes: set[str], wanted: tuple[str, ...]) -> str | None:
    return next((c for c in wanted if c in codes), None)


def _dp_by_code(strategy: Mapping[Any, Mapping[str, Any]]) -> dict[str, tuple[str, tuple[int, int] | None]]:
    out: dict[str, tuple[str, tuple[int, int] | None]] = {}
    for dp_id, item in strategy.items():
        out[str(item.get("status_code"))] = (str(dp_id), _value_range(item.get("config_item") or {}))
    return out


def _value_range(config_item: Mapping[str, Any]) -> tuple[int, int] | None:
    try:
        desc = json.loads(config_item.get("valueDesc") or "{}")
        return int(desc["min"]), int(desc["max"])
    except (ValueError, KeyError, TypeError):
        return None


def _excluded(category: str, codes: set[str]) -> Unsupported | None:
    if category in LOCK_CATEGORIES:
        return Unsupported("lock")
    if codes & BATTERY_CODES:
        return Unsupported("battery")
    if category in SENSOR_CATEGORIES:
        return Unsupported("sensor")
    return None


def classify(
    category: str,
    status_codes: set[str],
    strategy: Mapping[Any, Mapping[str, Any]],
    points: Mapping[str, PointInfo] | None = None,
) -> Detection | Unsupported:
    """Pick a profile and its datapoints, or say why the device is unsupported."""
    if (excluded := _excluded(category, status_codes)) is not None:
        return excluded
    if category in CHARGER_CATEGORIES:
        return _charger(strategy, points or {})
    if category in LIGHT_CATEGORIES or _first(status_codes, LIGHT_POWER_CODES) is not None:
        return _with_datapoints(_light_profile(status_codes), LIGHT_POWER_CODES, status_codes, strategy, "")
    note = "multi-gang: only the first switch is imported" if "switch_2" in status_codes else ""
    return _with_datapoints("switch", SWITCH_CODES, status_codes, strategy, note)


def _light_profile(codes: set[str]) -> str:
    if _first(codes, COLOUR_CODES):
        return "light_rgb"
    return "light_cct" if _first(codes, COLOR_TEMP_CODES) else "light_dimmer"


def _with_datapoints(
    profile: str, power_codes: tuple[str, ...], codes: set[str], strategy: Mapping[Any, Mapping[str, Any]], note: str
) -> Detection | Unsupported:
    """The profile with datapoint ids from the cloud's strategy; a guess (profile defaults) without one."""
    power_code = _first(codes, power_codes)
    if power_code is None:
        return Unsupported("no_datapoints")
    if not strategy:
        return Detection(profile, guessed=True, note=note)
    dps = _dp_by_code(strategy)
    if power_code not in dps:
        return Unsupported("no_datapoints")
    if profile == "switch":
        return Detection(profile, {"switch": dps[power_code][0]}, note=note)
    return Detection(profile, _light_datapoints(dps, power_code, codes))


def _light_datapoints(dps: dict[str, tuple[str, tuple[int, int] | None]], power_code: str, codes: set[str]) -> dict[str, Any]:
    out: dict[str, Any] = {"power": dps[power_code][0]}
    for key, wanted in (("brightness", BRIGHTNESS_CODES), ("color_temp", COLOR_TEMP_CODES)):
        code = _first(set(dps) & codes, wanted)
        if code is not None:
            dp_id, rng = dps[code]
            out[key] = dp_id
            if rng is not None:
                out[f"{key}_range"] = list(rng)
    colour_code = _first(set(dps) & codes, COLOUR_CODES)
    if colour_code is not None:
        out["colour"] = dps[colour_code][0]
        out["colour_format"] = "hsv16" if colour_code.endswith("_v2") else "rgb8"  # the live value overrides this
        mode_code = _first(set(dps) & codes, MODE_CODES)
        if mode_code is not None:
            out["mode"] = dps[mode_code][0]
    return out


# -- generic entities (EV chargers) ----------------------------------------------------------------


def _json(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _entity(code: str, dp: str, info: PointInfo) -> dict[str, Any] | None:
    """One entity description (stored in the config entry), or None for a type we cannot show."""
    base = {"dp": dp, "code": code}
    desc = _json(info.values)
    if info.type == "Boolean":
        return {**base, "platform": "switch" if info.writable else "binary_sensor"}
    if info.type == "Enum":
        return {**base, **_enum_entity(desc, info.writable)}
    if info.type == "Integer":
        return {**base, **_integer_entity(desc, info.writable)}
    if info.type == "String" and not info.writable:
        return {**base, "platform": "sensor"}
    return None


def _enum_entity(desc: Mapping[str, Any], writable: bool) -> dict[str, Any]:
    options = [str(o) for o in desc.get("range", [])]
    if writable and options:
        return {"platform": "select", "options": options}
    return {"platform": "sensor"}


def _integer_entity(desc: Mapping[str, Any], writable: bool) -> dict[str, Any]:
    scale = int(desc.get("scale", 0) or 0)
    factor = 10**scale
    return {
        "platform": "number" if writable else "sensor",
        "scale": scale,
        "unit": desc.get("unit") or None,
        "min": desc.get("min", 0) / factor,
        "max": desc.get("max", 100) / factor,
        "step": (desc.get("step", 1) or 1) / factor,
    }


def _charger(strategy: Mapping[Any, Mapping[str, Any]], points: Mapping[str, PointInfo]) -> Detection | Unsupported:
    """An EV charger: show whatever its datapoint list supports (switch, sensors, number, select).

    Nothing here ever starts or stops charging by itself: every writable entity acts only when a person
    (or an automation they wrote) calls it.
    """
    dps = _dp_by_code(strategy)
    entities = []
    for code, info in points.items():
        if code in DEAD_CHARGER_CODES or code not in dps:
            continue
        if (entity := _entity(code, dps[code][0], info)) is not None:
            entities.append(entity)
    if not entities:
        return Unsupported("no_charger_datapoints")
    entities.sort(key=lambda e: int(e["dp"]) if e["dp"].isdigit() else 0)
    return Detection("generic", {"entities": entities}, note="EV charger: entities follow the cloud's datapoint list; nothing is switched automatically")
