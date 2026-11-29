"""Config flow for BLE Area Detection."""
from __future__ import annotations

from homeassistant import config_entries
from homeassistant.core import callback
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


class BleAreaLearningConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for BLE Area Detection."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title="BLE Area Detection", data={})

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
            return self.async_create_entry(title="", data=user_input)
        opts = self._config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Required(
                    OPTION_SHOW_SIDEBAR_PANEL,
                    default=opts.get(OPTION_SHOW_SIDEBAR_PANEL, True),
                ): bool,
                vol.Required(
                    OPTION_POLL_INTERVAL,
                    default=opts.get(OPTION_POLL_INTERVAL, DEFAULT_POLL_INTERVAL_S),
                ): vol.All(vol.Coerce(float), vol.Range(min=0.25, max=10.0)),
                vol.Required(
                    OPTION_WALK_POLL_INTERVAL,
                    default=opts.get(OPTION_WALK_POLL_INTERVAL, DEFAULT_WALK_POLL_INTERVAL_S),
                ): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=2.0)),
                vol.Required(
                    OPTION_STALE_TIMEOUT,
                    default=opts.get(OPTION_STALE_TIMEOUT, DEFAULT_STALE_TIMEOUT_S),
                ): vol.All(vol.Coerce(float), vol.Range(min=5.0, max=120.0)),
                vol.Required(
                    OPTION_SMOOTHING_WINDOW,
                    default=opts.get(OPTION_SMOOTHING_WINDOW, DEFAULT_SMOOTHING_WINDOW_S),
                ): vol.All(vol.Coerce(float), vol.Range(min=0.5, max=15.0)),
                vol.Required(
                    OPTION_AGGREGATION_MODE,
                    default=opts.get(OPTION_AGGREGATION_MODE, DEFAULT_AGGREGATION_MODE),
                ): vol.In(["median", "mean"]),
                vol.Required(
                    OPTION_RSSI_FILTER,
                    default=opts.get(OPTION_RSSI_FILTER, DEFAULT_RSSI_FILTER_DBM),
                ): vol.All(vol.Coerce(int), vol.Range(min=-105, max=-40)),
                vol.Required(
                    OPTION_UNKNOWN_THRESHOLD,
                    default=opts.get(OPTION_UNKNOWN_THRESHOLD, DEFAULT_UNKNOWN_THRESHOLD),
                ): vol.All(vol.Coerce(float), vol.Range(min=1.0, max=6.0)),
            }),
        )
