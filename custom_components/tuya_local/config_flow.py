"""Config flow: discover on the LAN or add manually (host, device id, local key)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_NAME

from . import protocol as p
from .client import TuyaLocalClient
from .const import (
    CONF_DEVICE_ID,
    CONF_LOCAL_KEY,
    CONF_PROFILE,
    CONF_PROTOCOL_VERSION,
    DEFAULT_PORT,
    DEFAULT_VERSION,
    DOMAIN,
)
from .discovery import DiscoveredDevice, async_discover
from .profiles import DEFAULT_PROFILE, PROFILES


async def validate_connection(host: str, device_id: str, local_key: str, version: str, port: int = DEFAULT_PORT) -> None:
    """Connect and query once. Raises TuyaConnectionError / TuyaAuthError / TuyaProtocolError."""
    client = TuyaLocalClient(host, device_id, local_key, version, port=port)
    try:
        await client.connect()
        await client.status()
    finally:
        await client.close()


class TuyaLocalConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._discovered: dict[str, DiscoveredDevice] = {}
        self._prefill: dict[str, str] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="user", menu_options=["discover", "manual"])

    async def async_step_discover(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            dev = self._discovered[user_input[CONF_DEVICE_ID]]
            self._prefill = {CONF_HOST: dev.host, CONF_DEVICE_ID: dev.device_id, CONF_PROTOCOL_VERSION: dev.version}
            return await self.async_step_manual()
        if not self._discovered:
            self._discovered = await async_discover()
        configured = {e.unique_id for e in self._async_current_entries()}
        choices = {d.device_id: f"{d.device_id} ({d.host})" for d in self._discovered.values() if d.device_id not in configured}
        if not choices:
            return await self.async_step_manual(errors={"base": "no_devices_found"})
        return self.async_show_form(step_id="discover", data_schema=vol.Schema({vol.Required(CONF_DEVICE_ID): vol.In(choices)}))

    async def async_step_manual(self, user_input: dict[str, Any] | None = None, errors: dict[str, str] | None = None) -> ConfigFlowResult:
        errors = dict(errors or {})
        if user_input is not None:
            user_input = {**user_input, CONF_LOCAL_KEY: user_input[CONF_LOCAL_KEY].strip()}
            if len(user_input[CONF_LOCAL_KEY].encode()) != 16:
                errors[CONF_LOCAL_KEY] = "invalid_local_key"
            else:
                await self.async_set_unique_id(user_input[CONF_DEVICE_ID])
                self._abort_if_unique_id_configured()
                try:
                    await validate_connection(
                        user_input[CONF_HOST], user_input[CONF_DEVICE_ID], user_input[CONF_LOCAL_KEY], user_input[CONF_PROTOCOL_VERSION]
                    )
                except p.TuyaAuthError:
                    errors["base"] = "invalid_auth"
                except p.TuyaError:
                    errors["base"] = "cannot_connect"
                else:
                    return self.async_create_entry(title=user_input[CONF_NAME], data={k: v for k, v in user_input.items() if k != CONF_NAME})
            self._prefill = {k: v for k, v in user_input.items() if isinstance(v, str)}
        d = self._prefill
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=d.get(CONF_NAME, "Tuya device")): str,
                vol.Required(CONF_HOST, default=d.get(CONF_HOST, "")): str,
                vol.Required(CONF_DEVICE_ID, default=d.get(CONF_DEVICE_ID, "")): str,
                vol.Required(CONF_LOCAL_KEY, default=d.get(CONF_LOCAL_KEY, "")): str,
                vol.Required(CONF_PROTOCOL_VERSION, default=d.get(CONF_PROTOCOL_VERSION, DEFAULT_VERSION)): vol.In(p.SUPPORTED_VERSIONS),
                vol.Required(CONF_PROFILE, default=d.get(CONF_PROFILE, DEFAULT_PROFILE)): vol.In({k: v.name for k, v in PROFILES.items()}),
            }
        )
        return self.async_show_form(step_id="manual", data_schema=schema, errors=errors)
