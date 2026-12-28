"""Constants for Tuya LAN."""

DOMAIN = "tuya_lan"

CONF_DEVICE_ID = "device_id"
CONF_LOCAL_KEY = "local_key"
CONF_PROTOCOL_VERSION = "protocol_version"
CONF_PROFILE = "profile"
CONF_FORGET = "forget_login"  # form field: drop the cached Smart Life device list
CONF_RESCAN = "rescan"  # form field: listen on the LAN again
CONF_DEVICES = "devices"  # form field: devices ticked in the Smart Life import
CONF_DATAPOINTS = "datapoints"  # optional: datapoint ids detected from the cloud

CONF_MIN_KELVIN = "min_kelvin"  # options: warmest colour temperature a light reaches
CONF_MAX_KELVIN = "max_kelvin"  # options: coolest colour temperature a light reaches

# The Tuya cloud reports a light's raw colour temperature range (0-1000) but never its Kelvin range. Home
# Assistant's own Tuya integration assumes 2000-6500 K for every Tuya light, so this does too: the same
# light then reports the same Kelvin from either integration. Adjustable per device in the entry's options.
DEFAULT_MIN_KELVIN = 2000
DEFAULT_MAX_KELVIN = 6500

DEFAULT_PORT = 6668
DEFAULT_VERSION = "3.3"

# How the integration talks to a device (all adjustable per device in the entry's options).
# TinyTuya, the reference Tuya library, opens a connection per command by default and keeps one only when
# asked; many Tuya devices accept very few local connections, so a held one can also lock out the Tuya app.
# On demand therefore is the default: connect, ask, hang up. Persistent adds push updates and a heartbeat.
CONF_CONNECTION = "connection"
CONNECTION_ON_DEMAND = "on_demand"
CONNECTION_PERSISTENT = "persistent"
DEFAULT_CONNECTION = CONNECTION_ON_DEMAND
CONF_SCAN_INTERVAL = "scan_interval"  # seconds between polls
CONF_HEARTBEAT = "heartbeat_interval"  # seconds of silence before a persistent connection sends a heartbeat
CONF_LOG_TRAFFIC = "log_traffic"  # log every exchange (command, sequence, return code; never payloads) at INFO
SCAN_INTERVAL_SECONDS = 30
DEFAULT_HEARTBEAT_SECONDS = 10
SCAN_INTERVAL_LIMITS = (10, 3600)
HEARTBEAT_LIMITS = (5, 60)

# Smart Life / Tuya Smart QR login. These are the values Home Assistant's own Tuya integration
# sends; the "HA_..." client id is registered to Home Assistant, not to this project (see README).
CONF_USER_CODE = "user_code"
TUYA_CLIENT_ID = "HA_3y9q4ak7g4ephrvke"
TUYA_SCHEMA = "haauthorize"
