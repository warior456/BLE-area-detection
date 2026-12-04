"""Runtime data container and helpers for BLE Area Detection."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    BleAreaConfigEntry = ConfigEntry["BleAreaRuntimeData"]
else:
    BleAreaConfigEntry = Any


@dataclass
class BleAreaRuntimeData:
    """Typed runtime state stored on ConfigEntry.runtime_data."""

    config_entry: Any = None
    data: dict[str, Any] = field(default_factory=dict)
    _store: Any = None
    resolver: Any = None
    scanner_engine: Any = None
    walk_sessions: Any = None
    fp_tracker: Any = None
    persons: Any = None
    sensors: dict[str, Any] = field(default_factory=dict)
    zone_sensors: dict[str, Any] = field(default_factory=dict)
    person_sensors: dict[str, Any] = field(default_factory=dict)
    live: dict[str, Any] = field(default_factory=dict)
    pending_walks: dict[str, Any] = field(default_factory=dict)
    spot_capture: dict[str, Any] | None = None
    spot_last_result: dict[str, Any] | None = None
    _async_add_entities: Any = None
    loop_task: Any = None
    _dev_reg_unsub: Any = None
    _area_reg_unsub: Any = None

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def __setitem__(self, key: str, value: Any) -> None:
        setattr(self, key, value)

    def setdefault(self, key: str, default: Any = None) -> Any:
        val = getattr(self, key, None)
        if val is None:
            setattr(self, key, default)
            return default
        return val

    def pop(self, key: str, default: Any = None) -> Any:
        val = getattr(self, key, default)
        if hasattr(self, key):
            setattr(self, key, None)
        return val


def get_runtime(hass: Any) -> BleAreaRuntimeData | dict[str, Any] | None:
    """Return active BleAreaRuntimeData from ConfigEntry.runtime_data (or test hass.data fallback)."""
    cfg_entries = getattr(hass, "config_entries", None)
    if cfg_entries is not None and hasattr(cfg_entries, "async_entries"):
        try:
            for entry in cfg_entries.async_entries(DOMAIN) or ():
                rt = getattr(entry, "runtime_data", None)
                if rt is not None:
                    return rt
        except Exception:
            pass
    hass_data = getattr(hass, "data", None)
    if isinstance(hass_data, dict):
        return hass_data.get(DOMAIN)
    return None
