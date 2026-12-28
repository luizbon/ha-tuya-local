"""Tuya LAN: control Tuya devices over the LAN, no cloud."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN
from .coordinator import TuyaLocalCoordinator
from .discovery import DiscoveredDevice, DiscoveryWatcher, HostLocator, async_request_targets, async_update_known_hosts
from .profiles import resolve_profile

type TuyaLocalConfigEntry = ConfigEntry[TuyaLocalCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: TuyaLocalConfigEntry) -> bool:
    # Start listening first: a device that moved cannot pass its first refresh until its IP is updated.
    state = await _async_watch(hass, entry)
    coordinator = TuyaLocalCoordinator(hass, entry, locator=state.locator)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    profile = resolve_profile(entry.data)
    entry.async_on_unload(entry.add_update_listener(_options_listener(dict(entry.options))))
    await hass.config_entries.async_forward_entry_setups(entry, profile.platforms)
    return True


def _options_listener(applied: dict):
    """A listener that reloads the entry when its options differ from those the entities were built with.

    Other updates (a device that moved: the host changes and a reload is scheduled already) must not reload twice.
    """

    async def listener(hass: HomeAssistant, entry: TuyaLocalConfigEntry) -> None:
        if dict(entry.options) != applied:
            await hass.config_entries.async_reload(entry.entry_id)

    return listener


async def _async_watch(hass: HomeAssistant, entry: ConfigEntry) -> _Watch:
    """One shared listener for all entries: it follows devices whose DHCP lease changed."""
    state = hass.data.get(DOMAIN)
    if state is None:

        @callback
        def on_device(dev: DiscoveredDevice) -> None:
            async_update_known_hosts(hass, [dev])

        targets = await async_request_targets(hass)
        state = hass.data[DOMAIN] = _Watch(DiscoveryWatcher(on_device, targets=targets), set(), HostLocator(targets=targets))
        await state.watcher.async_start()
    state.entries.add(entry.entry_id)
    return state


@dataclass
class _Watch:
    watcher: DiscoveryWatcher
    entries: set[str]
    locator: HostLocator


async def async_unload_entry(hass: HomeAssistant, entry: TuyaLocalConfigEntry) -> bool:
    profile = resolve_profile(entry.data)
    unloaded = await hass.config_entries.async_unload_platforms(entry, profile.platforms)
    if unloaded:
        await entry.runtime_data.async_shutdown()
        if (state := hass.data.get(DOMAIN)) is not None:
            state.entries.discard(entry.entry_id)
            if not state.entries:
                state.watcher.stop()
                hass.data.pop(DOMAIN)
    return unloaded
