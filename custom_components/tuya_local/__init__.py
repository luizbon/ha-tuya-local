"""Tuya Local: control Tuya devices over the LAN, no cloud."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import CONF_PROFILE
from .coordinator import TuyaLocalCoordinator
from .profiles import DEFAULT_PROFILE, PROFILES

type TuyaLocalConfigEntry = ConfigEntry[TuyaLocalCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: TuyaLocalConfigEntry) -> bool:
    coordinator = TuyaLocalCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    profile = PROFILES[entry.data.get(CONF_PROFILE, DEFAULT_PROFILE)]
    await hass.config_entries.async_forward_entry_setups(entry, [Platform(profile.platform)])
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TuyaLocalConfigEntry) -> bool:
    profile = PROFILES[entry.data.get(CONF_PROFILE, DEFAULT_PROFILE)]
    unloaded = await hass.config_entries.async_unload_platforms(entry, [Platform(profile.platform)])
    if unloaded:
        await entry.runtime_data.async_shutdown()
    return unloaded
