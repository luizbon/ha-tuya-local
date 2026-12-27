# Tuya LAN

A Home Assistant custom integration (HACS) that controls Tuya devices **directly over your LAN**. Home Assistant talks to the device on TCP port 6668. Nothing is sent to the Tuya cloud while it runs.

> Status: early (0.1.0). Switches and lights (on/off, brightness, color temperature). Tested against a simulated device and cross-checked against the `tinytuya` codec; not yet validated on real hardware.

## How it works

| | Tuya Cloud integration | Tuya LAN (this) |
|---|---|---|
| Path | HA → internet → Tuya → internet → device | HA → LAN → device |
| Works offline | No | Yes |
| Latency | Hundreds of ms to seconds | Tens of ms |
| Needs | Tuya account link | Device ID, IP and local key (or a Smart Life QR scan) |

Under the hood (`custom_components/tuya_lan/`):

- `protocol.py`: pure frame codec. Tuya protocol **v3.3** (CRC32, AES-128-ECB) and **v3.4** (HMAC-SHA256, per-connection session key negotiated from two nonces).
- `client.py`: asyncio TCP client for port 6668. It sends heartbeats, queries and commands datapoints (DPS), and receives pushed status updates.
- `coordinator.py`: a `DataUpdateCoordinator`. It polls every 30 s, reconnects on the next refresh after a drop, and marks entities unavailable while the device is unreachable.
- `profiles.py`: maps a device's DPS onto Home Assistant features (see below).
- `config_flow.py` / `discovery.py`: UDP broadcast discovery and manual setup.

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
   - **on the cloud, not seen on the LAN**: tickable; you are asked for its IP address;
   - **seen on the LAN but not in this account**, **unsupported** (locks, chargers, sensors, battery devices, sub-devices, devices without datapoints for a switch or light, protocol 3.5) and **already added**: shown with the reason, not offered.
   Tick **Rescan the network** and submit to listen again without a new QR scan.
4. **All chosen devices are imported in one go**, each as its own entry. A device that cannot be reached or rejects its key is reported and does not block the others. If you pick a single device you get the confirmation form (name, IP, protocol, type) instead.

The device type (switch, dimmable light, tunable white light) and the datapoint numbers are taken from the cloud metadata, so a light that uses non-default datapoint IDs works without changes; you only fix what could not be detected (usually an IP address).

*What is remembered.* The login token is used once to read the device list and is then expired; it is never saved or logged. The device list (names, types and **local keys**) is kept **in memory only** after a scan, so the next import skips the QR step. It lasts until Home Assistant restarts or you tick **Forget the Smart Life device list** in the list step; there is no timer. Nothing is written to disk except the config entries you create, which hold device ID, local key, host, protocol version, device type and detected datapoints.

*Following IP changes.* While any entry is loaded the integration listens for the devices' UDP broadcasts. If an added device is heard on a different IP, its stored host is updated and the entry reloads. Importing also refreshes the host of added devices that moved.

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
- **Enter details manually**: host / IP, device ID, local key, protocol version (`3.3` or `3.4`) and device type.

The flow connects and queries the device before saving, so a wrong IP, key or version is reported immediately. Give the device a DHCP reservation so its IP does not change.

### Device types (profiles)

| Profile | Entity | DPS |
|---|---|---|
| `switch` | switch | 1 = on/off |
| `light_dimmer` | light | 1 = on/off, 2 = brightness (10-1000) |
| `light_cct` | light | 20 = on/off, 22 = brightness (10-1000), 23 = color temp (0 warm - 1000 cool, 2700-6500 K) |

More devices need only a new `DeviceProfile` entry in `profiles.py`.

## Development

```
pip install -r requirements_test.txt
pytest
```

Tests run a fake device that speaks v3.3 and v3.4 over a localhost TCP socket. No real device or Home Assistant instance is touched.

## Limitations

- Protocol 3.5 (GCM) devices are not supported yet.
- One entity per config entry; no color (HS) lights, sensors or multi-gang switches yet.
- Brand assets must be added to [home-assistant/brands](https://github.com/home-assistant/brands) before HACS default-store listing.

## License

MIT
