"""Plan a bulk import: which of the account's devices can be added, and what is still missing."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from . import protocol as p
from .cloud import CloudDevice
from .const import (
    CONF_DATAPOINTS,
    CONF_DEVICE_ID,
    CONF_LOCAL_KEY,
    CONF_PROFILE,
    CONF_PROTOCOL_VERSION,
    DEFAULT_VERSION,
)
from .detect import Detection, Unsupported
from .discovery import DiscoveredDevice


NOT_SEEN_TEXT = (
    "in your account but not heard on the LAN (off at the wall, on another network or VLAN, or UDP broadcasts "
    "blocked): you will be asked for its IP address"
)


class Status(StrEnum):
    READY = "ready"  # supported and seen on the LAN: nothing to fix
    NEEDS_IP = "needs_ip"  # supported, but not heard on the LAN: the user types its address
    ADDED = "added"
    UNSUPPORTED = "unsupported"
    LAN_ONLY = "lan_only"  # heard on the LAN but not in the account: we have no local key for it


@dataclass(frozen=True)
class ImportItem:
    device_id: str
    name: str
    status: Status
    device: CloudDevice | None = None  # None for LAN-only devices
    host: str = ""
    version: str = DEFAULT_VERSION
    reason: str = ""  # why it is not selectable, or a caveat for a selectable one

    @property
    def selectable(self) -> bool:
        return self.status in (Status.READY, Status.NEEDS_IP)

    @property
    def label(self) -> str:
        detail = {
            Status.READY: f"ready, {self.host}, protocol {self.version}",
            Status.NEEDS_IP: NOT_SEEN_TEXT,
            Status.LAN_ONLY: f"seen on the LAN at {self.host}, but not in this account",
            Status.ADDED: "already added",
            Status.UNSUPPORTED: "unsupported",
        }[self.status]
        if self.reason:
            detail += f": {self.reason}" if self.status in (Status.UNSUPPORTED, Status.LAN_ONLY) else f"; {self.reason}"
        product = f" ({self.device.product_name})" if self.device else ""
        return f"{self.name}{product}: {detail}"


def plan_import(devices: list[CloudDevice], seen: dict[str, DiscoveredDevice], configured: set[str | None]) -> list[ImportItem]:
    """Merge the account's devices with what UDP discovery heard, by device ID."""
    items = [_plan_one(d, seen.get(d.device_id), d.device_id in configured) for d in devices]
    known = {d.device_id for d in devices} | {c for c in configured if c}
    items += [
        ImportItem(h.device_id, h.device_id, Status.LAN_ONLY, host=h.host, version=h.version, reason="use manual entry with its local key")
        for h in seen.values()
        if h.device_id not in known
    ]
    return items


def _plan_one(dev: CloudDevice, heard: DiscoveredDevice | None, configured: bool) -> ImportItem:
    base = {"device_id": dev.device_id, "name": dev.name, "device": dev}
    if configured:
        return ImportItem(status=Status.ADDED, **base)
    result = dev.result
    if isinstance(result, Unsupported):
        return ImportItem(status=Status.UNSUPPORTED, reason=result.text, **base)
    caveat = "; ".join(x for x in (result.note, "datapoints guessed (cloud gave none)" if result.guessed else "") if x)
    if heard is None:
        return ImportItem(status=Status.NEEDS_IP, reason=caveat, **base)
    if heard.version not in p.SUPPORTED_VERSIONS:
        return ImportItem(status=Status.UNSUPPORTED, reason=f"protocol {heard.version} is not supported (3.3, 3.4 and 3.5 are)", **base)
    return ImportItem(status=Status.READY, host=heard.host, version=heard.version, reason=caveat, **base)


def entry_payload(item: ImportItem, host: str, version: str, name: str | None = None) -> dict[str, Any]:
    """Everything a created entry needs. Holds the local key: never log or show it."""
    assert item.device is not None and isinstance(item.device.result, Detection)
    result = item.device.result
    data: dict[str, Any] = {
        "name": name or item.name,
        "host": host,
        CONF_DEVICE_ID: item.device_id,
        CONF_LOCAL_KEY: item.device.local_key,
        CONF_PROTOCOL_VERSION: version,
        CONF_PROFILE: result.profile,
    }
    if result.datapoints:
        data[CONF_DATAPOINTS] = result.datapoints
    return data
