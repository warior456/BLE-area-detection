"""Constants for BLE Area Detection."""

DOMAIN = "ble_area_detection"

# Options / config keys
CONF_IRK_DEVICES = "irk_devices"
OPTION_SHOW_SIDEBAR_PANEL = "show_sidebar_panel"
OPTION_POLL_INTERVAL = "poll_interval"
OPTION_WALK_POLL_INTERVAL = "walk_poll_interval"
OPTION_STALE_TIMEOUT = "stale_timeout"
OPTION_SMOOTHING_WINDOW = "smoothing_window"
OPTION_AGGREGATION_MODE = "aggregation_mode"
OPTION_RSSI_FILTER = "rssi_filter"
OPTION_UNKNOWN_THRESHOLD = "unknown_threshold"

# Polling & signal processing defaults
DEFAULT_POLL_INTERVAL_S = 1.0
DEFAULT_WALK_POLL_INTERVAL_S = 0.25
DEFAULT_STALE_TIMEOUT_S = 25.0
DEFAULT_SMOOTHING_WINDOW_S = 3.0
DEFAULT_WALK_SAMPLE_WINDOW_S = 1.0
DEFAULT_AGGREGATION_MODE = "weighted_median"
DEFAULT_RSSI_FILTER_DBM = -90
DEFAULT_RSSI_FLOOR_DBM = -105.0
DEFAULT_UNKNOWN_THRESHOLD = 2.2

# Repair issue IDs
ISSUE_RECALIBRATION_REQUIRED = "recalibration_required"
