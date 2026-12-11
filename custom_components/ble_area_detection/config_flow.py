"""Config flow for BLE Area Detection."""
from __future__ import annotations

import copy

from homeassistant import config_entries
from homeassistant.core import callback
import voluptuous as vol

from .const import (
    CONF_IRK_DEVICES,
    DEFAULT_AGGREGATION_MODE,
    DEFAULT_RSSI_FILTER_DBM,
    DEFAULT_SMOOTHING_WINDOW_S,
    DEFAULT_STALE_TIMEOUT_S,
    DEFAULT_UNKNOWN_THRESHOLD,
    DOMAIN,
    OPTION_AGGREGATION_MODE,
    OPTION_RSSI_FILTER,
    OPTION_SHOW_SIDEBAR_PANEL,
    OPTION_SMOOTHING_WINDOW,
    OPTION_STALE_TIMEOUT,
    OPTION_UNKNOWN_THRESHOLD,
)
from .identity import irk_key_from_bytes, parse_irk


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
        return BleAreaLearningOptionsFlow()


class BleAreaLearningOptionsFlow(config_entries.OptionsFlow):
    """Handle options and IRK device management for BLE Area Detection."""

    async def async_step_init(self, user_input=None):
        """Show options menu: signal settings or Private BLE (IRK) management."""
        irk_devices = (getattr(self.config_entry, "data", None) or {}).get(CONF_IRK_DEVICES) or {}
        menu_options = ["settings", "add_irk"]
        if irk_devices:
            menu_options.append("remove_irk")
        return self.async_show_menu(step_id="init", menu_options=menu_options)

    async def async_step_settings(self, user_input=None):
        """Configure sidebar visibility and BLE signal processing options."""
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data={**dict(self.config_entry.options or {}), **user_input},
            )
        opts = self.config_entry.options
        stored_cfg = {}
        if getattr(self, "hass", None) is not None:
            from .storage import get_data

            stored_cfg = get_data(self.hass).get("ble_config") or {}

        def _opt(key, default):
            if key in opts and opts[key] is not None:
                return opts[key]
            if key in stored_cfg and stored_cfg[key] is not None:
                return stored_cfg[key]
            return default

        return self.async_show_form(
            step_id="settings",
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
            }),
        )

    async def async_step_add_irk(self, user_input=None):
        """Add a Private BLE device IRK stored in this integration's own config entry."""
        errors: dict[str, str] = {}
        entry_data = dict(getattr(self.config_entry, "data", None) or {})
        irk_devices = dict(entry_data.get(CONF_IRK_DEVICES) or {})

        if user_input is not None:
            name = str(user_input.get("name") or "").strip()
            irk_bytes = parse_irk(user_input.get("irk"))
            if not name:
                errors["name"] = "invalid_name"
            if irk_bytes is None:
                errors["irk"] = "invalid_irk"
            if not errors:
                key = irk_key_from_bytes(irk_bytes)
                if key in irk_devices:
                    errors["irk"] = "irk_already_configured"
                else:
                    irk_devices[key] = {"name": name, "irk": irk_bytes.hex()}
                    entry_data[CONF_IRK_DEVICES] = irk_devices
                    if getattr(self, "hass", None) is not None and hasattr(self.hass, "config_entries"):
                        self.hass.config_entries.async_update_entry(self.config_entry, data=entry_data)
                        await self._sync_irk_runtime(key, name, irk_devices, add=True)
                    return self.async_create_entry(title="", data=dict(self.config_entry.options or {}))

        return self.async_show_form(
            step_id="add_irk",
            data_schema=vol.Schema({
                vol.Required("name", default=(user_input or {}).get("name", "")): str,
                vol.Required("irk", default=(user_input or {}).get("irk", "")): str,
            }),
            errors=errors,
            description_placeholders={
                "irk_guide_url": "https://github.com/warior456/BLE-area-detection#getting-a-devices-irk",
                "ha_irk_docs_url": "https://www.home-assistant.io/integrations/private_ble_device/#finding-your-irk",
            },
        )

    async def async_step_remove_irk(self, user_input=None):
        """Remove a configured Private BLE device IRK from this integration's config entry."""
        entry_data = dict(getattr(self.config_entry, "data", None) or {})
        irk_devices = dict(entry_data.get(CONF_IRK_DEVICES) or {})
        if not irk_devices:
            return self.async_create_entry(title="", data=dict(self.config_entry.options or {}))

        if user_input is not None:
            key = str(user_input.get("device") or "").strip()
            if key in irk_devices:
                irk_devices.pop(key, None)
                entry_data[CONF_IRK_DEVICES] = irk_devices
                if getattr(self, "hass", None) is not None and hasattr(self.hass, "config_entries"):
                    self.hass.config_entries.async_update_entry(self.config_entry, data=entry_data)
                    await self._sync_irk_runtime(key, "", irk_devices, add=False)
            return self.async_create_entry(title="", data=dict(self.config_entry.options or {}))

        choices = {k: str(meta.get("name") or k) for k, meta in irk_devices.items()}
        return self.async_show_form(
            step_id="remove_irk",
            data_schema=vol.Schema({
                vol.Required("device"): vol.In(choices),
            }),
        )

    async def _sync_irk_runtime(
        self, key: str, name: str, irk_devices: dict[str, dict], *, add: bool
    ) -> None:
        """Keep the running resolver, tracked devices, and sensors in sync."""
        rt = getattr(self.config_entry, "runtime_data", None)
        if rt is None:
            return
        from .sensor import remove_tracked_sensors, sync_tracked_sensors
        from .storage import get_data, save_data

        resolver = rt.get("resolver")
        if resolver is not None:
            resolver.sync_irk_entries(irk_devices)

        data = copy.deepcopy(get_data(self.hass))
        if add:
            data.setdefault("tracked_devices", {})[key] = {
                "key": key,
                "type": "private_ble",
                "name": name,
            }
            await save_data(self.hass, data)
            if resolver is not None:
                resolver.sync_tracked_devices(data["tracked_devices"])
            sync_tracked_sensors(self.hass)
        else:
            data.get("tracked_devices", {}).pop(key, None)
            data.get("device_offsets", {}).pop(key, None)
            data.get("device_timeouts", {}).pop(key, None)
            await save_data(self.hass, data)
            (rt.get("live") or {}).pop(key, None)
            remove_tracked_sensors(self.hass, key)
            if resolver is not None:
                resolver.sync_tracked_devices(data.get("tracked_devices") or {})
