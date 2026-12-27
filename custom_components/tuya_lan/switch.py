"""Switch platform: a plug's switch, or the writable on/off datapoints of a generic device."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import TuyaLocalEntity
from .profiles import Point, resolve_profile


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    profile = resolve_profile(entry.data)
    entities = []
    if profile.switch_dp is not None:
        entities.append(TuyaLocalSwitch(entry.runtime_data, entry.title, profile.switch_dp))
    entities += [
        TuyaLocalSwitch(entry.runtime_data, entry.title, pt.dp, pt) for pt in profile.points if pt.platform is Platform.SWITCH
    ]
    async_add_entities(entities)


class TuyaLocalSwitch(TuyaLocalEntity, SwitchEntity):
    def __init__(self, coordinator, title: str, dp: str, point: Point | None = None) -> None:
        super().__init__(coordinator, title, point)
        self._switch_dp = dp

    @property
    def is_on(self) -> bool | None:
        value = self._dp(self._switch_dp)
        return None if value is None else bool(value)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_dps({self._switch_dp: True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_dps({self._switch_dp: False})
