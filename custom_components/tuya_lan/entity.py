"""Shared entity base."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TuyaLocalCoordinator
from .profiles import Point


class TuyaLocalEntity(CoordinatorEntity[TuyaLocalCoordinator]):
    """The device's one main entity (no ``point``), or one entity per generic datapoint (``point``)."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, coordinator: TuyaLocalCoordinator, title: str, point: Point | None = None) -> None:
        super().__init__(coordinator)
        self._point = point
        self._attr_unique_id = coordinator.device_id if point is None else f"{coordinator.device_id}_{point.dp}"
        if point is not None:
            self._attr_name = point.name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.device_id)}, name=title, manufacturer="Tuya"
        )

    def _dp(self, dp: str):
        return (self.coordinator.data or {}).get(dp)

    def _shown(self):
        """The point's value as people see it: numbers divided by their scale."""
        raw = self._dp(self._point.dp)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) and self._point.scale:
            return raw / 10**self._point.scale
        return raw
