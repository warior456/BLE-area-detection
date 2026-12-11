"""Diagnostics support for BLE Area Detection."""
from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import _effective_ble_config
from .models import BleAreaConfigEntry, BleAreaRuntimeData

TO_REDACT = {"address", "device", "device_key", "ibeacon_uuid", "irk", "key", "mac", "source", "uuid"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: BleAreaConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a BLE Area Detection config entry."""
    rt: BleAreaRuntimeData | None = getattr(entry, "runtime_data", None)
    if rt is None:
        return {
            "options": dict(entry.options or {}),
            "loaded": False,
        }

    data = rt.data or {}
    zones = data.get("zones") or {}
    zone_summary: dict[str, Any] = {}
    for zname, zdata in zones.items():
        samples = zdata.get("samples") or []
        scanners = sorted({src for s in samples for src in (s.get("rssi") or {}).keys()})
        zone_summary[zname] = {
            "sample_count": len(samples),
            "floor": zdata.get("floor"),
            "scanner_count": len(scanners),
        }

    scanner_engine = rt.scanner_engine
    scanners = scanner_engine.scanner_health_list() if scanner_engine is not None else []
    fp_tracker = rt.fp_tracker
    live = rt.live or {}
    tracked = data.get("tracked_devices") or {}

    tracked_summary = []
    device_timeouts = data.get("device_timeouts") or {}
    for key, dev in tracked.items():
        live_info = live.get(key) or {}
        timeouts = device_timeouts.get(key) or {}
        tracked_summary.append(
            {
                "key": key,
                "name": (data.get("device_aliases") or {}).get(key) or dev.get("name"),
                "type": dev.get("type"),
                "stale_timeout": timeouts.get("stale_timeout"),
                "away_timeout": timeouts.get("away_timeout"),
                "live_zone": live_info.get("zone"),
                "live_conf": live_info.get("conf"),
                "has_offset": key in (data.get("device_offsets") or {}),
            }
        )

    walk_sessions = rt.walk_sessions
    payload: dict[str, Any] = {
        "loaded": True,
        "options": dict(entry.options or {}),
        "ble_config": _effective_ble_config(hass),
        "model": {
            "trained": bool(fp_tracker is not None and fp_tracker.get_cached_model() is not None),
            "zone_count": len(zone_summary),
            "ignored_scanners": len(data.get("ignored_scanners") or []),
        },
        "zones": zone_summary,
        "scanners": scanners,
        "tracked_devices": tracked_summary,
        "persons_count": len(data.get("persons") or {}),
        "walk_sessions": walk_sessions.status() if walk_sessions is not None else {},
        "spot_capture_active": bool(rt.spot_capture),
        "spot_last_result": rt.spot_last_result,
    }
    return async_redact_data(payload, TO_REDACT)
