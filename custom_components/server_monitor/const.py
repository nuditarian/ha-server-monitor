"""Constants for the Server Monitor integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "server_monitor"

# Check types (mirroring PHP Server Monitor's "ping", "service" and "website").
CHECK_PING: Final = "ping"
CHECK_PORT: Final = "port"
CHECK_WEBSITE: Final = "website"
CHECK_TYPES: Final = [CHECK_PING, CHECK_PORT, CHECK_WEBSITE]

# Config entry data keys (identity of the monitored target).
CONF_CHECK_TYPE: Final = "check_type"

# Option keys (tunables, editable via the options flow).
CONF_INTERVAL: Final = "interval"
CONF_TIMEOUT: Final = "timeout"
CONF_WARNING_THRESHOLD: Final = "warning_threshold"
CONF_PING_COUNT: Final = "ping_count"
CONF_METHOD: Final = "method"
CONF_POST_DATA: Final = "post_data"
CONF_STATUS_CODES: Final = "status_codes"
CONF_PATTERN: Final = "pattern"
CONF_PATTERN_ONLINE: Final = "pattern_online"
CONF_REQUEST_HEADERS: Final = "request_headers"
CONF_RESPONSE_HEADER: Final = "response_header"
CONF_FOLLOW_REDIRECTS: Final = "follow_redirects"
CONF_SSL_EXPIRY_DAYS: Final = "ssl_expiry_days"

DEFAULT_INTERVAL: Final = 60
DEFAULT_TIMEOUT: Final = 10
DEFAULT_WARNING_THRESHOLD: Final = 1
DEFAULT_PING_COUNT: Final = 3
DEFAULT_METHOD: Final = "GET"
DEFAULT_STATUS_CODES: Final = "200-399"
DEFAULT_SSL_EXPIRY_DAYS: Final = 14

METHODS: Final = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

# Pattern modes: does a pattern match mean "online" or "offline"?
PATTERN_MATCH_ONLINE: Final = "match_online"
PATTERN_MATCH_OFFLINE: Final = "match_offline"

# Status values exposed by the status sensor.
STATUS_ONLINE: Final = "online"
STATUS_WARNING: Final = "warning"
STATUS_OFFLINE: Final = "offline"
STATUSES: Final = [STATUS_ONLINE, STATUS_WARNING, STATUS_OFFLINE]

STORAGE_VERSION: Final = 1
