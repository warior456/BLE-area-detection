"""Config flow for BLE Area Detection."""
from __future__ import annotations

from homeassistant import config_entries
from homeassistant.core import callback
import voluptuous as vol

from .const import DOMAIN, OPTION_SHOW_SIDEBAR_PANEL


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
        current = self._config_entry.options.get(OPTION_SHOW_SIDEBAR_PANEL, True)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Required(OPTION_SHOW_SIDEBAR_PANEL, default=current): bool,
            }),
        )
