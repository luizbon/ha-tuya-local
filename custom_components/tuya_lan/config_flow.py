"""Config flow: import from Smart Life by QR code, discover on the LAN, or add manually."""

from __future__ import annotations

import asyncio
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import selector
from tuya_sharing import LoginControl

from . import cloud
from . import protocol as p
from .client import TuyaLocalClient
from .const import (
    CONF_CONNECTION,
    CONF_HEARTBEAT,
    CONF_LOG_TRAFFIC,
    CONF_SCAN_INTERVAL,
    CONNECTION_ON_DEMAND,
    CONNECTION_PERSISTENT,
    DEFAULT_CONNECTION,
    DEFAULT_HEARTBEAT_SECONDS,
    HEARTBEAT_LIMITS,
    SCAN_INTERVAL_LIMITS,
    SCAN_INTERVAL_SECONDS,
    CONF_DATAPOINTS,
    CONF_DEVICES,
    CONF_FORGET,
    CONF_RESCAN,
    CONF_DEVICE_ID,
    CONF_LOCAL_KEY,
    CONF_PROFILE,
    CONF_MAX_KELVIN,
    CONF_MIN_KELVIN,
    CONF_PROTOCOL_VERSION,
    CONF_USER_CODE,
    DEFAULT_PORT,
    DEFAULT_VERSION,
    DOMAIN,
)
from .importer import ImportItem, Status, entry_payload, plan_import
from .discovery import DiscoveredDevice, async_discover, async_request_targets, async_update_known_hosts
from .profiles import DEFAULT_PROFILE, MANUAL_PROFILES, PROFILES, resolve_profile

# Where the account's device list (with local keys, but never tokens) is kept after one QR scan.
# Lives only in memory (``hass.data``): gone on restart or when the user chooses to forget it.
CACHE_KEY = f"{DOMAIN}_account_devices"

IMPORT_ABORT_TEXT = {
    "cannot_connect": "could not connect to the device",
    "invalid_auth": "the device rejected the key or protocol version",
    "already_configured": "already added",
}


async def validate_connection(host: str, device_id: str, local_key: str, version: str, port: int = DEFAULT_PORT) -> None:
    """Connect and query once. Raises TuyaConnectionError / TuyaAuthError / TuyaProtocolError."""
    client = TuyaLocalClient(host, device_id, local_key, version, port=port)
    try:
        await client.connect()
        await client.status()
    finally:
        await client.close()


AUTO = "auto"
VERSION_CHOICES = (AUTO, *p.SUPPORTED_VERSIONS)  # "auto" asks the device: newest protocol first


async def check_connection(host: str, device_id: str, local_key: str, version: str) -> str:
    """Connect once and return the protocol version that worked (``version`` itself unless it is "auto").

    Raises TuyaConnectionError / TuyaAuthError / TuyaProtocolError. An unreachable host stops at once: no
    other version would help.
    """
    if version != AUTO:
        await validate_connection(host, device_id, local_key, version)
        return version
    failures: list[p.TuyaError] = []
    for candidate in reversed(p.SUPPORTED_VERSIONS):
        try:
            await validate_connection(host, device_id, local_key, candidate)
        except p.TuyaUnreachable:
            raise
        except p.TuyaError as err:
            failures.append(err)
        else:
            return candidate
    # A device that answers none of the versions rejects the key more often than it is an unknown protocol.
    raise next((e for e in failures if isinstance(e, p.TuyaAuthError)), failures[-1])


KELVIN_LIMITS = (1000, 10000)


class TuyaLocalOptionsFlow(OptionsFlow):
    """Per-device settings: how gently to talk to the device, and a light's Kelvin range (the Tuya cloud
    does not report it)."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        light = resolve_profile(self.config_entry.data, self.config_entry.options).light
        errors: dict[str, str] = {}
        if user_input is not None:
            if light is None or user_input[CONF_MIN_KELVIN] < user_input[CONF_MAX_KELVIN]:
                return self.async_create_entry(data=user_input)
            errors["base"] = "kelvin_order"
        current = {**self.config_entry.options, **(user_input or {})}
        fields: dict[Any, Any] = {
            vol.Required(CONF_CONNECTION, default=current.get(CONF_CONNECTION, DEFAULT_CONNECTION)): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[CONNECTION_ON_DEMAND, CONNECTION_PERSISTENT],
                    translation_key=CONF_CONNECTION,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(CONF_SCAN_INTERVAL, default=current.get(CONF_SCAN_INTERVAL, SCAN_INTERVAL_SECONDS)): vol.All(
                vol.Coerce(int), vol.Range(*SCAN_INTERVAL_LIMITS)
            ),
            vol.Required(CONF_HEARTBEAT, default=current.get(CONF_HEARTBEAT, DEFAULT_HEARTBEAT_SECONDS)): vol.All(
                vol.Coerce(int), vol.Range(*HEARTBEAT_LIMITS)
            ),
            vol.Required(CONF_LOG_TRAFFIC, default=current.get(CONF_LOG_TRAFFIC, False)): bool,
        }
        if light is not None:
            kelvin = vol.All(vol.Coerce(int), vol.Range(*KELVIN_LIMITS))
            fields[vol.Required(CONF_MIN_KELVIN, default=current.get(CONF_MIN_KELVIN, light.min_kelvin))] = kelvin
            fields[vol.Required(CONF_MAX_KELVIN, default=current.get(CONF_MAX_KELVIN, light.max_kelvin))] = kelvin
        return self.async_show_form(step_id="init", data_schema=vol.Schema(fields), errors=errors)


class TuyaLocalConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> TuyaLocalOptionsFlow:
        return TuyaLocalOptionsFlow()

    def __init__(self) -> None:
        self._discovered: dict[str, DiscoveredDevice] = {}
        self._prefill: dict[str, str] = {}
        # Smart Life import. Tokens and keys stay in this object (memory) for the life of the flow.
        self._login_control = LoginControl()
        self._user_code = ""
        self._qr_token = ""
        self._login: cloud.CloudLogin | None = None
        self._items: dict[str, ImportItem] = {}
        self._cloud_pick: ImportItem | None = None
        self._chosen: list[str] = []
        self._needs_ip: list[str] = []
        self._fixed: dict[str, tuple[str, str]] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="user", menu_options=["smartlife", "discover", "manual"])

    # -- import from Smart Life ----------------------------------------------------------------
    # Order: 1 QR scan (skipped when the account's devices are cached), 2 scan the network,
    # 3 tick devices, 4 import them all.

    def _cached(self) -> list[cloud.CloudDevice] | None:
        """The account's devices from an earlier QR scan, or None."""
        return self.hass.data.get(CACHE_KEY)

    async def async_step_smartlife(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Step 1: use the cached account devices, or ask for the User Code and show a QR code."""
        if self._cached() is not None and user_input is None:
            return await self._scan_and_pick()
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
        """Show the QR code; on submit, check the scan and read the account's devices once."""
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
        # Memory only: the devices (with their keys) but no tokens, which were expired right after reading.
        self.hass.data[CACHE_KEY] = devices
        return await self._scan_and_pick()

    async def _scan_and_pick(self) -> ConfigFlowResult:
        """Step 2: listen on the network; then step 3, the list."""
        await self._async_scan_lan()
        return await self.async_step_smartlife_pick()

    async def _async_scan_lan(self) -> None:
        """Listen for broadcasts and merge them with the account's devices by device ID."""
        # LAN addresses come from UDP broadcasts, not from the cloud (which only knows the public IP).
        self._discovered = await async_discover(targets=await async_request_targets(self.hass))
        async_update_known_hosts(self.hass, self._discovered.values())  # added devices that moved
        configured = {e.unique_id for e in self._async_current_entries()}
        self._items = {i.device_id: i for i in plan_import(self._cached() or [], self._discovered, configured)}

    def _skipped_text(self) -> str:
        lines = [f"- {i.label}" for i in self._items.values() if not i.selectable]
        return "\n".join(lines) or "none"

    async def async_step_smartlife_pick(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Step 3: tick devices. Rescan the network or forget the cached account devices from here."""
        errors: dict[str, str] = {}
        ticked: list[str] | None = None
        if user_input is not None:
            ticked = user_input.get(CONF_DEVICES, [])
            if user_input.get(CONF_FORGET):
                self.hass.data.pop(CACHE_KEY, None)
                return await self.async_step_smartlife()  # asks for the User Code, shows a new QR code
            if user_input.get(CONF_RESCAN):
                await self._async_scan_lan()  # no QR scan: the account's devices are cached
            else:
                chosen = [i for i in ticked if i in self._items and self._items[i].selectable]
                if chosen:
                    return await self._start_import(chosen)
                errors["base"] = "none_selected"
        options = [{"value": i.device_id, "label": i.label} for i in self._items.values() if i.selectable]
        default = self._default_ticks(ticked)
        schema = vol.Schema(
            {
                vol.Required(CONF_DEVICES, default=default): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=options, multiple=True, mode=selector.SelectSelectorMode.LIST)
                ),
                vol.Optional(CONF_RESCAN, default=False): bool,
                vol.Optional(CONF_FORGET, default=False): bool,
            }
        )
        return self.async_show_form(
            step_id="smartlife_pick",
            data_schema=schema,
            errors=errors,
            description_placeholders={"skipped": self._skipped_text()},
        )

    def _default_ticks(self, ticked: list[str] | None) -> list[str]:
        """First view: tick what is ready. After a rescan: keep the user's ticks that are still selectable."""
        if ticked is None:
            return [i for i, item in self._items.items() if item.status is Status.READY]
        return [i for i in ticked if i in self._items and self._items[i].selectable]

    async def _start_import(self, chosen: list[str]) -> ConfigFlowResult:
        """Step 4: one device gets the confirmation form; several are imported together."""
        self._chosen = chosen
        if len(chosen) == 1:
            self._cloud_pick = self._items[chosen[0]]
            return await self.async_step_smartlife_confirm()
        self._needs_ip = [i for i in chosen if self._items[i].status is Status.NEEDS_IP]
        return await self._next_fix_or_import()

    async def _next_fix_or_import(self) -> ConfigFlowResult:
        if self._needs_ip:
            return await self.async_step_smartlife_fix()
        return await self._import_chosen()

    async def async_step_smartlife_fix(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the address of one chosen device that UDP discovery did not hear."""
        item = self._items[self._needs_ip[0]]
        if user_input is not None:
            self._fixed[item.device_id] = (user_input[CONF_HOST].strip(), user_input[CONF_PROTOCOL_VERSION])
            self._needs_ip.pop(0)
            return await self._next_fix_or_import()
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST): str,
                vol.Required(CONF_PROTOCOL_VERSION, default=AUTO): vol.In(VERSION_CHOICES),
            }
        )
        return self.async_show_form(
            step_id="smartlife_fix", data_schema=schema, description_placeholders={"device": item.name}
        )

    async def _import_chosen(self) -> ConfigFlowResult:
        """Create every chosen device as its own entry; one failing device never blocks the others."""
        payloads = []
        for dev_id in self._chosen:
            item = self._items[dev_id]
            host, version = self._fixed.get(dev_id, (item.host, item.version))
            payloads.append(entry_payload(item, host, version))
        results = await asyncio.gather(*(self._import_one(pl) for pl in payloads))
        added = [name for name, outcome in results if outcome is None]
        failed = [f"{name} ({outcome})" for name, outcome in results if outcome is not None]
        summary = "Added: " + (", ".join(added) or "nothing") + "."
        if failed:
            summary += " Not added: " + ", ".join(failed) + "."
        return self.async_abort(reason="bulk_result", description_placeholders={"summary": summary})

    async def _import_one(self, payload: dict[str, Any]) -> tuple[str, str | None]:
        """Run a child import flow. Returns (name, None) on success or (name, short reason)."""
        try:
            result = await self.hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_IMPORT}, data=payload
            )
        except Exception:  # noqa: BLE001 - never echo: the error could mention the payload
            return payload["name"], "unexpected error"
        if result["type"] is FlowResultType.CREATE_ENTRY:
            return payload["name"], None
        return payload["name"], IMPORT_ABORT_TEXT.get(result.get("reason", ""), "could not be added")

    async def async_step_import(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Add one device from a bulk import: validate it, then create the entry."""
        await self.async_set_unique_id(data[CONF_DEVICE_ID])
        self._abort_if_unique_id_configured()
        try:
            version = await check_connection(data[CONF_HOST], data[CONF_DEVICE_ID], data[CONF_LOCAL_KEY], data[CONF_PROTOCOL_VERSION])
        except p.TuyaAuthError:
            return self.async_abort(reason="invalid_auth")
        except p.TuyaError:
            return self.async_abort(reason="cannot_connect")
        saved = {**data, CONF_PROTOCOL_VERSION: version}
        return self.async_create_entry(title=data[CONF_NAME], data={k: v for k, v in saved.items() if k != CONF_NAME})

    async def async_step_smartlife_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """One device chosen: confirm host / version / profile. The local key is never shown."""
        item = self._cloud_pick
        assert item is not None
        dev = item.device
        errors: dict[str, str] = {}
        d = {
            CONF_NAME: dev.name,
            CONF_HOST: item.host,
            CONF_PROTOCOL_VERSION: item.version,
            CONF_PROFILE: dev.result.profile,
        }
        if user_input is not None:
            d = {**d, **user_input}
            await self.async_set_unique_id(dev.device_id)
            self._abort_if_unique_id_configured()
            payload = entry_payload(item, d[CONF_HOST], d[CONF_PROTOCOL_VERSION], d[CONF_NAME])
            payload[CONF_PROFILE] = d[CONF_PROFILE]
            if d[CONF_PROFILE] != dev.result.profile:
                payload.pop(CONF_DATAPOINTS, None)  # detected datapoints belong to the detected profile
            try:
                payload[CONF_PROTOCOL_VERSION] = await check_connection(
                    payload[CONF_HOST], dev.device_id, dev.local_key, payload[CONF_PROTOCOL_VERSION]
                )
            except p.TuyaAuthError:
                errors["base"] = "invalid_auth"
            except p.TuyaError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(title=payload[CONF_NAME], data={k: v for k, v in payload.items() if k != CONF_NAME})
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=d[CONF_NAME]): str,
                vol.Required(CONF_HOST, default=d[CONF_HOST]): str,
                vol.Required(CONF_PROTOCOL_VERSION, default=d[CONF_PROTOCOL_VERSION]): vol.In(VERSION_CHOICES),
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
            self._discovered = await async_discover(targets=await async_request_targets(self.hass))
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
                    version = await check_connection(
                        user_input[CONF_HOST], user_input[CONF_DEVICE_ID], user_input[CONF_LOCAL_KEY], user_input[CONF_PROTOCOL_VERSION]
                    )
                except p.TuyaAuthError:
                    errors["base"] = "invalid_auth"
                except p.TuyaError:
                    errors["base"] = "cannot_connect"
                else:
                    saved = {**user_input, CONF_PROTOCOL_VERSION: version}
                    return self.async_create_entry(title=user_input[CONF_NAME], data={k: v for k, v in saved.items() if k != CONF_NAME})
            self._prefill = {k: v for k, v in user_input.items() if isinstance(v, str)}
        d = self._prefill
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=d.get(CONF_NAME, "Tuya device")): str,
                vol.Required(CONF_HOST, default=d.get(CONF_HOST, "")): str,
                vol.Required(CONF_DEVICE_ID, default=d.get(CONF_DEVICE_ID, "")): str,
                vol.Required(CONF_LOCAL_KEY, default=d.get(CONF_LOCAL_KEY, "")): str,
                vol.Required(CONF_PROTOCOL_VERSION, default=d.get(CONF_PROTOCOL_VERSION, AUTO)): vol.In(VERSION_CHOICES),
                vol.Required(CONF_PROFILE, default=d.get(CONF_PROFILE, DEFAULT_PROFILE)): vol.In({k: v.name for k, v in MANUAL_PROFILES.items()}),
            }
        )
        return self.async_show_form(step_id="manual", data_schema=schema, errors=errors)
