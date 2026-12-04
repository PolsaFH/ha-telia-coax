"""Constants for the Telia coax router integration."""

DOMAIN = "telia_coax"

DEFAULT_HOST = "192.168.0.1"

UPDATE_INTERVAL_SECONDS = 30
REQUEST_TIMEOUT_SECONDS = 15

# A device tracker stays "home" for this long after the router last listed
# the client as active, so a phone that briefly sleeps its Wi-Fi radio does
# not flap to "away" (6 missed 30 s polls).
CONSIDER_HOME_SECONDS = 180

# A "since" timestamp (last restart, WAN up since) is only moved when it
# differs by more than this, so polling jitter does not rewrite the state.
TIMESTAMP_TOLERANCE_SECONDS = 60

# The IP interface that faces the internet on this firmware.
WAN_INTERFACE_ALIAS = "IP_DATA"

# Wi-Fi access points are looked up by uid 1..N once, at the first update.
MAX_ACCESS_POINTS = 16
