"""Selects: writable enum datapoints of a generic device (for example a charger's start / stop command)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import TuyaLocalEntity
from .profiles import resolve_profile


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    points = [pt for pt in resolve_profile(entry.data).points if pt.platform is Platform.SELECT]
    async_add_entities(TuyaLocalSelect(entry.runtime_data, entry.title, pt) for pt in points)


class TuyaLocalSelect(TuyaLocalEntity, SelectEntity):
    def __init__(self, coordinator, title, point) -> None:
        super().__init__(coordinator, title, point)
        self._attr_options = list(point.options)

    @property
    def current_option(self) -> str | None:
        value = self._dp(self._point.dp)
        return value if value in self._point.options else None

    async def async_select_option(self, option: str) -> None:
        # Only an explicit choice writes; nothing in this integration picks an option by itself.
        await self.coordinator.async_set_dps({self._point.dp: option})
