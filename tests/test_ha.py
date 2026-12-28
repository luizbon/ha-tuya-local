"""Config flow and entity tests against Home Assistant with a fake device on localhost."""

from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tuya_lan import protocol as p
from custom_components.tuya_lan import _Watch
from custom_components.tuya_lan.const import DOMAIN
from custom_components.tuya_lan.discovery import DiscoveredDevice

from .fake_device import FakeDevice

KEY = "0123456789abcdef"


@pytest.fixture
async def device():
    d = FakeDevice(KEY, "3.3", {"1": False})
    await d.start()
    yield d
    await d.stop()


def entry_data(device, profile="switch"):
    return {"host": "127.0.0.1", "port": device.port, "device_id": "dev1", "local_key": KEY,
            "protocol_version": device.version, "profile": profile}


async def setup_entry(hass, device, profile, options=None):
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data(device, profile), unique_id="dev1", title="Lamp", options=options or {})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


# -- config flow ---------------------------------------------------------


async def _to_manual(hass):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert r["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "manual"})


def form_input(**over):
    base = {"name": "Lamp", "host": "127.0.0.1", "device_id": "dev1", "local_key": KEY,
            "protocol_version": "3.3", "profile": "switch"}
    return {**base, **over}


async def test_manual_flow_creates_entry(hass: HomeAssistant, device):
    r = await _to_manual(hass)
    assert r["type"] is FlowResultType.FORM
    with patch("custom_components.tuya_lan.config_flow.DEFAULT_PORT", device.port), \
         patch("custom_components.tuya_lan.config_flow.validate_connection.__defaults__", (device.port,)), \
         patch("custom_components.tuya_lan.async_setup_entry", return_value=True):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], form_input())
    assert r["type"] is FlowResultType.CREATE_ENTRY
    assert r["title"] == "Lamp"
    assert r["data"]["device_id"] == "dev1" and r["data"]["local_key"] == KEY
    assert "name" not in r["data"]


@pytest.mark.parametrize(
    ("exc", "error"),
    [(p.TuyaConnectionError("x"), "cannot_connect"), (p.TuyaAuthError("x"), "invalid_auth")],
)
async def test_manual_flow_errors_then_recovers(hass, exc, error):
    r = await _to_manual(hass)
    with patch("custom_components.tuya_lan.config_flow.validate_connection", side_effect=exc):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], form_input())
    assert r["type"] is FlowResultType.FORM and r["errors"] == {"base": error}
    with patch("custom_components.tuya_lan.config_flow.validate_connection"), \
         patch("custom_components.tuya_lan.async_setup_entry", return_value=True):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], form_input())
    assert r["type"] is FlowResultType.CREATE_ENTRY


async def test_auto_protocol_finds_the_version_the_device_speaks(hass):
    d = FakeDevice(KEY, "3.5", {"1": False})
    await d.start()
    try:
        r = await _to_manual(hass)
        with patch("custom_components.tuya_lan.config_flow.validate_connection.__defaults__", (d.port,)), \
             patch("custom_components.tuya_lan.async_setup_entry", return_value=True):
            r = await hass.config_entries.flow.async_configure(r["flow_id"], form_input(protocol_version="auto"))
    finally:
        await d.stop()
    assert r["type"] is FlowResultType.CREATE_ENTRY and r["data"]["protocol_version"] == "3.5"


async def test_check_connection_auto_tries_newest_first_and_stops_when_unreachable():
    from custom_components.tuya_lan.config_flow import check_connection

    tried = []

    async def fake(host, dev, key, version):
        tried.append(version)
        if version != "3.3":
            raise p.TuyaProtocolError("not this one")

    with patch("custom_components.tuya_lan.config_flow.validate_connection", fake):
        assert await check_connection("h", "d", KEY, "auto") == "3.3"
        assert tried == ["3.5", "3.4", "3.3"]
    tried.clear()
    with patch("custom_components.tuya_lan.config_flow.validate_connection", fake), pytest.raises(p.TuyaProtocolError):
        await check_connection("h", "d", KEY, "3.4")  # a version chosen by hand is tried alone
    assert tried == ["3.4"]
    tried.clear()

    async def unreachable(host, dev, key, version):
        tried.append(version)
        raise p.TuyaUnreachable("no route")

    with patch("custom_components.tuya_lan.config_flow.validate_connection", unreachable), pytest.raises(p.TuyaUnreachable):
        await check_connection("h", "d", KEY, "auto")
    assert tried == ["3.5"]

    async def wrong_key(host, dev, key, version):
        raise p.TuyaAuthError("key") if version == "3.4" else p.TuyaProtocolError("junk")

    with patch("custom_components.tuya_lan.config_flow.validate_connection", wrong_key), pytest.raises(p.TuyaAuthError):
        await check_connection("h", "d", KEY, "auto")


async def test_bad_key_length(hass):
    r = await _to_manual(hass)
    r = await hass.config_entries.flow.async_configure(r["flow_id"], form_input(local_key="short"))
    assert r["errors"] == {"local_key": "invalid_local_key"}


async def test_duplicate_device_aborts(hass):
    MockConfigEntry(domain=DOMAIN, unique_id="dev1", data={}).add_to_hass(hass)
    r = await _to_manual(hass)
    r = await hass.config_entries.flow.async_configure(r["flow_id"], form_input())
    assert r["type"] is FlowResultType.ABORT and r["reason"] == "already_configured"


async def test_discover_prefills_manual_step(hass):
    found = {"dev9": DiscoveredDevice("dev9", "10.0.0.9", "3.4")}
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch("custom_components.tuya_lan.config_flow.async_discover", return_value=found):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "discover"})
        assert r["step_id"] == "discover"
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"device_id": "dev9"})
    assert r["step_id"] == "manual"
    keys = {str(k): k.default() for k in r["data_schema"].schema if hasattr(k, "default")}
    assert keys["host"] == "10.0.0.9" and keys["protocol_version"] == "3.4" and keys["device_id"] == "dev9"


async def test_discover_nothing_falls_back_to_manual(hass):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch("custom_components.tuya_lan.config_flow.async_discover", return_value={}):
        r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "discover"})
    assert r["step_id"] == "manual" and r["errors"] == {"base": "no_devices_found"}


# -- entities ------------------------------------------------------------


async def test_switch_state_transitions(hass, device):
    await setup_entry(hass, device, "switch", {"connection": "persistent"})  # pushes need a held connection
    assert hass.states.get("switch.lamp").state == STATE_OFF
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.lamp"}, blocking=True)
    assert device.dps["1"] is True
    assert hass.states.get("switch.lamp").state == STATE_ON
    device.push({"1": False})  # physical button press
    await hass.async_block_till_done()
    await _wait_state(hass, "switch.lamp", STATE_OFF)


async def _wait_state(hass, entity, state):
    import asyncio
    for _ in range(50):
        await hass.async_block_till_done()
        if hass.states.get(entity).state == state:
            return
        await asyncio.sleep(0.02)
    assert hass.states.get(entity).state == state


async def test_light_brightness_and_color_temp(hass, device):
    device.dps = {"20": False, "22": 10, "23": 0}
    await setup_entry(hass, device, "light_cct")
    assert hass.states.get("light.lamp").state == STATE_OFF
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": "light.lamp", "brightness": 255, "color_temp_kelvin": 6500}, blocking=True
    )
    assert device.dps == {"20": True, "22": 1000, "23": 1000}
    s = hass.states.get("light.lamp")
    assert s.state == STATE_ON and s.attributes["brightness"] == 255 and s.attributes["color_temp_kelvin"] == 6500
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.lamp", "brightness": 128}, blocking=True)
    assert 500 <= device.dps["22"] <= 510
    await hass.services.async_call("light", "turn_off", {"entity_id": "light.lamp"}, blocking=True)
    assert device.dps["20"] is False


async def test_dimmer_light_has_brightness_only(hass, device):
    device.dps = {"1": True, "2": 505}
    await setup_entry(hass, device, "light_dimmer")
    s = hass.states.get("light.lamp")
    assert s.attributes["supported_color_modes"] == ["brightness"]
    assert 126 <= s.attributes["brightness"] <= 130


async def test_entity_unavailable_when_device_unreachable(hass, device):
    entry = await setup_entry(hass, device, "switch")
    device.silent = True
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("switch.lamp").state == STATE_UNAVAILABLE
    device.silent = False
    entry.runtime_data.client._retry.reset()  # the client rightly waits after a timeout; skip the wait here
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("switch.lamp").state == STATE_OFF
    assert await hass.config_entries.async_unload(entry.entry_id)


# -- datapoints detected from the cloud ------------------------------------


async def test_entry_with_detected_datapoints_uses_them(hass, device):
    device.dps = {"7": False, "8": 10}
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="dev1",
        title="Lamp",
        data={**entry_data(device, "light_dimmer"), "datapoints": {"power": "7", "brightness": "8", "brightness_range": [1, 255]}},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.lamp", "brightness": 255}, blocking=True)
    assert device.dps == {"7": True, "8": 255}


async def test_switch_entry_with_detected_datapoint(hass, device):
    device.dps = {"3": False}
    entry = MockConfigEntry(domain=DOMAIN, unique_id="dev1", title="Lamp",
                            data={**entry_data(device, "switch"), "datapoints": {"switch": "3"}})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.lamp"}, blocking=True)
    assert device.dps["3"] is True


async def test_watcher_is_shared_and_stopped_with_the_last_entry(hass, device):
    from unittest.mock import patch

    started, stopped = [], []

    class Watcher:
        def __init__(self, on_device, **kwargs):
            self.on_device = on_device

        async def async_start(self):
            started.append(self)

        def stop(self):
            stopped.append(self)

    with patch("custom_components.tuya_lan.DiscoveryWatcher", Watcher):
        one = await setup_entry(hass, device, "switch")
        two = MockConfigEntry(domain=DOMAIN, data={**entry_data(device), "device_id": "dev2"}, unique_id="dev2", title="B")
        two.add_to_hass(hass)
        assert await hass.config_entries.async_setup(two.entry_id)
        await hass.async_block_till_done()
        assert len(started) == 1
        from custom_components.tuya_lan.discovery import DiscoveredDevice

        with patch.object(hass.config_entries, "async_schedule_reload") as reload:
            started[0].on_device(DiscoveredDevice("dev1", "10.1.1.1", "3.3"))  # heard elsewhere, but it still answers here
            assert one.data["host"] == "127.0.0.1"
            device.silent = True
            one.runtime_data.client.timeout = 0.2
            await one.runtime_data.async_refresh()
            started[0].on_device(DiscoveredDevice("dev1", "10.1.1.1", "3.3"))  # now it has really gone quiet
        assert one.data["host"] == "10.1.1.1"
        reload.assert_called_once_with(one.entry_id)
        assert await hass.config_entries.async_unload(one.entry_id)
        assert not stopped
        assert await hass.config_entries.async_unload(two.entry_id)
        assert stopped == started


# -- a device that moved: search the network when its last known IP stops answering --


class _Locator:
    def __init__(self, found):
        self.found, self.scans = found, 0

    async def async_scan(self):
        self.scans += 1
        return self.found


async def _entry_with_locator(hass, device, locator, clock):
    from custom_components.tuya_lan.coordinator import TuyaLocalCoordinator

    entry = MockConfigEntry(domain=DOMAIN, data=entry_data(device), unique_id="dev1", title="Lamp")
    entry.add_to_hass(hass)
    hass.data[DOMAIN] = _Watch(None, set(), locator)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = entry.runtime_data
    coord._clock = clock
    coord.client.timeout = 0.2
    return entry, coord


async def test_a_dropped_device_is_searched_for_and_the_entry_follows_it(hass, device):
    locator = _Locator({"dev1": DiscoveredDevice("dev1", "192.168.1.77", "3.3"), "other": DiscoveredDevice("other", "192.168.1.9", "3.3")})
    entry, coord = await _entry_with_locator(hass, device, locator, lambda: 1000.0)
    assert locator.scans == 0  # healthy: never scans
    device.silent = True
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await coord.async_refresh()
        await hass.async_block_till_done()
    assert locator.scans == 1
    assert entry.data["host"] == "192.168.1.77"
    reload.assert_called_once_with(entry.entry_id)


async def test_a_device_not_found_keeps_its_ip_and_the_search_backs_off(hass, device):
    locator = _Locator({"other": DiscoveredDevice("other", "192.168.1.9", "3.3")})
    now = [1000.0]
    entry, coord = await _entry_with_locator(hass, device, locator, lambda: now[0])
    device.silent = True
    for _ in range(3):
        await coord.async_refresh()
    assert locator.scans == 1  # the next two refreshes are inside the wait
    assert entry.data["host"] == "127.0.0.1"
    now[0] += 31
    await coord.async_refresh()
    assert locator.scans == 2
    now[0] += 31
    await coord.async_refresh()
    assert locator.scans == 2  # the wait doubled
    now[0] += 40
    await coord.async_refresh()
    assert locator.scans == 3


async def test_recovery_resets_the_backoff(hass, device):
    locator = _Locator({})
    now = [1000.0]
    entry, coord = await _entry_with_locator(hass, device, locator, lambda: now[0])
    device.silent = True
    await coord.async_refresh()
    device.silent = False
    coord.client._retry.reset()  # the client's own wait after a timeout is tested in test_client
    await coord.async_refresh()
    assert coord.last_update_success
    device.silent = True
    await coord.async_refresh()
    assert locator.scans == 2  # no wait left over from the earlier outage


async def test_a_device_that_reports_its_current_ip_is_not_moved(hass, device):
    locator = _Locator({"dev1": DiscoveredDevice("dev1", "127.0.0.1", "3.3")})
    entry, coord = await _entry_with_locator(hass, device, locator, lambda: 1000.0)
    device.silent = True
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await coord.async_refresh()
    assert entry.data["host"] == "127.0.0.1"
    reload.assert_not_called()


async def test_a_healthy_device_is_never_scanned_for_or_moved(hass, device):
    locator = _Locator({"dev1": DiscoveredDevice("dev1", "192.168.1.77", "3.3")})
    entry, coord = await _entry_with_locator(hass, device, locator, lambda: 1000.0)
    await coord.async_refresh()
    assert locator.scans == 0 and coord.healthy
    assert entry.data["host"] == "127.0.0.1"


async def test_an_ip_taken_over_by_another_device_triggers_the_search(hass, device):
    stranger = FakeDevice("fedcba9876543210", "3.3", {"1": True})  # answers, but with another key: not our device
    await stranger.start()
    try:
        locator = _Locator({"dev1": DiscoveredDevice("dev1", "192.168.1.77", "3.3")})
        entry, coord = await _entry_with_locator(hass, device, locator, lambda: 1000.0)
        await coord.client.close()
        coord.client.port = stranger.port  # the old IP now belongs to somebody else
        await coord.async_refresh()
        assert not coord.healthy and locator.scans == 1
        assert entry.data["host"] == "192.168.1.77"
    finally:
        await stranger.stop()
