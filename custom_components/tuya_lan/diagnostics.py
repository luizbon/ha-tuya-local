"""Diagnostics: what an entry has done since setup, without keys, hosts or datapoint values."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from . import TuyaLocalConfigEntry


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: TuyaLocalConfigEntry) -> dict[str, Any]:
    coordinator = entry.runtime_data
    return {
        "protocol_version": coordinator.client.version,
        "options": dict(entry.options),
        "available": coordinator.last_update_success,
        "activity": coordinator.activity(),
    }
