"""Person-level area tracking with multi-tracker priority and dwell hysteresis."""
from __future__ import annotations

import asyncio
import logging
import re
import time

from .const import DOMAIN
from .models import get_runtime
from .sensor import alias_slug
from .storage import DEFAULT_TRACKING, get_data

_LOGGER = logging.getLogger(__name__)

KINDS = ("wearable", "watch", "phone", "tag")
CHARGING_STATES = ("charging", "full", "on", "true")
TICK_S = 5


def tracker_status(
    t: dict,
    info: dict | None,
    now: float,
    cfg: dict,
    *,
    stale_override: float | None = None,
) -> str | None:
    stale_limit = float(stale_override) if (stale_override is not None and stale_override > 0) else float(cfg["stale_s"])
    if not info or info.get("updated") is None or now - info["updated"] > stale_limit:
        return "not seen"
    if info.get("charging"):
        return "charging"
    if not info.get("zone"):
        return "no zone"
    return None


def pick_tracker(
    trackers: list[dict],
    infos: dict,
    now: float,
    cfg: dict,
    *,
    device_timeouts: dict | None = None,
):
    to_map = device_timeouts or {}
    status = {
        t["key"]: tracker_status(
            t,
            infos.get(t["key"]),
            now,
            cfg,
            stale_override=(to_map.get(t["key"]) or {}).get("away_timeout"),
        )
        for t in trackers
    }
    usable = [t["key"] for t in trackers if status[t["key"]] is None]
    if usable:
        status[usable[0]] = "active"
        return usable[0], status
    return None, status


class Dwell:
    """Confirm a zone change only after holding for ``dwell_s``."""

    def __init__(self) -> None:
        self.value = None
        self.since = None
        self._pending = None
        self._pending_at = None

    def feed(self, value, now: float, dwell_s: float) -> bool:
        if value == self.value:
            self._pending = None
            return False
        if value != self._pending:
            self._pending, self._pending_at = value, now
        if now - self._pending_at >= dwell_s or (self.value is None and value is not None):
            self.value, self.since, self._pending = value, now, None
            return True
        return False


class PersonTracker:
    """Publishes ``sensor.ble_area_person_<id>_area`` and ``sensor.ble_area_zone_<slug>``."""

    def __init__(self, hass) -> None:
        self.hass = hass
        self.dwell: dict[str, Dwell] = {}
        self.status: dict[str, dict] = {}
        self._published: set[str] = set()
        self._task = None

    def start(self, entry=None) -> None:
        if self._task is None:
            if entry is not None and hasattr(entry, "async_create_background_task"):
                self._task = entry.async_create_background_task(
                    self.hass, self._run(), name=f"{DOMAIN}_persons"
                )
            elif hasattr(self.hass, "async_create_background_task"):
                self._task = self.hass.async_create_background_task(
                    self._run(), name=f"{DOMAIN}_persons"
                )
            else:
                self._task = self.hass.async_create_task(self._run())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
        for eid in list(self._published):
            self.hass.states.async_remove(eid)
        self._published.clear()

    async def _run(self) -> None:
        while True:
            try:
                self.tick(time.time())
            except asyncio.CancelledError:
                raise
            except Exception as e:
                _LOGGER.warning("BLE Area person tick failed: %s", e)
            await asyncio.sleep(TICK_S)

    def _alias_maps(self) -> tuple[dict[str, str], dict[str, str]]:
        from .sensor import resolve_device_alias
        data = get_data(self.hass)
        raw_to_slug, slug_to_raw = {}, {}
        rt = get_runtime(self.hass)
        live_map = (rt.get("live") if rt is not None else None) or {}
        keys = (
            set(live_map.keys())
            | set((data.get("device_aliases") or {}).keys())
            | set((data.get("tracked_devices") or {}).keys())
        )
        for raw in keys:
            alias = resolve_device_alias(self.hass, raw)
            if alias:
                s = alias_slug(alias, raw)
                raw_to_slug[raw] = s
                slug_to_raw[s] = raw
        return raw_to_slug, slug_to_raw

    def _info(
        self,
        t: dict,
        live_by_key: dict,
        raw_to_slug: dict[str, str],
        slug_to_raw: dict[str, str],
    ) -> dict:
        key = t["key"]
        rec = live_by_key.get(key)
        raw_key = slug_to_raw.get(key, key)
        sensor_key = raw_to_slug.get(key, key)

        zone = None
        try:
            from homeassistant.helpers import entity_registry as er

            reg_eid = er.async_get(self.hass).async_get_entity_id("sensor", DOMAIN, f"ble_area_{raw_key}")
            if reg_eid:
                st = self.hass.states.get(reg_eid)
                if st and st.state not in ("unknown", "unavailable", ""):
                    zone = st.state
        except Exception:
            pass

        rt = get_runtime(self.hass)
        sensors_cache = (rt.get("sensors") if rt is not None else None) or {}
        ent = sensors_cache.get(f"sensor.{key}_ble_area") or sensors_cache.get(f"sensor.{raw_key}_ble_area")
        if zone is None and ent is not None:
            st = self.hass.states.get(ent.entity_id)
            val = st.state if st else getattr(ent, "_state", None)
            if val not in (None, "unknown", "unavailable", ""):
                zone = val

        if zone is None:
            st = self.hass.states.get(f"sensor.{sensor_key}_ble_area")
            if st is None and sensor_key != key:
                st = self.hass.states.get(f"sensor.{key}_ble_area")
            if st and st.state not in ("unknown", "unavailable", ""):
                zone = st.state

        if zone is None and rec and rec.get("zone") not in (None, "unknown", "unavailable", ""):
            zone = rec["zone"]

        charging = False
        if t.get("charging"):
            cs = self.hass.states.get(t["charging"])
            charging = bool(cs and cs.state.lower() in CHARGING_STATES)
        return {
            "zone": zone,
            "updated": rec.get("updated") if rec else None,
            "charging": charging,
        }

    def tick(self, now: float) -> None:
        data = get_data(self.hass)
        cfg = {**DEFAULT_TRACKING, **(data.get("tracking") or {})}
        raw_to_slug, slug_to_raw = self._alias_maps()

        rt = get_runtime(self.hass)
        live_raw = (rt.get("live") if rt is not None else None) or {}
        live_by_key = dict(live_raw)
        for ent, rec in live_raw.items():
            if ent in raw_to_slug:
                live_by_key[raw_to_slug[ent]] = rec
            elif ent in slug_to_raw:
                live_by_key[slug_to_raw[ent]] = rec

        seen: set[str] = set()
        zone_counts: dict[str, int] = {z: 0 for z in (data.get("zones") or {})}

        raw_timeouts = data.get("device_timeouts") or {}
        resolved_timeouts = dict(raw_timeouts)
        for ent, to_cfg in raw_timeouts.items():
            if ent in raw_to_slug:
                resolved_timeouts.setdefault(raw_to_slug[ent], to_cfg)
            elif ent in slug_to_raw:
                resolved_timeouts.setdefault(slug_to_raw[ent], to_cfg)

        for pid, p in (data.get("persons") or {}).items():
            trackers = p.get("trackers") or []
            if not trackers:
                continue
            infos = {t["key"]: self._info(t, live_by_key, raw_to_slug, slug_to_raw) for t in trackers}
            key, statuses = pick_tracker(trackers, infos, now, cfg, device_timeouts=resolved_timeouts)
            person_state = self.hass.states.get(pid)
            away = person_state is not None and person_state.state not in ("home",)
            raw = "away" if away and key is None else (infos[key]["zone"] if key else None)
            d = self.dwell.setdefault(pid, Dwell())
            old = d.value
            changed = d.feed(raw, now, cfg["dwell_s"])
            self.status[pid] = {"tracker": key, "trackers": statuses, "zone": d.value}
            eid = f"sensor.ble_area_person_{pid.split('.', 1)[1]}_area"
            name = person_state.attributes.get("friendly_name") if person_state else pid
            new_val = d.value or "unknown"
            new_attrs = {
                "person": pid,
                "tracker": key,
                "trackers": statuses,
                "since": d.since,
            }
            if rt is not None and callable(rt.get("_async_add_entities")):
                from .sensor import ensure_person_sensors

                ensure_person_sensors(self.hass)
            person_sensors = (rt.get("person_sensors") if rt is not None else None) or {}
            pent = person_sensors.get(eid)
            if pent is not None:
                if pent._state != new_val or pent._attrs != new_attrs:
                    pent._attr_name = f"{name} BLE Area"
                    pent._state = new_val
                    pent._attrs = new_attrs
                    pent.async_write_ha_state()
            else:
                seen.add(eid)
                self.hass.states.async_set(eid, new_val, {
                    "friendly_name": f"{name} BLE Area",
                    "icon": "mdi:account-badge",
                    **new_attrs,
                })
                self._published.add(eid)
            if d.value in zone_counts:
                zone_counts[d.value] += 1
            if changed and old is not None:
                self.hass.bus.async_fire("ble_area_person_changed", {
                    "person": pid, "from": old, "to": d.value, "tracker": key,
                })

        zone_sensors = (rt.get("zone_sensors") if rt is not None else None) or {}
        for zname, cnt in zone_counts.items():
            zslug = re.sub(r"[^a-z0-9]+", "_", zname.lower()).strip("_")
            if not zslug:
                continue
            zeid = f"sensor.ble_area_zone_{zslug}"
            ent = zone_sensors.get(zeid)
            if ent is not None:
                if ent._state != cnt:
                    ent._state = cnt
                    ent.async_write_ha_state()
            else:
                seen.add(zeid)
                self.hass.states.async_set(zeid, str(cnt), {
                    "friendly_name": f"{zname} people",
                    "icon": "mdi:account-group",
                    "zone": zname,
                })
                self._published.add(zeid)

        for eid in list(self._published - seen):
            self.hass.states.async_remove(eid)
            self._published.discard(eid)
