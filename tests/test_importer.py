from custom_components.tuya_lan.cloud import CloudDevice
from custom_components.tuya_lan.detect import Detection, Unsupported
from custom_components.tuya_lan.discovery import DiscoveredDevice
from custom_components.tuya_lan.importer import Status, entry_payload, plan_import

KEY = "0123456789abcdef"


def dev(i, result, name=None):
    return CloudDevice(i, name or i, KEY, "cz", "Product", result)


OK = Detection("switch", {"switch": "1"})


def plan(devices, seen=(), configured=()):
    return {i.device_id: i for i in plan_import(devices, {d.device_id: d for d in seen}, set(configured))}


def test_every_status_is_reported_with_its_reason():
    items = plan(
        [dev("ready", OK), dev("missed", OK), dev("added", OK), dev("lock", Unsupported("lock")), dev("v35", OK)],
        seen=[
            DiscoveredDevice("ready", "10.0.0.1", "3.4"),
            DiscoveredDevice("added", "10.0.0.3", "3.3"),
            DiscoveredDevice("v35", "10.0.0.5", "3.5"),
            DiscoveredDevice("stranger", "10.0.0.9", "3.3"),
        ],
        configured={"added"},
    )
    assert {k: v.status for k, v in items.items()} == {
        "ready": Status.READY, "missed": Status.NEEDS_IP, "added": Status.ADDED,
        "lock": Status.UNSUPPORTED, "v35": Status.READY, "stranger": Status.LAN_ONLY,
    }
    assert (items["ready"].host, items["ready"].version) == ("10.0.0.1", "3.4")
    assert "locks" in items["lock"].reason
    assert (items["v35"].host, items["v35"].version) == ("10.0.0.5", "3.5")
    assert items["stranger"].host == "10.0.0.9" and "not in this account" in items["stranger"].label
    assert "not heard on the LAN" in items["missed"].label and "already added" in items["added"].label
    selectable = {k for k, v in items.items() if v.selectable}
    assert selectable == {"ready", "missed", "v35"}


def test_lan_device_that_is_already_added_is_not_listed_as_a_stranger():
    items = plan([], seen=[DiscoveredDevice("x", "10.0.0.2", "3.3")], configured={"x"})
    assert items == {}


def test_caveats_show_in_the_label_of_selectable_devices():
    d = dev("g", Detection("light_cct", {}, guessed=True, note="multi-gang: only the first switch is imported"))
    item = plan([d], seen=[DiscoveredDevice("g", "10.0.0.1", "3.3")])["g"]
    assert item.status is Status.READY and "guessed" in item.label and "multi-gang" in item.label


def test_entry_payload_carries_datapoints_only_when_detected():
    item = plan([dev("a", OK), dev("b", Detection("switch", {}, guessed=True))], seen=[])
    a = entry_payload(item["a"], "10.0.0.1", "3.3")
    assert a == {"name": "a", "host": "10.0.0.1", "device_id": "a", "local_key": KEY,
                 "protocol_version": "3.3", "profile": "switch", "datapoints": {"switch": "1"}}
    assert "datapoints" not in entry_payload(item["b"], "10.0.0.1", "3.3", name="Renamed")
    assert entry_payload(item["b"], "h", "3.3", name="Renamed")["name"] == "Renamed"


def test_a_protocol_the_integration_cannot_speak_is_unsupported_with_the_reason():
    items = plan([dev("old", OK)], seen=[DiscoveredDevice("old", "10.0.0.7", "3.1")])
    assert items["old"].status is Status.UNSUPPORTED
    assert "protocol 3.1 is not supported" in items["old"].reason and "3.5" in items["old"].reason


def test_a_charger_is_importable_and_its_entities_travel_in_the_entry_data():
    from custom_components.tuya_lan.detect import Detection
    from custom_components.tuya_lan.importer import entry_payload

    entity = {"platform": "select", "dp": "4", "code": "charging_operation", "options": ["OpenCharging", "CloseCharging"]}
    charger = dev("ev", Detection("generic", {"entities": [entity]}, note="EV charger: nothing is switched automatically"))
    item = plan([charger], seen=[DiscoveredDevice("ev", "10.0.0.4", "3.5")])["ev"]
    assert item.status is Status.READY and "nothing is switched automatically" in item.label
    payload = entry_payload(item, item.host, item.version)
    assert payload["profile"] == "generic" and payload["protocol_version"] == "3.5"
    assert payload["datapoints"] == {"entities": [entity]}
