"""Light platform: on/off, brightness, color temperature and colour."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import colour
from .entity import TuyaLocalEntity
from .profiles import LightMapping, resolve_profile, scale, with_live_colour


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    profile = resolve_profile(entry.data)
    if profile.light is not None:
        coordinator = entry.runtime_data
        # Entries imported before colour support get colour here, from what the device reports.
        mapping = with_live_colour(profile.light, coordinator.data or {})
        async_add_entities([TuyaLocalLight(coordinator, entry.title, mapping)])


class TuyaLocalLight(TuyaLocalEntity, LightEntity):
    def __init__(self, coordinator, title: str, mapping: LightMapping) -> None:
        super().__init__(coordinator, title)
        self._m = mapping
        modes: set[ColorMode] = set()
        if mapping.colour_dp:
            modes.add(ColorMode.HS)
        if mapping.color_temp_dp:
            modes.add(ColorMode.COLOR_TEMP)
        if not modes:
            modes.add(ColorMode.BRIGHTNESS if mapping.brightness_dp else ColorMode.ONOFF)
        self._attr_supported_color_modes = modes
        self._attr_min_color_temp_kelvin = mapping.min_kelvin
        self._attr_max_color_temp_kelvin = mapping.max_kelvin
        lo, hi = mapping.brightness_range
        self._v_floor = lo / hi  # the dimmest value the device accepts, as a fraction of full

    # -- state ----------------------------------------------------------------------------------

    @property
    def is_on(self) -> bool | None:
        value = self._dp(self._m.power_dp)
        return None if value is None else bool(value)

    def _colour(self) -> tuple[float, float, float] | None:
        """(hue 0-360, saturation 0-1, value 0-1) as the device reports it."""
        if not self._m.colour_dp:
            return None
        raw = self._dp(self._m.colour_dp)
        return colour.decode(raw, self._colour_format()) if isinstance(raw, str) else None

    def _colour_format(self) -> str:
        return colour.detect_format(self._dp(self._m.colour_dp)) or self._m.colour_format or colour.HSV16

    def _in_colour_mode(self) -> bool:
        if not self._m.colour_dp:
            return False
        if ColorMode.COLOR_TEMP not in self._attr_supported_color_modes:
            return True
        return self._m.mode_dp is not None and self._dp(self._m.mode_dp) == "colour"

    @property
    def color_mode(self) -> ColorMode:
        if len(self._attr_supported_color_modes) == 1:
            return next(iter(self._attr_supported_color_modes))
        return ColorMode.HS if self._in_colour_mode() else ColorMode.COLOR_TEMP

    @property
    def hs_color(self) -> tuple[float, float] | None:
        hsv = self._colour()
        return None if hsv is None else (hsv[0], hsv[1] * 100)

    @property
    def brightness(self) -> int | None:
        if self._in_colour_mode():
            hsv = self._colour()
            return None if hsv is None else max(1, round(hsv[2] * 255))
        raw = self._dp(self._m.brightness_dp) if self._m.brightness_dp else None
        return None if raw is None else scale(raw, self._m.brightness_range, (1, 255))

    @property
    def color_temp_kelvin(self) -> int | None:
        raw = self._dp(self._m.color_temp_dp) if self._m.color_temp_dp else None
        if raw is None:
            return None
        return scale(raw, self._m.color_temp_range, (self._m.min_kelvin, self._m.max_kelvin))

    # -- commands -------------------------------------------------------------------------------

    def _colour_dps(self, hue: float, saturation: float, value: float) -> dict[str, Any]:
        encoded = colour.encode(hue, saturation, max(value, self._v_floor), self._colour_format())
        dps: dict[str, Any] = {self._m.colour_dp: encoded}
        if self._m.mode_dp:
            dps[self._m.mode_dp] = "colour"
        return dps

    def _white_dps(self, kelvin: int, bri: int | None) -> dict[str, Any]:
        m = self._m
        dps: dict[str, Any] = {m.color_temp_dp: scale(kelvin, (m.min_kelvin, m.max_kelvin), m.color_temp_range)}
        if m.mode_dp and m.colour_dp:
            dps[m.mode_dp] = "white"
        if m.brightness_dp and bri is not None:
            dps[m.brightness_dp] = scale(bri, (1, 255), m.brightness_range)
        return dps

    def _brightness_dps(self, bri: int) -> dict[str, Any]:
        """Brightness alone: in colour mode it is the colour's value, otherwise the white brightness datapoint."""
        current = self._colour()
        if self._in_colour_mode() and current is not None:
            return self._colour_dps(current[0], current[1], bri / 255)
        if self._m.brightness_dp:
            return {self._m.brightness_dp: scale(bri, (1, 255), self._m.brightness_range)}
        return {}

    async def async_turn_on(self, **kwargs: Any) -> None:
        m = self._m
        dps: dict[str, Any] = {m.power_dp: True}
        hs = kwargs.get(ATTR_HS_COLOR)
        bri = kwargs.get(ATTR_BRIGHTNESS)
        kelvin = kwargs.get(ATTR_COLOR_TEMP_KELVIN)
        if hs is not None and m.colour_dp:
            current = self._colour()
            value = bri / 255 if bri is not None else (current[2] if current else 1.0)
            dps.update(self._colour_dps(hs[0], hs[1] / 100, value))
        elif kelvin is not None and m.color_temp_dp:
            dps.update(self._white_dps(kelvin, bri))
        elif bri is not None:
            dps.update(self._brightness_dps(bri))
        await self.coordinator.async_set_dps(dps)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_dps({self._m.power_dp: False})
