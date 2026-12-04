"""Persistent storage and v1->v2 migration for BLE Area Detection."""
from __future__ import annotations

import copy
import logging
from typing import Any
import uuid

from homeassistant.helpers.storage import Store

from .const import (
    DEFAULT_AGGREGATION_MODE,
    DEFAULT_POLL_INTERVAL_S,
    DEFAULT_RSSI_FILTER_DBM,
    DEFAULT_SMOOTHING_WINDOW_S,
    DEFAULT_STALE_TIMEOUT_S,
    DEFAULT_UNKNOWN_THRESHOLD,
    DEFAULT_WALK_POLL_INTERVAL_S,
    DOMAIN,
    ISSUE_RECALIBRATION_REQUIRED,
)
from .models import get_runtime

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 2
STORAGE_KEY = "ble_area_detection_data"

DEFAULT_TRACKING = {
    "dwell_s": 10,
    "still_min": 10,
    "moved_recent_s": 120,
    "stale_s": 120,
}

DEFAULT_BLE_CONFIG = {
    "poll_interval": DEFAULT_POLL_INTERVAL_S,
    "walk_poll_interval": DEFAULT_WALK_POLL_INTERVAL_S,
    "stale_timeout": DEFAULT_STALE_TIMEOUT_S,
    "smoothing_window": DEFAULT_SMOOTHING_WINDOW_S,
    "aggregation_mode": DEFAULT_AGGREGATION_MODE,
    "rssi_filter": DEFAULT_RSSI_FILTER_DBM,
    "unknown_threshold": DEFAULT_UNKNOWN_THRESHOLD,
}


def default_data() -> dict[str, Any]:
    return {
        "schema_version": STORAGE_VERSION,
        "zones": {},
        "device_aliases": {},
        "device_offsets": {},
        "device_timeouts": {},
        "ignored_scanners": [],
        "tracked_devices": {},
        "persons": {},
        "tracking": dict(DEFAULT_TRACKING),
        "ble_config": dict(DEFAULT_BLE_CONFIG),
        "spot_reference": None,
    }


def _is_legacy_meter_zone(zdata: Any) -> bool:
    """Return True if a zone dict contains legacy Bermuda meter samples."""
    if not isinstance(zdata, dict):
        return False
    for s in zdata.get("samples") or []:
        if isinstance(s, dict) and "distances" in s and "rssi" not in s:
            return True
    return False


def _has_calibrated_samples(zones: dict[str, Any]) -> bool:
    return any(
        isinstance(zd, dict) and bool(zd.get("samples"))
        for zd in (zones or {}).values()
    )


def migrate_v1_to_v2(raw: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Migrate v1 Bermuda-meter storage to v2 native-RSSI storage.

    Strips unusable meter samples without leaving zombie data while preserving
    zone names and floors as empty zones ready to be re-walked.
    Returns (migrated_data, had_legacy_zones).
    """
    data = default_data()
    for k in ("device_aliases", "device_offsets", "device_timeouts", "tracked_devices", "persons"):
        if isinstance(raw.get(k), dict):
            data[k] = copy.deepcopy(raw[k])
    if isinstance(raw.get("ignored_scanners"), list):
        data["ignored_scanners"] = [str(s) for s in raw["ignored_scanners"] if s]
    if isinstance(raw.get("tracking"), dict):
        data["tracking"].update(raw["tracking"])
    if isinstance(raw.get("ble_config"), dict):
        data["ble_config"].update(raw["ble_config"])
    if isinstance(raw.get("spot_reference"), dict):
        data["spot_reference"] = copy.deepcopy(raw["spot_reference"])

    had_legacy = False
    raw_zones = raw.get("zones")
    if isinstance(raw_zones, dict):
        for zname, zdata in raw_zones.items():
            if _is_legacy_meter_zone(zdata):
                had_legacy = True
                data["zones"][zname] = {
                    "name": zdata.get("name") or zname,
                    "zone_id": zdata.get("zone_id") or str(uuid.uuid4()),
                    "floor": zdata.get("floor") or "Default",
                    "samples": [],
                }
            elif isinstance(zdata, dict):
                data["zones"][zname] = copy.deepcopy(zdata)

    # Clean up any legacy_zones_v1 from v0.2.0 without keeping zombie data
    old_archived = raw.get("legacy_zones_v1")
    if isinstance(old_archived, dict) and old_archived:
        had_legacy = True
        for zname, zdata in old_archived.items():
            if zname not in data["zones"] and isinstance(zdata, dict):
                data["zones"][zname] = {
                    "name": zdata.get("name") or zname,
                    "zone_id": zdata.get("zone_id") or str(uuid.uuid4()),
                    "floor": zdata.get("floor") or "Default",
                    "samples": [],
                }

    return data, had_legacy


def _create_recalibration_issue(hass) -> None:
    """Create a Home Assistant Repair notice when legacy meter zones are cleared."""
    try:
        from homeassistant.helpers import issue_registry as ir
        from homeassistant.helpers.issue_registry import IssueSeverity

        ir.async_create_issue(
            hass,
            DOMAIN,
            ISSUE_RECALIBRATION_REQUIRED,
            is_fixable=False,
            is_persistent=True,
            severity=IssueSeverity.WARNING,
            translation_key=ISSUE_RECALIBRATION_REQUIRED,
            learn_more_url="https://github.com/warior456/BLE-area-detection",
        )
    except Exception as e:
        _LOGGER.debug("Could not create repair issue %s: %s", ISSUE_RECALIBRATION_REQUIRED, e)


def clear_recalibration_issue(hass) -> None:
    """Remove the recalibration repair notice once the user has calibrated a v2 zone."""
    try:
        from homeassistant.helpers import issue_registry as ir

        ir.async_delete_issue(hass, DOMAIN, ISSUE_RECALIBRATION_REQUIRED)
    except Exception:
        pass


class _MigratingStore(Store):
    """Store subclass that handles v1 -> v2 migration cleanly."""

    async def _async_migrate_func(self, old_major_version: int, old_minor_version: int, old_data: dict):
        if old_major_version < 2 and isinstance(old_data, dict):
            migrated, _ = migrate_v1_to_v2(old_data)
            return migrated
        return old_data


def _store(hass) -> Store:
    rt = get_runtime(hass)
    if rt is not None:
        st = rt.get("_store")
        if st is None:
            st = _MigratingStore(hass, STORAGE_VERSION, STORAGE_KEY)
            rt["_store"] = st
        return st
    bucket = hass.data.setdefault(DOMAIN, {})
    st = bucket.get("_store")
    if st is None:
        st = bucket["_store"] = _MigratingStore(hass, STORAGE_VERSION, STORAGE_KEY)
    return st


def get_data(hass) -> dict[str, Any]:
    rt = get_runtime(hass)
    data = rt.get("data") if rt is not None else None
    return data if isinstance(data, dict) else default_data()


async def load_data(hass) -> dict[str, Any]:
    try:
        raw = await _store(hass).async_load()
    except Exception as e:
        _LOGGER.error("Failed to load %s storage; starting empty: %s", DOMAIN, e)
        raw = None

    had_legacy = False
    if isinstance(raw, dict):
        needs_cleanup = (
            raw.get("schema_version", 1) < STORAGE_VERSION
            or "legacy_zones_v1" in raw
            or any(_is_legacy_meter_zone(zd) for zd in (raw.get("zones") or {}).values())
        )
        if needs_cleanup:
            data, had_legacy = migrate_v1_to_v2(raw)
        else:
            data = default_data()
            for k in ("zones", "device_aliases", "device_offsets", "device_timeouts", "tracked_devices", "persons"):
                if isinstance(raw.get(k), dict):
                    data[k] = copy.deepcopy(raw[k])
            if isinstance(raw.get("ignored_scanners"), list):
                data["ignored_scanners"] = [str(s) for s in raw["ignored_scanners"] if s]
            if isinstance(raw.get("tracking"), dict):
                data["tracking"].update(raw["tracking"])
            if isinstance(raw.get("ble_config"), dict):
                data["ble_config"].update(raw["ble_config"])
            if isinstance(raw.get("spot_reference"), dict):
                data["spot_reference"] = copy.deepcopy(raw["spot_reference"])
    else:
        data = default_data()

    rt = get_runtime(hass)
    if rt is not None:
        rt["data"] = data
    else:
        hass.data.setdefault(DOMAIN, {})["data"] = data
    if had_legacy:
        await save_data(hass, data)
        _create_recalibration_issue(hass)
    elif _has_calibrated_samples(data.get("zones") or {}):
        clear_recalibration_issue(hass)
    return data


async def save_data(hass, data: dict[str, Any]) -> None:
    data.pop("legacy_zones_v1", None)
    data["schema_version"] = STORAGE_VERSION
    await _store(hass).async_save(data)
    rt = get_runtime(hass)
    if rt is not None:
        rt["data"] = data
    else:
        hass.data.setdefault(DOMAIN, {})["data"] = data
    if _has_calibrated_samples(data.get("zones") or {}):
        clear_recalibration_issue(hass)
