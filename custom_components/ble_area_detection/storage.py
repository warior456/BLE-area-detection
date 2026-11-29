"""Persistent storage for BLE Area Detection."""
from __future__ import annotations

import copy
import logging
from typing import Any

from homeassistant.helpers.storage import Store

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
STORAGE_KEY = "ble_area_detection_data"

DEFAULT_TRACKING = {
    "dwell_s": 10,
    "still_min": 10,
    "moved_recent_s": 120,
    "stale_s": 120,
}


def default_data() -> dict[str, Any]:
    return {
        "zones": {},
        "device_aliases": {},
        "persons": {},
        "tracking": dict(DEFAULT_TRACKING),
    }


def _store(hass) -> Store:
    bucket = hass.data.setdefault(DOMAIN, {})
    st = bucket.get("_store")
    if st is None:
        st = bucket["_store"] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
    return st


def get_data(hass) -> dict[str, Any]:
    data = hass.data.get(DOMAIN, {}).get("data")
    return data if isinstance(data, dict) else default_data()


async def load_data(hass) -> dict[str, Any]:
    try:
        raw = await _store(hass).async_load()
    except Exception as e:
        _LOGGER.error("Failed to load %s storage; starting empty: %s", DOMAIN, e)
        raw = None
    data = default_data()
    if isinstance(raw, dict):
        for k in ("zones", "device_aliases", "persons"):
            if isinstance(raw.get(k), dict):
                data[k] = copy.deepcopy(raw[k])
        if isinstance(raw.get("tracking"), dict):
            data["tracking"].update(raw["tracking"])
    hass.data.setdefault(DOMAIN, {})["data"] = data
    return data


async def save_data(hass, data: dict[str, Any]) -> None:
    await _store(hass).async_save(data)
    hass.data.setdefault(DOMAIN, {})["data"] = data
