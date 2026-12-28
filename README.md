# Tuya LAN

A Home Assistant custom integration (HACS) that controls Tuya devices **directly over your LAN**. Home Assistant talks to the device on TCP port 6668. Nothing is sent to the Tuya cloud while it runs.

> Status: early (0.4.0). Switches, lights (on/off, brightness, color temperature, RGB colour) and EV charger datapoints, over protocol 3.3, 3.4 and 3.5. Tested against simulated devices and cross-checked against `tinytuya` (frames, session keys, discovery, colour encodings); not yet validated on real hardware.

## How it works

| | Tuya Cloud integration | Tuya LAN (this) |
|---|---|---|
| Path | HA → internet → Tuya → internet → device | HA → LAN → device |
| Works offline | No | Yes |
| Latency | Hundreds of ms to seconds | Tens of ms |
| Needs | Tuya account link | Device ID, IP and local key (or a Smart Life QR scan) |

Under the hood (`custom_components/tuya_lan/`):

- `protocol.py`: pure frame codec. Tuya protocol **v3.3** (CRC32, AES-128-ECB), **v3.4** (HMAC-SHA256, per-connection session key negotiated from two nonces) and **v3.5** (`0x6699` frames, AES-128-GCM, session key negotiated the same way).
- `client.py`: asyncio TCP client for port 6668. Connect, request and close are serialized by one lock; failed attempts back off (5 s, doubling to 5 min); it queries and commands datapoints (DPS) and, in persistent mode, sends heartbeats when the connection is idle and receives pushed updates.
- `coordinator.py`: a `DataUpdateCoordinator`. It polls every 30 s (adjustable), reconnects on the next poll after a drop (never at once), and marks entities unavailable while the device is unreachable.
- `profiles.py`: maps a device's DPS onto Home Assistant features (see below).
- `config_flow.py` / `discovery.py`: UDP discovery (including the port 7000 request v3.5 devices answer) and manual setup.

The local key is the only secret and it never leaves your Home Assistant config. A device only accepts **one** local TCP connection at a time, so close the Tuya / Smart Life app's LAN mode and any other local tool while this is connected.

## Installation (HACS)

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/luizbon/ha-tuya-local`, category **Integration**.
2. Install **Tuya LAN** and restart Home Assistant.
3. **Settings → Devices & services → Add integration → Tuya LAN**.

Manual install: copy `custom_components/tuya_lan` into your config's `custom_components` folder.

## Getting the device ID and local key

Each device has a random 16-character local key, issued by Tuya at pairing (re-pairing generates a new one).

**Easiest: import from Smart Life (no Tuya developer account).** In *Add integration → Tuya LAN* choose **Import from Smart Life**:

1. **Scan the QR code.** Enter your **User Code** (Smart Life / Tuya Smart app → *Me* → ⚙ → *Account and Security* → *User Code*), scan the code Home Assistant shows with the app's scanner, then select **Submit**. It is the same login Home Assistant's built-in Tuya integration uses. Skipped if you already scanned (see *What is remembered*).
2. **The network is scanned** (UDP broadcasts) for the devices' IP addresses and protocol versions.
3. **Tick the devices to import.** The list merges your account (name, type, local key, datapoints) with the network by device ID and shows each device's status:
   - **ready**: in your account and seen on the LAN, with IP and protocol pre-filled (pre-ticked);
   - **in your account but not heard on the LAN** (off at the wall, on another network or VLAN, or UDP broadcasts blocked): tickable; you are asked for its IP address, and the protocol version defaults to **auto** (the integration tries 3.5, 3.4, then 3.3 and keeps the one that answers);
   - **seen on the LAN but not in this account**, **unsupported** (locks, sensors, battery devices, sub-devices, devices without datapoints for a switch, light or charger, protocols older than 3.3) and **already added**: shown with the reason, not offered.
   Tick **Rescan the network** and submit to listen again without a new QR scan.
4. **All chosen devices are imported in one go**, each as its own entry. A device that cannot be reached or rejects its key is reported and does not block the others. If you pick a single device you get the confirmation form (name, IP, protocol, type) instead.

The device type (switch, dimmable light, tunable white light, colour light, EV charger) and the datapoint numbers are taken from the cloud metadata, so a light that uses non-default datapoint IDs works without changes; you only fix what could not be detected (usually an IP address).

*What is remembered.* The login token is used once to read the device list and is then expired; it is never saved or logged. The device list (names, types and **local keys**) is kept **in memory only** after a scan, so the next import skips the QR step. It lasts until Home Assistant restarts or you tick **Forget the Smart Life device list** in the list step; there is no timer. Nothing is written to disk except the config entries you create, which hold device ID, local key, host, protocol version, device type and detected datapoints.

*Following IP changes.* While any entry is loaded the integration listens for the devices' UDP broadcasts. If an added device is heard on a different IP, its stored host is updated and the entry reloads. Importing also refreshes the host of added devices that moved.

*Searching when a device stops answering.* If a device does not answer on its last known IP (it moved, the IP was taken over by another device, or it dropped off), the integration actively searches the network: it listens for broadcasts and sends the protocol 3.5 discovery request from each interface, then matches the reply **by device ID only**. The stored IP is updated and the entry reconnects. A device that still answers on its stored IP is never moved, and the announced address must be a plain unicast IPv4 address. Searches back off (30 s, doubling up to 1 h per device, and one search is shared by all offline devices), so a device that is switched off does not cause constant scanning. Keys are never logged. This needs UDP broadcast to reach Home Assistant; across VLANs or in a container without host networking, use a DHCP reservation instead.

- Sub-devices (Zigbee / Bluetooth children) have no LAN endpoint and are not offered.
- Heads up: this uses the Tuya client ID that Home Assistant's own Tuya integration is registered with (`HA_...`; Tuya has no separate client ID for third parties on this login). It is not ours, so Tuya could in principle change or block it. If that happens the manual route below still works.

**Manual alternative:**

1. Pair the device with the Tuya Smart / Smart Life app.
2. Create a free cloud project at [iot.tuya.com](https://iot.tuya.com) and link your app account (*Devices → Link App Account*).
3. Open the project's device list: it shows each **Device ID**. The local key is under *API Explorer → Device Management → Query Device Details* (`local_key`), or run `python -m tinytuya wizard`.

## Relation to `make-all/tuya-local`

This integration uses the Home Assistant domain `tuya_lan` and the folder `custom_components/tuya_lan`, so it installs **beside** the popular [make-all/tuya-local](https://github.com/make-all/tuya-local) (domain `tuya_local`) without clashing. Do not point both at the same device at the same time: a Tuya device accepts only one local connection.

## Configuration

Add the integration and choose:

- **Import from Smart Life**: the multi-device flow above.
- **Add one discovered device**: listens for the device's UDP broadcasts for a few seconds, then asks for the key. It fills in IP, device ID and protocol version.
- **Enter details manually**: host / IP, device ID, local key, protocol version (`auto`, `3.3`, `3.4` or `3.5`) and device type.

The flow connects and queries the device before saving, so a wrong IP, key or version is reported immediately. Give the device a DHCP reservation so its IP does not change.

### Connection options (per device)

Configure the device and choose **Configure**:

- **Connection**: *On demand* (default) connects for each poll or command and hangs up, as TinyTuya does by default. It is gentlest on the device and leaves its single connection slot free for the Tuya app; changes made at the device appear at the next poll. *Persistent* keeps one connection open, with a heartbeat after the configured silence, and receives changes at once.
- **Poll interval** (10-3600 s) and **heartbeat** (5-60 s, persistent only).
- **Log every exchange**: logs each frame's command, sequence number and return code at INFO. Payloads, datapoint values and keys are never logged.

To see whether an entry polls while nothing uses it, download the device's **diagnostics** (device page, three dots): `activity` shows polls, commands sent from Home Assistant, connects and `polling_while_unused`.

A device that answers with a non-zero return code (1 is common) is treated as alive: the connection is kept and no network search starts.

### Device types (profiles)

| Profile | Entity | DPS |
|---|---|---|
| `switch` | switch | 1 = on/off |
| `light_dimmer` | light | 1 = on/off, 2 = brightness (10-1000) |
| `light_cct` | light | 20 = on/off, 22 = brightness (10-1000), 23 = color temp (0 warm - 1000 cool, 2700-6500 K) |
| `light_rgb` | light | as `light_cct`, plus 21 = mode (`white` / `colour`) and 24 = colour (hue + saturation) |
| `generic` | switch, sensor, binary sensor, number, select | one entity per datapoint the cloud lists (EV chargers); only from a Smart Life import |

**Colour temperature range.** The Tuya cloud reports a light's raw colour temperature range (0-1000) but never its Kelvin range, so, like Home Assistant's own Tuya integration, this one assumes **2000-6500 K** and maps the raw value linearly in *mireds* (1,000,000 / K), with raw 0 the warmest. Both integrations therefore give the same Kelvin for the same raw value (checked in the tests against Home Assistant's Tuya conversion). Lights added with 0.2.0 or earlier moved from 2700-6500 K to 2000-6500 K by updating: nothing to re-add or set. If a particular light differs, set its range under **Configure** on its entry (*Settings → Devices & services → Tuya LAN → Configure*); saving reloads that device. Options win over the defaults.

**Colour.** Tuya lights use one of two layouts, and both work: the newer one (DPs 20-24, colour as `hhhhssssvvvv`, values 10-1000) and the older one (DPs 1-5, colour as `rrggbbhhhhssvv`, values 25-255). The cloud import records the colour and mode datapoints. **Lights you already added need no re-import:** at start-up the integration looks at what the device reports (a colour string on the layout's colour datapoint and a mode name on its mode datapoint) and turns colour on. Colour mode appears next to color temperature, so Adaptive Lighting and the colour picker work. In colour mode, brightness is the colour's value; asking for a colour temperature switches the light back to white mode.

**EV chargers (`generic`).** A charger is shown with exactly what its cloud datapoint list supports: writable on/off points become switches, writable enums selects, writable integers numbers (limited to the cloud's min/max, scaled, with units), and read-only points sensors (energy, current and voltage get Home Assistant's device and state classes). Points the cloud lists but a charger never uses (`switch`, `status`) are left out. For example `charging_operation` (OpenCharging / CloseCharging) is a select, `device_state` and `device_consumption` are sensors, and `set10a` is a number from 6 to 10 A. **Nothing starts, stops or limits charging by itself**: every write is a person (or an automation they wrote) choosing an option or value. A write-only select such as `charging_operation` shows what was last chosen, not the charger's real state; use the state sensor for that.

More devices need only a new `DeviceProfile` entry in `profiles.py`.

### Protocol 3.5 and discovery

Protocol 3.5 devices (some newer downlights, the EV charger box) use AES-GCM frames and a GCM session key. They often do not announce themselves on UDP 6666/6667 the way older ones do, so a scan also broadcasts TinyTuya's request to UDP port 7000 from each network interface, and the background listener repeats it once a minute so an added 3.5 device is followed to a new IP. A device that is still not heard is listed as "not heard on the LAN" with the likely reasons; you can add it by IP (protocol `auto`).

### Devices that cannot be added

- **Battery Wi-Fi door locks** sleep between wake-ups and do not keep a LAN connection open; they only call out to the Tuya cloud. There is no LAN endpoint to connect to, so the import lists them as unsupported with that reason, and no lock control is offered.
- Sensors, battery devices and Zigbee/Bluetooth sub-devices are listed with their reason too.

## Development

```
pip install -r requirements_test.txt
pytest
```

Tests run a fake device that speaks v3.3, v3.4 and v3.5 over a localhost TCP socket, and compare frames, session keys, UDP discovery packets and colour strings with the `tinytuya` library (a test-only dependency); a real `tinytuya` client also talks to the fake v3.5 device. No real device or Home Assistant instance is touched.

## Limitations

- One main entity per config entry (generic devices get one per datapoint); no multi-gang switches or scene/music light modes yet.
- Locks are not supported (see above).
- Brand assets must be added to [home-assistant/brands](https://github.com/home-assistant/brands) before HACS default-store listing.

## License

MIT
