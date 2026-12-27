"""Light platform: on/off, brightness and color temperature."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ColorMode,
    LightEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_PROFILE
from .entity import TuyaLocalEntity
from .profiles import DEFAULT_PROFILE, PROFILES, LightMapping, scale


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    profile = PROFILES[entry.data.get(CONF_PROFILE, DEFAULT_PROFILE)]
    if profile.light is not None:
        async_add_entities([TuyaLocalLight(entry.runtime_data, entry.title, profile.light)])


class TuyaLocalLight(TuyaLocalEntity, LightEntity):
    def __init__(self, coordinator, title: str, mapping: LightMapping) -> None:
        super().__init__(coordinator, title)
        self._m = mapping
        if mapping.color_temp_dp:
            mode = ColorMode.COLOR_TEMP
        elif mapping.brightness_dp:
            mode = ColorMode.BRIGHTNESS
        else:
            mode = ColorMode.ONOFF
        self._attr_supported_color_modes = {mode}
        self._attr_color_mode = mode
        self._attr_min_color_temp_kelvin = mapping.min_kelvin
        self._attr_max_color_temp_kelvin = mapping.max_kelvin

    @property
    def is_on(self) -> bool | None:
        value = self._dp(self._m.power_dp)
        return None if value is None else bool(value)

    @property
    def brightness(self) -> int | None:
        raw = self._dp(self._m.brightness_dp) if self._m.brightness_dp else None
        return None if raw is None else scale(raw, self._m.brightness_range, (1, 255))

    @property
    def color_temp_kelvin(self) -> int | None:
        raw = self._dp(self._m.color_temp_dp) if self._m.color_temp_dp else None
        if raw is None:
            return None
        return scale(raw, self._m.color_temp_range, (self._m.min_kelvin, self._m.max_kelvin))

    async def async_turn_on(self, **kwargs: Any) -> None:
        dps: dict[str, Any] = {self._m.power_dp: True}
        if self._m.brightness_dp and ATTR_BRIGHTNESS in kwargs:
            dps[self._m.brightness_dp] = scale(kwargs[ATTR_BRIGHTNESS], (1, 255), self._m.brightness_range)
        if self._m.color_temp_dp and ATTR_COLOR_TEMP_KELVIN in kwargs:
            dps[self._m.color_temp_dp] = scale(
                kwargs[ATTR_COLOR_TEMP_KELVIN],
                (self._m.min_kelvin, self._m.max_kelvin),
                self._m.color_temp_range,
            )
        await self.coordinator.async_set_dps(dps)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_dps({self._m.power_dp: False})
