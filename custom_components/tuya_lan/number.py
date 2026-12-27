"""Numbers: writable integer datapoints of a generic device (for example a charging current limit)."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import TuyaLocalEntity
from .profiles import resolve_profile


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    points = [pt for pt in resolve_profile(entry.data).points if pt.platform is Platform.NUMBER]
    async_add_entities(TuyaLocalNumber(entry.runtime_data, entry.title, pt) for pt in points)


class TuyaLocalNumber(TuyaLocalEntity, NumberEntity):
    def __init__(self, coordinator, title, point) -> None:
        super().__init__(coordinator, title, point)
        self._attr_native_min_value = point.minimum
        self._attr_native_max_value = point.maximum
        self._attr_native_step = point.step
        self._attr_native_unit_of_measurement = point.unit

    @property
    def native_value(self) -> float | None:
        return self._shown()

    async def async_set_native_value(self, value: float) -> None:
        # Never beyond what the cloud says the device accepts.
        value = min(max(value, self._point.minimum), self._point.maximum)
        await self.coordinator.async_set_dps({self._point.dp: round(value * 10**self._point.scale)})
