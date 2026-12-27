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
SCAN_INTERVAL_SECONDS = 30

# Smart Life / Tuya Smart QR login. These are the values Home Assistant's own Tuya integration
# sends; the "HA_..." client id is registered to Home Assistant, not to this project (see README).
CONF_USER_CODE = "user_code"
TUYA_CLIENT_ID = "HA_3y9q4ak7g4ephrvke"
TUYA_SCHEMA = "haauthorize"
