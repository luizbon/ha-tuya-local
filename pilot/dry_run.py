"""Pilot dry run: exercise the Tuya local client against 2 in-process mock devices (v3.3, v3.4).

Binds to 127.0.0.1 only and never touches Home Assistant or real devices.
Run from the repo root:  python -m pilot.dry_run
"""

import asyncio
import sys

from custom_components.tuya_local.client import TuyaLocalClient
from tests.fake_device import FakeDevice

KEY = "0123456789abcdef"


async def pilot(version: str) -> bool:
    dev = FakeDevice(KEY, version, {"1": False, "2": 100})
    await dev.start()
    client = TuyaLocalClient("127.0.0.1", f"mock-{version}", KEY, version, port=dev.port, timeout=2)
    try:
        await client.connect()
        before = await client.status()
        await client.set_dps({"1": True})
        after = await client.status()
        await client.heartbeat()
        ok = before == {"1": False, "2": 100} and after["1"] is True
        print(f"[{'PASS' if ok else 'FAIL'}] mock device v{version}: {before} -> {after}")
        return ok
    finally:
        await client.close()
        await dev.stop()


async def main() -> int:
    results = [await pilot(v) for v in ("3.3", "3.4")]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
