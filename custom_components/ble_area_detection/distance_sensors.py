"""Enable Bermuda per-receiver distance sensors in 1 click (and auto-enable new receivers)."""
from __future__ import annotations

import re

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

BERMUDA = "bermuda"
PER_RECEIVER = re.compile(r"_([0-9a-f]{2}:){5}[0-9a-f]{2}_range$", re.IGNORECASE)
BY_INTEGRATION = "integration"


def _is_distance(entry) -> bool:
    return (
        entry.platform == BERMUDA
        and bool(PER_RECEIVER.search(str(entry.unique_id or "")))
        and bool(entry.device_id)
    )


def summarize_bermuda_devices(hass) -> list[dict]:
    """Per Bermuda device: total, on, and Bermuda-disabled distance sensors."""
    try:
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)
    except Exception:
        return []

    names = {
        d.id: (d.name_by_user or d.name or d.id)
        for d in dev_reg.devices.values()
    }
    out: dict[str, dict] = {}
    for e in ent_reg.entities.values():
        if not _is_distance(e):
            continue
        d = out.setdefault(e.device_id, {
            "device_id": e.device_id,
            "name": names.get(e.device_id) or e.device_id,
            "total": 0,
            "on": 0,
            "off_integration": 0,
        })
        d["total"] += 1
        dis = getattr(e.disabled_by, "value", e.disabled_by)
        if not dis:
            d["on"] += 1
        elif dis == BY_INTEGRATION:
            d["off_integration"] += 1
    return sorted(out.values(), key=lambda x: str(x["name"]).lower())


def enable_bermuda_device(hass, device_id: str | None = None, *, only_active: bool = False) -> int:
    """Enable Bermuda-disabled distance sensors for one device (or active devices)."""
    ent_reg = er.async_get(hass)
    entries = [e for e in ent_reg.entities.values() if _is_distance(e)]
    active_devs = {e.device_id for e in entries if not getattr(e.disabled_by, "value", e.disabled_by)}
    count = 0
    for e in entries:
        dis = getattr(e.disabled_by, "value", e.disabled_by)
        if dis != BY_INTEGRATION:
            continue
        if device_id is not None and e.device_id != device_id:
            continue
        if only_active and e.device_id not in active_devs:
            continue
        ent_reg.async_update_entity(e.entity_id, disabled_by=None)
        count += 1
    return count


def setup_auto_enable(hass):
    """Automatically enable new receiver distance sensors on already-tracked devices."""
    @callback
    def _on_reg_update(event):
        if event.data.get("action") != "create":
            return
        eid = event.data.get("entity_id") or ""
        if "_distance_to_" not in eid:
            return
        enable_bermuda_device(hass, only_active=True)

    return hass.bus.async_listen("entity_registry_updated", _on_reg_update)
