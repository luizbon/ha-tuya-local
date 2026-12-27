"""Binary sensors: read-only on/off datapoints of a generic device."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import TuyaLocalEntity
from .profiles import resolve_profile


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    points = [pt for pt in resolve_profile(entry.data).points if pt.platform is Platform.BINARY_SENSOR]
    async_add_entities(TuyaLocalBinarySensor(entry.runtime_data, entry.title, pt) for pt in points)


class TuyaLocalBinarySensor(TuyaLocalEntity, BinarySensorEntity):
    @property
    def is_on(self) -> bool | None:
        value = self._dp(self._point.dp)
        return None if value is None else bool(value)
