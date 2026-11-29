"""BLE Area Detection: map-free walk-calibrated BLE room/area tracking."""
from __future__ import annotations

import asyncio
import copy
import logging
import math
import time
from pathlib import Path

from aiohttp import web
from homeassistant.components import panel_custom
from homeassistant.components.frontend import async_remove_panel
from homeassistant.components.http import HomeAssistantView
from homeassistant.const import Platform, UnitOfLength
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_conversion import DistanceConverter

from .config_flow import OPTION_SHOW_SIDEBAR_PANEL
from .const import DOMAIN, NORMAL_POLL_SECS, STALE_DISTANCE_SECS, WALK_POLL_SECS
from .distance_sensors import enable_bermuda_device, setup_auto_enable, summarize_bermuda_devices
from .fingerprinting import (
    DEFAULT_FLOOR_NAME,
    FingerprintTracker,
    WalkSessionManager,
    merge_walk_samples,
    zone_quality,
)
from .persons import KINDS, PersonTracker
from .sensor import apply_device_alias, bermuda_device_name, ensure_zone_sensors
from .storage import get_data, load_data, save_data

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
FRONTEND_DIR = Path(__file__).parent / "frontend"


def _bermuda_distance_sensor_ids(hass) -> list[str]:
    bucket = hass.data.get(DOMAIN)
    cached = bucket.get("bermuda_sensor_ids") if isinstance(bucket, dict) else None
    if cached is not None:
        return cached
    ent_reg = er.async_get(hass)
    ids = [
        entry.entity_id
        for entry in ent_reg.entities.values()
        if entry.platform == "bermuda"
        and "_distance_to_" in entry.entity_id
        and not entry.disabled_by
    ]
    if isinstance(bucket, dict):
        bucket["bermuda_sensor_ids"] = ids
    return ids


def _collect_distances(hass, sensor_ids: list[str]) -> dict[str, dict[str, float]]:
    now_ts = time.time()
    by_dev: dict[str, dict[str, float]] = {}
    for eid in sensor_ids:
        st = hass.states.get(eid)
        if st is None:
            continue
        last_upd = getattr(st, "last_updated", None)
        if last_upd is not None and hasattr(last_upd, "timestamp"):
            if now_ts - last_upd.timestamp() > STALE_DISTANCE_SECS:
                continue
        try:
            dist = float(st.state)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(dist) or dist < 0:
            continue
        unit = st.attributes.get("unit_of_measurement")
        if unit in DistanceConverter.VALID_UNITS and unit != UnitOfLength.METERS:
            dist = DistanceConverter.convert(dist, unit, UnitOfLength.METERS)
        dev, rec = eid[len("sensor."):].split("_distance_to_", 1)
        by_dev.setdefault(dev, {})[rec] = dist
    return by_dev


def _update_sensor_state(hass, cache_key: str, state: str, attrs: dict | None = None) -> None:
    sensors = hass.data.get(DOMAIN, {}).get("sensors") or {}
    ent = sensors.get(cache_key)
    if ent is None:
        return
    if ent._state == state and (attrs is None or ent._attrs == attrs):
        return
    ent._state = state
    if attrs is not None:
        ent._attrs = attrs
    ent.async_write_ha_state()


async def _stop_walk_and_save(hass, device: str) -> dict | None:
    bucket = hass.data.get(DOMAIN, {})
    mgr: WalkSessionManager | None = bucket.get("walk_sessions")
    if not mgr:
        return None
    session = mgr.stop(device)
    if not session:
        return None
    data = copy.deepcopy(get_data(hass))
    entry = merge_walk_samples(
        data,
        session["zone"],
        session["samples"],
        floor=session["floor"],
        append=session["append"],
    )
    await save_data(hass, data)
    ensure_zone_sensors(hass)
    tracker: FingerprintTracker | None = bucket.get("fp_tracker")
    model = tracker.get_model(data["zones"]) if tracker else None
    return {
        "zone": session["zone"],
        "device": session["device"],
        "floor": session["floor"],
        "added_samples": len(session["samples"]),
        "total_samples": len(entry["samples"]),
        "quality": zone_quality(data["zones"], session["zone"], model=model),
    }


def _state_payload(hass) -> dict:
    bucket = hass.data.get(DOMAIN, {})
    data = get_data(hass)
    zones = data.get("zones") or {}
    mgr: WalkSessionManager | None = bucket.get("walk_sessions")
    tracker: FingerprintTracker | None = bucket.get("fp_tracker")
    persons_rt: PersonTracker | None = bucket.get("persons")
    live_map = bucket.get("live") or {}

    ha_areas: list[str] = []
    ha_floors: list[str] = []
    try:
        from homeassistant.helpers import area_registry as ar
        ha_areas = sorted({a.name for a in ar.async_get(hass).async_list_areas() if getattr(a, "name", None)}, key=str.lower)
    except Exception:
        pass
    try:
        from homeassistant.helpers import floor_registry as fr
        ha_floors = sorted({f.name for f in fr.async_get(hass).async_list_floors() if getattr(f, "name", None)}, key=str.lower)
    except Exception:
        pass

    floors_set = set(ha_floors) | {zd.get("floor") or DEFAULT_FLOOR_NAME for zd in zones.values()}
    if not floors_set:
        floors_set.add(DEFAULT_FLOOR_NAME)
    floors = sorted(floors_set, key=str.lower)

    seen_z = set()
    zone_choices = []
    for zn in sorted(zones, key=str.lower):
        seen_z.add(zn.lower())
        zone_choices.append({"name": zn, "source": "calibrated"})
    for an in ha_areas:
        if an.lower() not in seen_z:
            seen_z.add(an.lower())
            zone_choices.append({"name": an, "source": "ha_area"})

    sensor_ids = _bermuda_distance_sensor_ids(hass)
    devices_set = {eid[len("sensor."):].split("_distance_to_", 1)[0] for eid in sensor_ids}
    if mgr:
        for s in mgr.status():
            if s.get("device"):
                devices_set.add(s["device"])
    devices = sorted(devices_set)

    aliases = dict(data.get("device_aliases") or {})
    for d in devices:
        if d not in aliases:
            ha_name = bermuda_device_name(hass, d)
            if ha_name:
                aliases[d] = ha_name

    model = tracker.get_model(zones) if (tracker and zones) else None
    zones_out = [
        {
            "name": zn,
            "floor": zd.get("floor") or DEFAULT_FLOOR_NAME,
            "quality": zone_quality(zones, zn, model=model),
        }
        for zn, zd in sorted(zones.items(), key=lambda kv: kv[0].lower())
    ]

    by_dev = _collect_distances(hass, sensor_ids)
    live_out = {}
    for d in devices:
        dists = by_dev.get(d) or {}
        if not dists:
            continue
        rec = live_map.get(d)
        if rec and rec.get("zone"):
            match = {"zone": rec["zone"], "confidence": rec.get("conf", 1.0)}
        elif model:
            match = model.predict(dists)
        else:
            match = None
        live_out[d] = {"distances": {k: round(v, 2) for k, v in dists.items()}, "match": match}

    people = [
        {
            "entity_id": st.entity_id,
            "name": st.attributes.get("friendly_name") or st.entity_id,
            "state": st.state,
        }
        for st in sorted(hass.states.async_all("person"), key=lambda s: s.entity_id)
    ]
    charging = sorted(
        [s.entity_id for s in hass.states.async_all("sensor") if s.entity_id.endswith("_battery_state")]
        + [s.entity_id for s in hass.states.async_all("binary_sensor") if s.attributes.get("device_class") == "battery_charging"]
    )

    bermuda_installed = "bermuda" in getattr(hass.config, "components", set())
    if not bermuda_installed:
        try:
            bermuda_installed = bool(hass.config_entries.async_entries("bermuda"))
        except Exception:
            bermuda_installed = False

    return {
        "bermuda_installed": bermuda_installed,
        "zones": zones_out,
        "zone_choices": zone_choices,
        "floors": floors,
        "devices": devices,
        "device_aliases": aliases,
        "sessions": mgr.status() if mgr else [],
        "live": live_out,
        "bermuda_devices": summarize_bermuda_devices(hass),
        "persons": {
            "people": people,
            "configured": data.get("persons") or {},
            "status": persons_rt.status if persons_rt else {},
            "kinds": list(KINDS),
            "charging": charging,
        },
    }


class BleAreaFrontendView(HomeAssistantView):
    url = f"/{DOMAIN}/{{file_name}}"
    name = f"frontend:{DOMAIN}"
    requires_auth = False

    async def get(self, request, file_name):
        target = (FRONTEND_DIR / file_name).resolve()
        if target.parent != FRONTEND_DIR.resolve() or not target.is_file():
            return web.Response(status=404)
        return web.FileResponse(target)


class BleAreaAPI(HomeAssistantView):
    url = f"/api/{DOMAIN}/state"
    name = f"api:{DOMAIN}:state"
    requires_auth = True

    async def get(self, request):
        return web.json_response(_state_payload(request.app["hass"]))

    async def post(self, request):
        hass = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            return web.Response(status=400, text="Bad JSON")

        action = str(body.get("action") or "").strip().lower()
        bucket = hass.data.get(DOMAIN, {})
        mgr: WalkSessionManager | None = bucket.get("walk_sessions")

        if action == "start":
            if not mgr:
                return web.Response(status=503, text="Walk manager not ready")
            try:
                mgr.start(
                    body.get("zone"),
                    body.get("device"),
                    floor=body.get("floor"),
                    append=bool(body.get("append", True)),
                )
            except ValueError as e:
                return web.Response(status=400, text=str(e))
            return web.json_response(_state_payload(hass))

        if action == "stop":
            dev = str(body.get("device") or "").strip()
            if not dev:
                return web.Response(status=400, text="device is required")
            res = await _stop_walk_and_save(hass, dev)
            if res is None:
                return web.Response(status=404, text="No active walk for device")
            return web.json_response({"result": res, **_state_payload(hass)})

        if action == "clear":
            zone = str(body.get("zone") or "").strip()
            if not zone:
                return web.Response(status=400, text="zone is required")
            data = copy.deepcopy(get_data(hass))
            if data["zones"].pop(zone, None) is not None:
                await save_data(hass, data)
            return web.json_response(_state_payload(hass))

        if action == "rename_device":
            dev = str(body.get("device") or "").strip()
            alias = str(body.get("alias") or "").strip()
            if not dev:
                return web.Response(status=400, text="device is required")
            data = copy.deepcopy(get_data(hass))
            if alias:
                data["device_aliases"][dev] = alias
            else:
                data["device_aliases"].pop(dev, None)
            await save_data(hass, data)
            apply_device_alias(hass, dev, alias)
            return web.json_response(_state_payload(hass))

        if action == "save_persons":
            persons_in = body.get("persons")
            if not isinstance(persons_in, dict):
                return web.Response(status=400, text="persons must be an object")
            data = copy.deepcopy(get_data(hass))
            data["persons"] = persons_in
            await save_data(hass, data)
            persons_rt: PersonTracker | None = bucket.get("persons")
            if persons_rt:
                persons_rt.tick(time.time())
            return web.json_response(_state_payload(hass))

        if action == "enable_bermuda":
            dev_id = str(body.get("device_id") or "").strip()
            if not dev_id:
                return web.Response(status=400, text="device_id is required")
            enabled = enable_bermuda_device(hass, dev_id)
            bucket.pop("bermuda_sensor_ids", None)
            return web.json_response({"enabled": enabled, **_state_payload(hass)})

        return web.Response(status=400, text=f"Unknown action: {action}")


async def _tracking_loop(hass: HomeAssistant) -> None:
    bucket = hass.data[DOMAIN]
    mgr: WalkSessionManager = bucket["walk_sessions"]
    tracker: FingerprintTracker = bucket["fp_tracker"]
    live: dict = bucket["live"]

    while True:
        try:
            sensor_ids = _bermuda_distance_sensor_ids(hass)
            by_dev = _collect_distances(hass, sensor_ids)
            zones = get_data(hass).get("zones") or {}
            now_ts = time.time()

            for dev, dists in by_dev.items():
                mgr.record(dev, dists, now=now_ts)
                if zones:
                    res = tracker.update(dev, zones, dists)
                    zone = res["zone"]
                    scores = res.get("scores") or {}
                    nearest = max(scores, key=scores.get) if scores else "unknown"
                    floor_name = (zones.get(zone) or {}).get("floor") or DEFAULT_FLOOR_NAME
                    live[dev] = {"zone": zone, "conf": res["confidence"], "updated": now_ts}
                    _update_sensor_state(
                        hass,
                        f"sensor.{dev}_ble_area",
                        zone,
                        {"confidence": res["confidence"], "min_dist": res["min_dist"], "floor": floor_name},
                    )
                    _update_sensor_state(hass, f"sensor.{dev}_ble_nearest_area", nearest)
                else:
                    live[dev] = {"zone": "unknown", "conf": 0.0, "updated": now_ts}
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _LOGGER.warning("BLE Area tracking tick failed: %s", e)

        await asyncio.sleep(WALK_POLL_SECS if mgr.status() else NORMAL_POLL_SECS)


def _register_services(hass: HomeAssistant) -> None:
    def _resolve_device(call) -> str | None:
        dev = str(call.data.get("device") or "").strip()
        if dev:
            return dev
        pid = str(call.data.get("person") or "").strip()
        if pid:
            trackers = (get_data(hass).get("persons") or {}).get(pid, {}).get("trackers") or []
            if trackers:
                return str(trackers[0]["key"])
        return None

    async def _start(call):
        mgr: WalkSessionManager = hass.data[DOMAIN]["walk_sessions"]
        zone = str(call.data.get("zone") or "").strip()
        dev = _resolve_device(call)
        if not zone or not dev:
            raise ValueError("zone and device (or person with tracker) are required")
        mgr.start(zone, dev, floor=call.data.get("floor"), append=bool(call.data.get("append", True)))

    async def _stop(call):
        mgr: WalkSessionManager = hass.data[DOMAIN]["walk_sessions"]
        dev = _resolve_device(call)
        zone = str(call.data.get("zone") or "").strip()
        devs = [dev] if dev else (mgr.active_for_zone(zone) if zone else [])
        for d in devs:
            await _stop_walk_and_save(hass, d)

    async def _clear(call):
        zone = str(call.data.get("zone") or "").strip()
        if not zone:
            return
        data = copy.deepcopy(get_data(hass))
        if data["zones"].pop(zone, None) is not None:
            await save_data(hass, data)

    for name, fn in (
        ("zone_calibration_start", _start),
        ("zone_calibration_stop", _stop),
        ("zone_calibration_clear", _clear),
    ):
        if not hass.services.has_service(DOMAIN, name):
            hass.services.async_register(DOMAIN, name, fn)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    return True


async def async_setup_entry(hass: HomeAssistant, entry) -> bool:
    bucket = hass.data.setdefault(DOMAIN, {})
    await load_data(hass)
    bucket.setdefault("walk_sessions", WalkSessionManager())
    bucket.setdefault("fp_tracker", FingerprintTracker())
    bucket.setdefault("live", {})

    if not bucket.get("views_registered"):
        hass.http.register_view(BleAreaFrontendView())
        hass.http.register_view(BleAreaAPI())
        bucket["views_registered"] = True

    if entry.options.get(OPTION_SHOW_SIDEBAR_PANEL, True):
        if DOMAIN in hass.data.get("frontend_panels", {}):
            async_remove_panel(hass, DOMAIN)
        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=DOMAIN,
            webcomponent_name="ble-area-panel",
            module_url=f"/{DOMAIN}/ble-area-panel.js",
            sidebar_title="BLE Areas",
            sidebar_icon="mdi:floor-plan",
            require_admin=False,
            embed_iframe=False,
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    persons = PersonTracker(hass)
    bucket["persons"] = persons
    persons.start(entry)

    old_task = bucket.pop("loop_task", None)
    if old_task:
        old_task.cancel()
    bucket["loop_task"] = entry.async_create_background_task(
        hass, _tracking_loop(hass), name=f"{DOMAIN}_tracking"
    )

    old_unsub = bucket.pop("_auto_dist_unsub", None)
    if old_unsub:
        old_unsub()
    bucket["_auto_dist_unsub"] = setup_auto_enable(hass)

    old_cache_unsub = bucket.pop("_sensor_cache_unsub", None)
    if old_cache_unsub:
        old_cache_unsub()

    def _invalidate_sensor_cache(event):
        eid = str((event.data or {}).get("entity_id") or "")
        old_eid = str((event.data or {}).get("old_entity_id") or "")
        if "_distance_to_" in eid or "_distance_to_" in old_eid:
            bucket.pop("bermuda_sensor_ids", None)

    bucket["_sensor_cache_unsub"] = hass.bus.async_listen("entity_registry_updated", _invalidate_sensor_cache)

    _register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry) -> bool:
    bucket = hass.data.get(DOMAIN, {})
    task = bucket.pop("loop_task", None)
    if task:
        task.cancel()
    persons = bucket.pop("persons", None)
    if persons:
        persons.stop()
    for k in ("_sensor_unsub", "_auto_dist_unsub", "_sensor_cache_unsub"):
        unsub = bucket.pop(k, None)
        if unsub:
            unsub()
    if DOMAIN in hass.data.get("frontend_panels", {}):
        async_remove_panel(hass, DOMAIN)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
