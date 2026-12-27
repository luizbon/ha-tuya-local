"""Switch platform."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_PROFILE
from .entity import TuyaLocalEntity
from .profiles import DEFAULT_PROFILE, PROFILES


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    profile = PROFILES[entry.data.get(CONF_PROFILE, DEFAULT_PROFILE)]
    if profile.switch_dp is not None:
        async_add_entities([TuyaLocalSwitch(entry.runtime_data, entry.title, profile.switch_dp)])


class TuyaLocalSwitch(TuyaLocalEntity, SwitchEntity):
    def __init__(self, coordinator, title: str, dp: str) -> None:
        super().__init__(coordinator, title)
        self._switch_dp = dp

    @property
    def is_on(self) -> bool | None:
        value = self._dp(self._switch_dp)
        return None if value is None else bool(value)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_dps({self._switch_dp: True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_dps({self._switch_dp: False})
