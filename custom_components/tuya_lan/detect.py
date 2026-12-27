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

REASONS = {
    "lock": "locks are not supported",
    "charger": "chargers are not supported",
    "battery": "battery-powered devices sleep and cannot be controlled over the LAN",
    "sensor": "sensors are not supported",
    "sub": "sub-device (Zigbee/Bluetooth) with no LAN address of its own",
    "no_key": "the cloud returned no local key",
    "no_datapoints": "no switch or light datapoints found",
}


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
    if category in CHARGER_CATEGORIES:
        return Unsupported("charger")
    if codes & BATTERY_CODES:
        return Unsupported("battery")
    if category in SENSOR_CATEGORIES:
        return Unsupported("sensor")
    return None


def classify(category: str, status_codes: set[str], strategy: Mapping[Any, Mapping[str, Any]]) -> Detection | Unsupported:
    """Pick a profile and its datapoints, or say why the device is unsupported."""
    if (excluded := _excluded(category, status_codes)) is not None:
        return excluded
    is_light = category in LIGHT_CATEGORIES or _first(status_codes, LIGHT_POWER_CODES) is not None
    power_code = _first(status_codes, LIGHT_POWER_CODES if is_light else SWITCH_CODES)
    if power_code is None:
        return Unsupported("no_datapoints")
    cct_code = _first(status_codes, COLOR_TEMP_CODES) if is_light else None
    profile = ("light_cct" if cct_code else "light_dimmer") if is_light else "switch"
    note = "multi-gang: only the first switch is imported" if "switch_2" in status_codes and not is_light else ""
    if not strategy:
        return Detection(profile, guessed=True, note=note)
    dps = _dp_by_code(strategy)
    if power_code not in dps:
        return Unsupported("no_datapoints")
    if not is_light:
        return Detection(profile, {"switch": dps[power_code][0]}, note=note)
    return Detection(profile, _light_datapoints(dps, power_code, status_codes))


def _light_datapoints(dps: dict[str, tuple[str, tuple[int, int] | None]], power_code: str, codes: set[str]) -> dict[str, Any]:
    out: dict[str, Any] = {"power": dps[power_code][0]}
    for key, wanted in (("brightness", BRIGHTNESS_CODES), ("color_temp", COLOR_TEMP_CODES)):
        code = _first(set(dps) & codes, wanted)
        if code is not None:
            dp_id, rng = dps[code]
            out[key] = dp_id
            if rng is not None:
                out[f"{key}_range"] = list(rng)
    return out
