"""Config flow for BLE Area Detection."""
from __future__ import annotations

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
import voluptuous as vol

from .const import (
    DEFAULT_AGGREGATION_MODE,
    DEFAULT_POLL_INTERVAL_S,
    DEFAULT_RSSI_FILTER_DBM,
    DEFAULT_SMOOTHING_WINDOW_S,
    DEFAULT_STALE_TIMEOUT_S,
    DEFAULT_UNKNOWN_THRESHOLD,
    DEFAULT_WALK_POLL_INTERVAL_S,
    DOMAIN,
    OPTION_AGGREGATION_MODE,
    OPTION_POLL_INTERVAL,
    OPTION_RSSI_FILTER,
    OPTION_SHOW_SIDEBAR_PANEL,
    OPTION_SMOOTHING_WINDOW,
    OPTION_STALE_TIMEOUT,
    OPTION_UNKNOWN_THRESHOLD,
    OPTION_WALK_POLL_INTERVAL,
)


def _has_bluetooth_scanners(hass) -> bool:
    """Return True when Home Assistant's bluetooth stack has at least one scanner."""
    try:
        from homeassistant.components import bluetooth

        if hasattr(bluetooth, "async_scanner_count"):
            return int(bluetooth.async_scanner_count(hass)) > 0
        if hasattr(bluetooth, "async_current_scanners"):
            return len(bluetooth.async_current_scanners(hass) or ()) > 0
    except Exception:
        return False
    return False


class BleAreaLearningConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for BLE Area Detection."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        if user_input is not None:
            if not _has_bluetooth_scanners(self.hass):
                errors["base"] = "no_bluetooth_scanners"
            else:
                return self.async_create_entry(title="BLE Area Detection", data={})
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({}),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return BleAreaLearningOptionsFlow(config_entry)


class BleAreaLearningOptionsFlow(config_entries.OptionsFlow):
    """Handle options for BLE Area Detection."""

    def __init__(self, config_entry):
        self._config_entry = config_entry

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            flat = dict(user_input)
            adv = flat.pop("advanced_polling", None)
            if isinstance(adv, dict):
                flat.update(adv)
            return self.async_create_entry(title="", data=flat)
        opts = self._config_entry.options
        stored_cfg = {}
        if getattr(self, "hass", None) is not None:
            from .storage import get_data
            stored_cfg = (get_data(self.hass).get("ble_config") or {})
        def _opt(key, default):
            if key in opts and opts[key] is not None:
                return opts[key]
            if key in stored_cfg and stored_cfg[key] is not None:
                return stored_cfg[key]
            return default
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Required(
                    OPTION_SHOW_SIDEBAR_PANEL,
                    default=_opt(OPTION_SHOW_SIDEBAR_PANEL, True),
                ): bool,
                vol.Required(
                    OPTION_STALE_TIMEOUT,
                    default=_opt(OPTION_STALE_TIMEOUT, DEFAULT_STALE_TIMEOUT_S),
                ): vol.All(vol.Coerce(float), vol.Range(min=5.0, max=120.0)),
                vol.Required(
                    OPTION_SMOOTHING_WINDOW,
                    default=_opt(OPTION_SMOOTHING_WINDOW, DEFAULT_SMOOTHING_WINDOW_S),
                ): vol.All(vol.Coerce(float), vol.Range(min=0.5, max=15.0)),
                vol.Required(
                    OPTION_AGGREGATION_MODE,
                    default=_opt(OPTION_AGGREGATION_MODE, DEFAULT_AGGREGATION_MODE),
                ): vol.In(["weighted_median", "median", "mean"]),
                vol.Required(
                    OPTION_RSSI_FILTER,
                    default=_opt(OPTION_RSSI_FILTER, DEFAULT_RSSI_FILTER_DBM),
                ): vol.All(vol.Coerce(int), vol.Range(min=-105, max=-40)),
                vol.Required(
                    OPTION_UNKNOWN_THRESHOLD,
                    default=_opt(OPTION_UNKNOWN_THRESHOLD, DEFAULT_UNKNOWN_THRESHOLD),
                ): vol.All(vol.Coerce(float), vol.Range(min=1.0, max=6.0)),
                vol.Optional("advanced_polling"): section(
                    vol.Schema({
                        vol.Required(
                            OPTION_POLL_INTERVAL,
                            default=_opt(OPTION_POLL_INTERVAL, DEFAULT_POLL_INTERVAL_S),
                        ): vol.All(vol.Coerce(float), vol.Range(min=0.25, max=10.0)),
                        vol.Required(
                            OPTION_WALK_POLL_INTERVAL,
                            default=_opt(OPTION_WALK_POLL_INTERVAL, DEFAULT_WALK_POLL_INTERVAL_S),
                        ): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=2.0)),
                    }),
                    {"collapsed": True},
                ),
            }),
        )
