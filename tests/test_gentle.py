"""Gentle behaviour at the Home Assistant level: connection mode, poll interval, return code 1, activity."""

import logging

import pytest
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tuya_lan import protocol as p
from custom_components.tuya_lan.const import DOMAIN
from custom_components.tuya_lan.diagnostics import async_get_config_entry_diagnostics as entry_diagnostics

from .fake_device import FakeDevice

KEY = "0123456789abcdef"


@pytest.fixture
async def device():
    d = FakeDevice(KEY, "3.3", {"1": False})
    await d.start()
    yield d
    await d.stop()


async def setup(hass, device, options=None):
    data = {"host": "127.0.0.1", "port": device.port, "device_id": "dev1", "local_key": KEY,
            "protocol_version": "3.3", "profile": "switch"}
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id="dev1", title="Lamp", options=options or {})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_default_is_on_demand_no_connection_is_held_between_polls(hass, device):
    entry = await setup(hass, device)
    coord = entry.runtime_data
    assert not coord.client.persistent and not coord.client.connected
    assert not any(cmd == p.HEART_BEAT for cmd, _ in device.received)
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.lamp"}, blocking=True)
    assert device.dps["1"] is True and not coord.client.connected


async def test_persistent_option_holds_one_connection(hass, device):
    entry = await setup(hass, device, {"connection": "persistent", "heartbeat_interval": 5})
    assert entry.runtime_data.client.persistent and entry.runtime_data.client.connected
    assert entry.runtime_data.client.heartbeat_interval == 5


async def test_poll_interval_comes_from_the_options(hass, device):
    entry = await setup(hass, device, {"scan_interval": 120})
    assert entry.runtime_data.update_interval.total_seconds() == 120


async def test_a_device_answering_return_code_1_stays_connected_and_is_not_searched_for(hass, device):
    entry = await setup(hass, device, {"connection": "persistent"})
    coord = entry.runtime_data

    class Locator:
        scans = 0

        async def async_scan(self):
            self.scans += 1
            return {}

    coord._locator = Locator()
    device.retcode = 1
    await coord.async_refresh()
    assert not coord.last_update_success
    with pytest.raises(UpdateFailed, match="error code 1"):
        await coord.async_set_dps({"1": True})
    assert coord.client.connected and coord._locator.scans == 0
    device.retcode = 0
    await coord.async_refresh()
    assert coord.last_update_success and coord.client.stats.connects == 1


async def test_activity_shows_whether_an_unused_entry_polls(hass, device):
    entry = await setup(hass, device)
    coord = entry.runtime_data
    await coord.async_refresh()
    await coord.async_refresh()
    a = coord.activity()
    assert a["polls"] == 3 and a["commands_from_home_assistant"] == 0 and a["polling_while_unused"] is True
    assert a["connection"] == "on_demand" and a["connects"] == 3
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.lamp"}, blocking=True)
    a = coord.activity()
    assert a["commands_from_home_assistant"] == 1 and a["polling_while_unused"] is False
    assert a["seconds_since_last_command"] == 0


async def test_diagnostics_have_activity_and_no_key_host_or_datapoints(hass, device):
    entry = await setup(hass, device, {"log_traffic": True})
    out = await entry_diagnostics(hass, entry)
    assert out["activity"]["polls"] == 1 and out["options"] == {"log_traffic": True}
    text = str(out)
    assert KEY not in text and "127.0.0.1" not in text and "dev1" not in text


async def test_log_traffic_option_logs_at_info_without_data(hass, device, caplog):
    with caplog.at_level(logging.INFO, logger="custom_components.tuya_lan.client"):
        await setup(hass, device, {"log_traffic": True})
    assert "cmd=" in caplog.text and "seq=" in caplog.text
    assert KEY not in caplog.text and "dps" not in caplog.text
