"""Import device IDs and local keys from a Smart Life / Tuya Smart account by QR code.

Same login Home Assistant's own Tuya integration uses (``tuya-device-sharing-sdk``): the user
enters their *User Code*, scans a QR code in the app, and we read their device list once.
Everything here is blocking (``requests``); call it from an executor.

Secrets: access tokens live only in the objects returned here and are never logged or stored.
``fetch_devices`` expires the session token as soon as the list is read. Only the device id,
local key and a few descriptive fields leave this module, and the config flow keeps just
the id and key.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import requests
from tuya_sharing import LoginControl, Manager, SharingTokenListener

from .const import TUYA_CLIENT_ID, TUYA_SCHEMA
from .profiles import DEFAULT_PROFILE

_LOGGER = logging.getLogger(__name__)

# Tuya product category codes that are lights; everything else defaults to a switch.
_LIGHT_CATEGORIES = frozenset({"dj", "dd", "xdd", "fwd", "dc", "tgq", "tyndj"})
_CCT_STATUS_CODES = frozenset({"temp_value", "temp_value_v2"})
_TOKEN_KEYS = ("t", "uid", "expire_time", "access_token", "refresh_token")


@dataclass(frozen=True)
class CloudLogin:
    """Result of a successful scan. ``info`` holds tokens: keep it in memory only."""

    user_code: str
    info: dict[str, Any]


@dataclass(frozen=True)
class CloudDevice:
    device_id: str
    name: str
    local_key: str
    category: str
    product_name: str
    profile: str


@dataclass(frozen=True)
class CloudError:
    """A failed call. ``msg`` and ``code`` come from Tuya's response, never from tokens."""

    msg: str = "Unknown error"
    code: str = "0"


class _NoopTokenListener(SharingTokenListener):
    def update_token(self, token_info: dict[str, Any]) -> None:
        """Refreshed tokens are deliberately discarded: nothing is persisted."""


def suggest_profile(category: str, status_codes: set[str]) -> str:
    """Pick the closest built-in profile from the cloud product category and status codes."""
    if category in _LIGHT_CATEGORIES:
        return "light_cct" if _CCT_STATUS_CODES & status_codes else "light_dimmer"
    return DEFAULT_PROFILE


def _error(response: Any) -> CloudError:
    if isinstance(response, dict):
        return CloudError(str(response.get("msg", "Unknown error")), str(response.get("code", "0")))
    return CloudError()


def request_qr(control: LoginControl, user_code: str) -> tuple[str | None, CloudError | None]:
    """Ask Tuya for a login token to render as a QR code."""
    try:
        response = control.qr_code(TUYA_CLIENT_ID, TUYA_SCHEMA, user_code)
    except (requests.RequestException, ValueError) as err:
        _LOGGER.debug("QR request failed: %s", type(err).__name__)
        return None, CloudError("Could not reach the Tuya cloud")
    if response.get("success"):
        return str(response["result"]["qrcode"]), None
    return None, _error(response)


def poll_login(control: LoginControl, qr_token: str, user_code: str) -> tuple[CloudLogin | None, CloudError | None]:
    """Check whether the user has scanned the code yet."""
    try:
        ok, info = control.login_result(qr_token, TUYA_CLIENT_ID, user_code)
    except (requests.RequestException, ValueError) as err:
        _LOGGER.debug("login poll failed: %s", type(err).__name__)
        return None, CloudError("Could not reach the Tuya cloud")
    if not ok:
        return None, _error(info)
    return CloudLogin(user_code, info), None


def fetch_devices(login: CloudLogin) -> list[CloudDevice]:
    """List the account's devices, then expire the session token. Raises ``requests`` errors."""
    info = login.info
    manager = Manager(
        TUYA_CLIENT_ID,
        login.user_code,
        info["terminal_id"],
        info["endpoint"],
        {k: info[k] for k in _TOKEN_KEYS},
        _NoopTokenListener(),
    )
    try:
        manager.update_device_cache()
        return [
            CloudDevice(
                device_id=d.id,
                name=d.name,
                local_key=d.local_key,
                category=d.category,
                product_name=d.product_name,
                profile=suggest_profile(d.category, set(d.status)),
            )
            for d in manager.device_map.values()
            if d.local_key and not d.sub
        ]
    finally:
        try:
            manager.user_repository.unload(info["terminal_id"])
        except Exception as err:  # noqa: BLE001 - best effort; the token expires on its own
            _LOGGER.debug("could not expire the session: %s", type(err).__name__)
