"""Shared entity base."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TuyaLocalCoordinator


class TuyaLocalEntity(CoordinatorEntity[TuyaLocalCoordinator]):
    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, coordinator: TuyaLocalCoordinator, title: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = coordinator.device_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.device_id)}, name=title, manufacturer="Tuya"
        )

    def _dp(self, dp: str):
        return (self.coordinator.data or {}).get(dp)
