"""Config flow: import from Smart Life by QR code, discover on the LAN, or add manually."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.helpers import selector
from tuya_sharing import LoginControl

from . import cloud
from . import protocol as p
from .client import TuyaLocalClient
from .const import (
    CONF_DEVICE_ID,
    CONF_LOCAL_KEY,
    CONF_PROFILE,
    CONF_PROTOCOL_VERSION,
    CONF_USER_CODE,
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
        # Smart Life import. Tokens and keys stay in this object (memory) for the life of the flow.
        self._login_control = LoginControl()
        self._user_code = ""
        self._qr_token = ""
        self._login: cloud.CloudLogin | None = None
        self._cloud_devices: dict[str, cloud.CloudDevice] = {}
        self._cloud_pick: cloud.CloudDevice | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="user", menu_options=["smartlife", "discover", "manual"])

    async def async_step_smartlife(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the Smart Life User Code, then show a QR code to scan."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            self._user_code = user_input[CONF_USER_CODE].strip()
            qr_token, err = await self.hass.async_add_executor_job(cloud.request_qr, self._login_control, self._user_code)
            if qr_token:
                self._qr_token = qr_token
                return await self.async_step_smartlife_scan()
            errors["base"] = "login_error"
            placeholders = {"msg": err.msg, "code": err.code}
        return self.async_show_form(
            step_id="smartlife",
            data_schema=vol.Schema({vol.Required(CONF_USER_CODE, default=self._user_code): str}),
            errors=errors,
            description_placeholders=placeholders,
        )

    def _qr_form(self, errors: dict[str, str] | None = None, placeholders: dict[str, str] | None = None) -> ConfigFlowResult:
        return self.async_show_form(
            step_id="smartlife_scan",
            data_schema=vol.Schema(
                {
                    vol.Optional("QR"): selector.QrCodeSelector(
                        selector.QrCodeSelectorConfig(
                            data=f"tuyaSmart--qrLogin?token={self._qr_token}",
                            scale=5,
                            error_correction_level=selector.QrErrorCorrectionLevel.QUARTILE,
                        )
                    )
                }
            ),
            errors=errors or {},
            description_placeholders=placeholders or {},
        )

    async def async_step_smartlife_scan(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the QR code; on submit, check the scan and list the account's devices."""
        if user_input is None:
            return self._qr_form()
        login, err = await self.hass.async_add_executor_job(
            cloud.poll_login, self._login_control, self._qr_token, self._user_code
        )
        if login is None:
            # The code may have expired or not been scanned: get a fresh one and let the user retry.
            qr_token, _ = await self.hass.async_add_executor_job(cloud.request_qr, self._login_control, self._user_code)
            self._qr_token = qr_token or self._qr_token
            return self._qr_form({"base": "login_error"}, {"msg": err.msg, "code": err.code})
        try:
            devices = await self.hass.async_add_executor_job(cloud.fetch_devices, login)
        except Exception:  # noqa: BLE001 - requests/SDK errors; never echo them, they may carry URLs with tokens
            return self.async_abort(reason="cloud_error")
        configured = {e.unique_id for e in self._async_current_entries()}
        self._cloud_devices = {d.device_id: d for d in devices if d.device_id not in configured}
        if not self._cloud_devices:
            return self.async_abort(reason="no_cloud_devices")
        # LAN addresses come from UDP broadcasts, not from the cloud (which only knows the public IP).
        self._discovered = await async_discover()
        return await self.async_step_smartlife_pick()

    async def async_step_smartlife_pick(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._cloud_pick = self._cloud_devices[user_input[CONF_DEVICE_ID]]
            return await self.async_step_smartlife_confirm()
        choices = {d.device_id: f"{d.name} ({d.product_name})" for d in self._cloud_devices.values()}
        return self.async_show_form(step_id="smartlife_pick", data_schema=vol.Schema({vol.Required(CONF_DEVICE_ID): vol.In(choices)}))

    async def async_step_smartlife_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Confirm host / version / profile. The local key is filled in server-side, never shown."""
        dev = self._cloud_pick
        assert dev is not None
        errors: dict[str, str] = {}
        seen = self._discovered.get(dev.device_id)
        d = {
            CONF_NAME: dev.name,
            CONF_HOST: seen.host if seen else "",
            CONF_PROTOCOL_VERSION: seen.version if seen and seen.version in p.SUPPORTED_VERSIONS else DEFAULT_VERSION,
            CONF_PROFILE: dev.profile,
        }
        if user_input is not None:
            d = {**d, **user_input}
            await self.async_set_unique_id(dev.device_id)
            self._abort_if_unique_id_configured()
            try:
                await validate_connection(d[CONF_HOST], dev.device_id, dev.local_key, d[CONF_PROTOCOL_VERSION])
            except p.TuyaAuthError:
                errors["base"] = "invalid_auth"
            except p.TuyaError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(
                    title=d[CONF_NAME],
                    data={
                        CONF_HOST: d[CONF_HOST],
                        CONF_DEVICE_ID: dev.device_id,
                        CONF_LOCAL_KEY: dev.local_key,
                        CONF_PROTOCOL_VERSION: d[CONF_PROTOCOL_VERSION],
                        CONF_PROFILE: d[CONF_PROFILE],
                    },
                )
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=d[CONF_NAME]): str,
                vol.Required(CONF_HOST, default=d[CONF_HOST]): str,
                vol.Required(CONF_PROTOCOL_VERSION, default=d[CONF_PROTOCOL_VERSION]): vol.In(p.SUPPORTED_VERSIONS),
                vol.Required(CONF_PROFILE, default=d[CONF_PROFILE]): vol.In({k: v.name for k, v in PROFILES.items()}),
            }
        )
        return self.async_show_form(step_id="smartlife_confirm", data_schema=schema, errors=errors)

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
