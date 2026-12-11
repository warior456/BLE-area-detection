"""BLE Area Detection: map-free walk-calibrated BLE room/area tracking."""
from __future__ import annotations

import asyncio
import copy
import logging
from pathlib import Path
import time
import uuid as uuid_lib

from aiohttp import web
from homeassistant.components import panel_custom
from homeassistant.components.frontend import async_remove_panel
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .ble_scanner import BleScannerEngine
from .const import (
    CONF_IRK_DEVICES,
    DEFAULT_WALK_SAMPLE_WINDOW_S,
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
from .fingerprinting import (
    DEFAULT_FLOOR_NAME,
    FingerprintTracker,
    WalkSessionManager,
    aggregate_spot_samples,
    compute_spot_offset,
    merge_walk_samples,
    zone_quality,
)
from .identity import (
    IdentityResolver,
    canonical_ibeacon_key,
    canonical_mac_key,
    normalize_mac,
)
from .models import BleAreaConfigEntry, BleAreaRuntimeData, get_runtime
from .persons import KINDS, PersonTracker
from .sensor import (
    apply_device_alias,
    ensure_person_sensors,
    ensure_zone_sensors,
    prune_person_sensors,
    remove_tracked_sensors,
    remove_zone_sensor,
    sync_tracked_sensors,
    tracked_device_name,
)
from .storage import DEFAULT_BLE_CONFIG, get_data, load_data, save_data

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
FRONTEND_DIR = Path(__file__).parent / "frontend"


def _effective_ble_config(hass) -> dict:
    bucket = get_runtime(hass) or {}
    data_cfg = (get_data(hass).get("ble_config") or {})
    entry = bucket.get("config_entry")
    opts = getattr(entry, "options", {}) if entry is not None else {}
    merged = dict(DEFAULT_BLE_CONFIG)
    merged.update({k: v for k, v in data_cfg.items() if v is not None})
    for key in (
        OPTION_POLL_INTERVAL,
        OPTION_WALK_POLL_INTERVAL,
        OPTION_STALE_TIMEOUT,
        OPTION_SMOOTHING_WINDOW,
        OPTION_AGGREGATION_MODE,
        OPTION_RSSI_FILTER,
        OPTION_UNKNOWN_THRESHOLD,
    ):
        if key in opts and opts[key] is not None:
            merged[key] = opts[key]
    return merged


def _update_sensor_state(hass, cache_key: str, state: str, attrs: dict | None = None) -> None:
    rt = get_runtime(hass)
    sensors = (rt.get("sensors") if rt is not None else None) or {}
    ent = sensors.get(cache_key)
    if ent is None:
        return
    if ent._state == state and (attrs is None or ent._attrs == attrs):
        return
    ent._state = state
    if attrs is not None:
        ent._attrs = attrs
    if getattr(ent, "hass", None) is not None:
        ent.async_write_ha_state()


async def _save_walk_samples(
    hass,
    session: dict,
    *,
    zone_override: str | None = None,
    floor_override: str | None = None,
    append_override: bool | None = None,
) -> dict:
    bucket = get_runtime(hass) or {}
    zone = str(zone_override or session["zone"]).strip() or session["zone"]
    floor = str(floor_override or session["floor"]).strip() or DEFAULT_FLOOR_NAME
    append = session["append"] if append_override is None else bool(append_override)
    data = copy.deepcopy(get_data(hass))
    entry = merge_walk_samples(
        data,
        zone,
        session["samples"],
        floor=floor,
        append=append,
    )
    await save_data(hass, data)
    ensure_zone_sensors(hass)
    tracker: FingerprintTracker | None = bucket.get("fp_tracker")
    model = tracker.get_cached_model() if tracker else None
    if tracker and tracker.needs_training(data["zones"]):
        tracker.start_background_training(hass, data["zones"])
    return {
        "zone": zone,
        "device": session["device"],
        "floor": floor,
        "added_samples": len(session["samples"]),
        "total_samples": len(entry["samples"]),
        "quality": zone_quality(data["zones"], zone, model=model),
    }


async def _stop_walk_and_save(hass, device: str) -> dict | None:
    bucket = get_runtime(hass) or {}
    mgr: WalkSessionManager | None = bucket.get("walk_sessions")
    if not mgr:
        return None
    session = mgr.stop(device)
    if not session:
        return None
    return await _save_walk_samples(hass, session)


def _state_payload(hass) -> dict:
    bucket = get_runtime(hass) or {}
    data = get_data(hass)
    zones = data.get("zones") or {}
    tracked = data.get("tracked_devices") or {}
    offsets = data.get("device_offsets") or {}
    mgr: WalkSessionManager | None = bucket.get("walk_sessions")
    tracker: FingerprintTracker | None = bucket.get("fp_tracker")
    persons_rt: PersonTracker | None = bucket.get("persons")
    resolver: IdentityResolver | None = bucket.get("resolver")
    engine: BleScannerEngine | None = bucket.get("scanner_engine")
    live_map = bucket.get("live") or {}
    cfg = _effective_ble_config(hass)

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

    devices_set = set(tracked.keys())
    if mgr:
        for s in mgr.status():
            if s.get("device"):
                devices_set.add(s["device"])
    devices = sorted(devices_set)

    aliases = dict(data.get("device_aliases") or {})
    for d in devices:
        if d not in aliases:
            ha_name = tracked_device_name(hass, d)
            if ha_name:
                aliases[d] = ha_name

    model = tracker.get_cached_model() if (tracker and zones) else None
    if tracker and zones and tracker.needs_training(zones):
        tracker.start_background_training(hass, zones)
    zones_out = [
        {
            "name": zn,
            "floor": zd.get("floor") or DEFAULT_FLOOR_NAME,
            "quality": zone_quality(zones, zn, model=model),
        }
        for zn, zd in sorted(zones.items(), key=lambda kv: kv[0].lower())
    ]

    now_mono = time.monotonic()
    online_scanners = engine.online_scanners() if engine else None
    device_timeouts = data.get("device_timeouts") or {}
    live_out = {}
    for d in devices:
        dev_stale = float((device_timeouts.get(d) or {}).get("stale_timeout") or cfg["stale_timeout"])
        rssi_map = (
            engine.get_device_rssi(
                d,
                window_s=float(cfg["smoothing_window"]),
                stale_timeout=dev_stale,
                aggregation_mode=str(cfg["aggregation_mode"]),
                now_mono=now_mono,
            )
            if engine
            else {}
        )
        if not rssi_map:
            continue
        rec = live_map.get(d)
        if rec and rec.get("zone"):
            match = {"zone": rec["zone"], "confidence": rec.get("conf", 1.0)}
        elif model:
            match = model.predict(
                rssi_map,
                online_scanners=online_scanners,
                unknown_threshold=float(cfg["unknown_threshold"]),
                device_offset=float(offsets.get(d, 0.0)),
            )
        else:
            match = None
        live_out[d] = {"rssi": rssi_map, "match": match}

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

    private_ble_list = []
    if resolver:
        for k, meta in sorted(resolver.irk_entries.items(), key=lambda kv: str(kv[1].get("name") or "").lower()):
            private_ble_list.append({
                "key": k,
                "name": meta["name"],
                "tracked": k in tracked,
            })

    nearby = engine.get_nearby_devices(rssi_filter=int(cfg["rssi_filter"]), now_mono=now_mono) if engine else []
    scanners = engine.scanner_health_list() if engine else []
    pending_walks = {
        dev: {
            "device": dev,
            "zone": sess["zone"],
            "floor": sess["floor"],
            "append": sess["append"],
            "sample_count": len(sess["samples"]),
            "receivers_seen": len({r for s in sess["samples"] for r in s.get("rssi", {})}),
        }
        for dev, sess in (bucket.get("pending_walks") or {}).items()
    }
    needs_recalibration = bool(zones_out) and not any(
        (z.get("quality") or {}).get("samples", 0) > 0 for z in zones_out
    )

    return {
        "zones": zones_out,
        "zone_choices": zone_choices,
        "floors": floors,
        "devices": devices,
        "tracked_devices": tracked,
        "device_aliases": aliases,
        "device_offsets": offsets,
        "device_timeouts": device_timeouts,
        "ignored_scanners": data.get("ignored_scanners") or [],
        "training": tracker.training_status() if tracker else None,
        "spot_reference": data.get("spot_reference"),
        "spot_capture": (
            {
                "mode": bucket["spot_capture"]["mode"],
                "device": bucket["spot_capture"]["device"],
                "collected": len(bucket["spot_capture"]["samples"]),
                "target": bucket["spot_capture"]["target"],
            }
            if bucket.get("spot_capture")
            else None
        ),
        "spot_last_result": bucket.get("spot_last_result"),
        "needs_recalibration": needs_recalibration,
        "sessions": mgr.status() if mgr else [],
        "pending_walks": pending_walks,
        "live": live_out,
        "private_ble_devices": private_ble_list,
        "nearby_devices": nearby,
        "scanners": scanners,
        "ble_config": cfg,
        "persons": {
            "people": people,
            "configured": data.get("persons") or {},
            "status": persons_rt.status if persons_rt else {},
            "kinds": list(KINDS),
            "charging": charging,
        },
    }


class BleAreaAPI(HomeAssistantView):
    url = f"/api/{DOMAIN}/state"
    name = f"api:{DOMAIN}:state"
    requires_auth = True

    async def get(self, request):
        user = request.get("hass_user")
        if user is not None and not getattr(user, "is_admin", False):
            return web.Response(status=403, text="Admin access required")
        try:
            return web.json_response(_state_payload(request.app["hass"]))
        except Exception as e:
            _LOGGER.exception("BLE Area state GET failed: %s", e)
            return web.Response(status=500, text="Internal server error")

    async def post(self, request):
        user = request.get("hass_user")
        if user is not None and not getattr(user, "is_admin", False):
            return web.Response(status=403, text="Admin access required")
        hass = request.app["hass"]
        try:
            body = await request.json()
        except Exception:
            return web.Response(status=400, text="Bad JSON")

        action = str(body.get("action") or "").strip().lower()
        bucket = get_runtime(hass)
        if bucket is None:
            return web.Response(status=503, text="Integration not loaded")
        mgr: WalkSessionManager | None = bucket.get("walk_sessions")
        resolver: IdentityResolver | None = bucket.get("resolver")
        engine: BleScannerEngine | None = bucket.get("scanner_engine")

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

        if action == "stop_preview":
            dev = str(body.get("device") or "").strip()
            if not dev:
                return web.Response(status=400, text="device is required")
            if not mgr:
                return web.Response(status=503, text="Walk manager not ready")
            session = mgr.stop(dev)
            if session is None:
                return web.Response(status=404, text="No active walk for device")
            pending = bucket.setdefault("pending_walks", {})
            pending[dev] = session
            return web.json_response(_state_payload(hass))

        if action == "confirm_walk":
            dev = str(body.get("device") or "").strip()
            pending = bucket.get("pending_walks") or {}
            session = pending.pop(dev, None)
            if session is None:
                return web.Response(status=404, text="No pending walk for device")
            res = await _save_walk_samples(
                hass,
                session,
                zone_override=body.get("zone"),
                floor_override=body.get("floor"),
                append_override=body.get("append"),
            )
            return web.json_response({"result": res, **_state_payload(hass)})

        if action == "discard_walk":
            dev = str(body.get("device") or "").strip()
            (bucket.get("pending_walks") or {}).pop(dev, None)
            return web.json_response(_state_payload(hass))

        if action == "clear":
            zone = str(body.get("zone") or "").strip()
            if not zone:
                return web.Response(status=400, text="zone is required")
            data = copy.deepcopy(get_data(hass))
            if data["zones"].pop(zone, None) is not None:
                await save_data(hass, data)
                remove_zone_sensor(hass, zone)
                tracker: FingerprintTracker | None = bucket.get("fp_tracker")
                if tracker is not None:
                    has_remaining = any(
                        isinstance(zd, dict) and zd.get("samples")
                        for zd in data["zones"].values()
                    )
                    if not has_remaining:
                        tracker.clear_model()
                    elif tracker.needs_training(data["zones"]):
                        tracker.start_background_training(hass, data["zones"])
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
            ensure_person_sensors(hass)
            prune_person_sensors(hass)
            persons_rt: PersonTracker | None = bucket.get("persons")
            if persons_rt:
                persons_rt.tick(time.time())
            return web.json_response(_state_payload(hass))

        if action == "track_private_ble":
            key = str(body.get("key") or "").strip()
            if not resolver or key not in resolver.irk_entries:
                return web.Response(status=404, text="Private BLE device not found")
            meta = resolver.irk_entries[key]
            data = copy.deepcopy(get_data(hass))
            data["tracked_devices"][key] = {
                "key": key,
                "type": "private_ble",
                "name": meta["name"],
            }
            await save_data(hass, data)
            resolver.sync_tracked_devices(data["tracked_devices"])
            sync_tracked_sensors(hass)
            return web.json_response(_state_payload(hass))

        if action == "add_ibeacon":
            raw_uuid = str(body.get("uuid") or "").strip()
            try:
                norm_uuid = str(uuid_lib.UUID(raw_uuid)).lower()
                major = int(body.get("major"))
                minor = int(body.get("minor"))
            except Exception:
                return web.Response(status=400, text="Valid UUID, major, and minor are required")
            if not (0 <= major <= 65535 and 0 <= minor <= 65535):
                return web.Response(status=400, text="major/minor must be 0..65535")
            key = canonical_ibeacon_key(norm_uuid, major, minor)
            name = str(body.get("name") or f"iBeacon {major}:{minor}").strip()
            data = copy.deepcopy(get_data(hass))
            data["tracked_devices"][key] = {
                "key": key,
                "type": "ibeacon",
                "uuid": norm_uuid,
                "major": major,
                "minor": minor,
                "name": name,
            }
            await save_data(hass, data)
            if resolver:
                resolver.sync_tracked_devices(data["tracked_devices"])
            sync_tracked_sensors(hass)
            return web.json_response(_state_payload(hass))

        if action == "add_mac":
            mac = normalize_mac(body.get("mac"))
            if not mac:
                return web.Response(status=400, text="Valid MAC address (AA:BB:CC:DD:EE:FF) is required")
            key = canonical_mac_key(mac)
            name = str(body.get("name") or mac).strip()
            data = copy.deepcopy(get_data(hass))
            data["tracked_devices"][key] = {
                "key": key,
                "type": "mac",
                "mac": mac,
                "name": name,
            }
            await save_data(hass, data)
            if resolver:
                resolver.sync_tracked_devices(data["tracked_devices"])
            sync_tracked_sensors(hass)
            return web.json_response(_state_payload(hass))

        if action == "untrack_device":
            key = str(body.get("device") or "").strip()
            if not key:
                return web.Response(status=400, text="device is required")
            data = copy.deepcopy(get_data(hass))
            data["tracked_devices"].pop(key, None)
            data["device_offsets"].pop(key, None)
            (data.get("device_timeouts") or {}).pop(key, None)
            await save_data(hass, data)
            (bucket.get("live") or {}).pop(key, None)
            remove_tracked_sensors(hass, key)
            if resolver:
                resolver.sync_tracked_devices(data["tracked_devices"])
            return web.json_response(_state_payload(hass))

        if action == "toggle_scanner":
            source = str(body.get("source") or "").strip()
            if not source:
                return web.Response(status=400, text="source is required")
            ignored = bool(body.get("ignored", True))
            data = copy.deepcopy(get_data(hass))
            cur = {str(s) for s in (data.get("ignored_scanners") or []) if s}
            if ignored:
                cur.add(source)
            else:
                cur.discard(source)
            data["ignored_scanners"] = sorted(cur)
            await save_data(hass, data)
            if engine:
                engine.set_ignored_scanners(data["ignored_scanners"])
            return web.json_response(_state_payload(hass))

        if action == "set_device_timeouts":
            dev = str(body.get("device") or "").strip()
            if not dev:
                return web.Response(status=400, text="device is required")
            data = copy.deepcopy(get_data(hass))
            timeouts = data.setdefault("device_timeouts", {})
            entry_to: dict[str, float] = {}
            raw_stale = body.get("stale_timeout")
            raw_away = body.get("away_timeout")
            try:
                if raw_stale not in (None, ""):
                    entry_to["stale_timeout"] = round(min(300.0, max(5.0, float(raw_stale))), 1)
                if raw_away not in (None, ""):
                    entry_to["away_timeout"] = round(min(3600.0, max(5.0, float(raw_away))), 1)
            except (TypeError, ValueError):
                return web.Response(status=400, text="Timeouts must be numbers")
            if entry_to:
                timeouts[dev] = entry_to
            else:
                timeouts.pop(dev, None)
            await save_data(hass, data)
            return web.json_response(_state_payload(hass))

        if action == "set_spot_reference":
            dev = str(body.get("device") or "").strip()
            if not dev:
                bucket.pop("spot_capture", None)
                data = copy.deepcopy(get_data(hass))
                data["spot_reference"] = None
                await save_data(hass, data)
                return web.json_response(_state_payload(hass))
            if not engine:
                return web.Response(status=503, text="Scanner engine not ready")
            target_samples = max(1, min(50, int(body.get("samples") or 10)))
            if target_samples > 1:
                bucket["spot_last_result"] = None
                bucket["spot_capture"] = {
                    "mode": "ref",
                    "device": dev,
                    "target": target_samples,
                    "samples": [],
                    "last_fp": None,
                    "last_mono": 0.0,
                }
                return web.json_response(_state_payload(hass))
            cfg = _effective_ble_config(hass)
            rssi = engine.get_device_rssi(
                dev,
                window_s=float(cfg["smoothing_window"]),
                stale_timeout=float(cfg["stale_timeout"]),
                aggregation_mode=str(cfg["aggregation_mode"]),
            )
            if not rssi:
                return web.Response(status=400, text="No live signal for reference device at this spot")
            data = copy.deepcopy(get_data(hass))
            data["spot_reference"] = {"device": dev, "rssi": rssi, "sample_count": 1, "ts": time.time()}
            await save_data(hass, data)
            return web.json_response(_state_payload(hass))

        if action == "calibrate_spot_offset":
            dev = str(body.get("device") or "").strip()
            if not dev:
                return web.Response(status=400, text="device is required")
            data = copy.deepcopy(get_data(hass))
            ref = data.get("spot_reference")
            if not isinstance(ref, dict) or not ref.get("rssi"):
                return web.Response(status=400, text="Set a reference device at the spot first")
            if not engine:
                return web.Response(status=503, text="Scanner engine not ready")
            target_samples = max(1, min(50, int(body.get("samples") or 10)))
            if target_samples > 1:
                bucket["spot_last_result"] = None
                bucket["spot_capture"] = {
                    "mode": "target",
                    "device": dev,
                    "target": target_samples,
                    "samples": [],
                    "last_fp": None,
                    "last_mono": 0.0,
                }
                return web.json_response(_state_payload(hass))
            cfg = _effective_ble_config(hass)
            rssi = engine.get_device_rssi(
                dev,
                window_s=float(cfg["smoothing_window"]),
                stale_timeout=float(cfg["stale_timeout"]),
                aggregation_mode=str(cfg["aggregation_mode"]),
            )
            if not rssi:
                return web.Response(status=400, text="No live signal for target device at this spot")
            offset = compute_spot_offset(ref["rssi"], rssi)
            if offset is None:
                return web.Response(status=400, text="No overlapping scanners between reference and target device")
            data["device_offsets"][dev] = offset
            await save_data(hass, data)
            return web.json_response({"offset": offset, **_state_payload(hass)})

        if action == "cancel_spot_capture":
            bucket.pop("spot_capture", None)
            return web.json_response(_state_payload(hass))

        if action == "clear_spot_offset":
            dev = str(body.get("device") or "").strip()
            data = copy.deepcopy(get_data(hass))
            data["device_offsets"].pop(dev, None)
            await save_data(hass, data)
            return web.json_response(_state_payload(hass))

        if action == "save_ble_config":
            cfg_in = body.get("ble_config")
            if not isinstance(cfg_in, dict):
                return web.Response(status=400, text="ble_config must be an object")
            data = copy.deepcopy(get_data(hass))
            cur = dict(data.get("ble_config") or DEFAULT_BLE_CONFIG)
            for k, lo, hi in (
                ("poll_interval", 0.25, 10.0),
                ("walk_poll_interval", 0.1, 2.0),
                ("stale_timeout", 5.0, 120.0),
                ("smoothing_window", 0.5, 15.0),
                ("unknown_threshold", 1.0, 6.0),
            ):
                if k in cfg_in:
                    cur[k] = min(hi, max(lo, float(cfg_in[k])))
            if "rssi_filter" in cfg_in:
                cur["rssi_filter"] = min(-40, max(-105, int(cfg_in["rssi_filter"])))
            if cfg_in.get("aggregation_mode") in ("weighted_median", "median", "mean"):
                cur["aggregation_mode"] = cfg_in["aggregation_mode"]
            data["ble_config"] = cur
            await save_data(hass, data)
            entry = bucket.get("config_entry")
            if entry is not None:
                hass.config_entries.async_update_entry(
                    entry, options={**dict(entry.options or {}), **cur}
                )
            return web.json_response(_state_payload(hass))

        return web.Response(status=400, text=f"Unknown action: {action}")


async def _tracking_loop(hass: HomeAssistant) -> None:
    bucket = get_runtime(hass)
    if bucket is None:
        return
    mgr: WalkSessionManager = bucket["walk_sessions"]
    tracker: FingerprintTracker = bucket["fp_tracker"]
    live: dict = bucket["live"]
    engine: BleScannerEngine = bucket["scanner_engine"]

    while True:
        cfg = _effective_ble_config(hass)
        try:
            now_mono = time.monotonic()
            now_ts = time.time()
            stale_timeout = float(cfg["stale_timeout"])
            smooth_win = float(cfg["smoothing_window"])
            agg_mode = str(cfg["aggregation_mode"])
            rssi_filter = int(cfg["rssi_filter"])
            unknown_thresh = float(cfg["unknown_threshold"])

            engine.poll(stale_timeout=stale_timeout, rssi_filter=rssi_filter, now_mono=now_mono)

            data = get_data(hass)
            zones = data.get("zones") or {}
            has_samples = any(isinstance(zd, dict) and zd.get("samples") for zd in zones.values())
            if has_samples and tracker.needs_training(zones):
                await tracker.async_ensure_model(hass, zones)
            tracked = data.get("tracked_devices") or {}
            offsets = data.get("device_offsets") or {}
            device_timeouts = data.get("device_timeouts") or {}
            online_scanners = engine.online_scanners()
            active_sessions = {s["device"] for s in mgr.status(now_ts)}

            for dev in list(tracked.keys()) + [d for d in active_sessions if d not in tracked]:
                offset = float(offsets.get(dev, 0.0))
                dev_to = device_timeouts.get(dev) or {}
                dev_stale = float(dev_to.get("stale_timeout") or stale_timeout)
                dev_away = float(dev_to.get("away_timeout") or 0.0)
                if dev in active_sessions:
                    sample_win = min(DEFAULT_WALK_SAMPLE_WINDOW_S, smooth_win)
                    sample_rssi = engine.get_device_rssi(
                        dev,
                        window_s=sample_win,
                        stale_timeout=dev_stale,
                        aggregation_mode=agg_mode,
                        now_mono=now_mono,
                    )
                    mgr.record(dev, sample_rssi, now=now_ts, device_offset=offset)

                rssi_map = engine.get_device_rssi(
                    dev,
                    window_s=smooth_win,
                    stale_timeout=dev_stale,
                    aggregation_mode=agg_mode,
                    now_mono=now_mono,
                )
                if not rssi_map:
                    if dev_away > 0:
                        prev_live = live.get(dev)
                        last_seen = prev_live.get("last_seen") if isinstance(prev_live, dict) else None
                        if last_seen is not None and (now_ts - last_seen) >= dev_away:
                            tracker.clear_entity(dev)
                            live[dev] = {
                                "zone": "unknown",
                                "conf": 0.0,
                                "updated": last_seen,
                                "last_seen": last_seen,
                                "away": True,
                            }
                            _update_sensor_state(
                                hass,
                                f"sensor.{dev}_ble_area",
                                "unknown",
                                {"confidence": 0.0, "away": True},
                            )
                            _update_sensor_state(hass, f"sensor.{dev}_ble_nearest_area", "unknown")
                    continue

                if has_samples:
                    res = tracker.update(
                        dev,
                        zones,
                        rssi_map,
                        online_scanners=online_scanners,
                        unknown_threshold=unknown_thresh,
                        device_offset=offset,
                        allow_sync_train=False,
                    )
                    zone = res["zone"]
                    scores = res.get("scores") or {}
                    nearest = max(scores, key=scores.get) if scores else "unknown"
                    floor_name = (zones.get(zone) or {}).get("floor") or DEFAULT_FLOOR_NAME
                    live[dev] = {"zone": zone, "conf": res["confidence"], "updated": now_ts, "last_seen": now_ts}
                    _update_sensor_state(
                        hass,
                        f"sensor.{dev}_ble_area",
                        zone,
                        {"confidence": res["confidence"], "min_dist": res["min_dist"], "floor": floor_name},
                    )
                    _update_sensor_state(hass, f"sensor.{dev}_ble_nearest_area", nearest)
                else:
                    live[dev] = {"zone": "unknown", "conf": 0.0, "updated": now_ts, "last_seen": now_ts}

            spot_cap = bucket.get("spot_capture")
            if spot_cap:
                sdev = spot_cap["device"]
                sample_win = min(DEFAULT_WALK_SAMPLE_WINDOW_S, smooth_win)
                s_rssi = engine.get_device_rssi(
                    sdev,
                    window_s=sample_win,
                    stale_timeout=stale_timeout,
                    aggregation_mode=agg_mode,
                    now_mono=now_mono,
                )
                if s_rssi:
                    fp_sig = tuple(sorted((k, round(float(v), 1)) for k, v in s_rssi.items()))
                    if fp_sig != spot_cap["last_fp"] or (now_mono - spot_cap["last_mono"]) >= 1.0:
                        spot_cap["samples"].append(s_rssi)
                        spot_cap["last_fp"] = fp_sig
                        spot_cap["last_mono"] = now_mono
                if len(spot_cap["samples"]) >= spot_cap["target"]:
                    agg_rssi = aggregate_spot_samples(spot_cap["samples"])
                    data_upd = copy.deepcopy(get_data(hass))
                    if spot_cap["mode"] == "ref":
                        data_upd["spot_reference"] = {
                            "device": sdev,
                            "rssi": agg_rssi,
                            "sample_count": len(spot_cap["samples"]),
                            "ts": now_ts,
                        }
                        await save_data(hass, data_upd)
                        bucket["spot_last_result"] = {
                            "mode": "ref",
                            "device": sdev,
                            "samples": len(spot_cap["samples"]),
                            "scanners": len(agg_rssi),
                            "ts": now_ts,
                        }
                    else:
                        ref = data_upd.get("spot_reference") or {}
                        offset = compute_spot_offset(ref.get("rssi") or {}, agg_rssi)
                        if offset is None:
                            bucket["spot_last_result"] = {
                                "mode": "target",
                                "device": sdev,
                                "error": "No overlapping scanners between reference and target device",
                                "ts": now_ts,
                            }
                        else:
                            data_upd["device_offsets"][sdev] = offset
                            await save_data(hass, data_upd)
                            bucket["spot_last_result"] = {
                                "mode": "target",
                                "device": sdev,
                                "offset": offset,
                                "samples": len(spot_cap["samples"]),
                                "ts": now_ts,
                            }
                    bucket.pop("spot_capture", None)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _LOGGER.warning("BLE Area tracking tick failed: %s", e)

        fast_poll = bool(mgr.status() or bucket.get("spot_capture"))
        interval = float(cfg["walk_poll_interval"]) if fast_poll else float(cfg["poll_interval"])
        await asyncio.sleep(max(0.1, interval))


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
        rt = get_runtime(hass)
        mgr: WalkSessionManager | None = rt.get("walk_sessions") if rt is not None else None
        if not mgr:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="integration_not_loaded",
            )
        zone = str(call.data.get("zone") or "").strip()
        if not zone:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="zone_required",
            )
        dev = _resolve_device(call)
        if not dev:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="device_or_person_required",
            )
        mgr.start(zone, dev, floor=call.data.get("floor"), append=bool(call.data.get("append", True)))

    async def _stop(call):
        rt = get_runtime(hass)
        mgr: WalkSessionManager | None = rt.get("walk_sessions") if rt is not None else None
        if not mgr:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="integration_not_loaded",
            )
        dev = _resolve_device(call)
        zone = str(call.data.get("zone") or "").strip()
        if not dev and not zone:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="device_person_or_zone_required",
            )
        devs = [dev] if dev else mgr.active_for_zone(zone)
        if not devs:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_active_walk_session",
            )
        for d in devs:
            await _stop_walk_and_save(hass, d)

    async def _clear(call):
        if get_runtime(hass) is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="integration_not_loaded",
            )
        zone = str(call.data.get("zone") or "").strip()
        if not zone:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="zone_required",
            )
        data = copy.deepcopy(get_data(hass))
        if data["zones"].pop(zone, None) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_zone",
                translation_placeholders={"zone": zone},
            )
        await save_data(hass, data)
        remove_zone_sensor(hass, zone)
        rt = get_runtime(hass)
        tracker: FingerprintTracker | None = rt.get("fp_tracker") if rt is not None else None
        if tracker is not None:
            has_remaining = any(
                isinstance(zd, dict) and zd.get("samples")
                for zd in data["zones"].values()
            )
            if not has_remaining:
                tracker.clear_model()
            elif tracker.needs_training(data["zones"]):
                tracker.start_background_training(hass, data["zones"])

    for name, fn in (
        ("zone_calibration_start", _start),
        ("zone_calibration_stop", _stop),
        ("zone_calibration_clear", _clear),
    ):
        if not hass.services.has_service(DOMAIN, name):
            hass.services.async_register(DOMAIN, name, fn)


_HTTP_REGISTERED_KEY = f"{DOMAIN}_http_registered"


async def _async_register_http(hass: HomeAssistant) -> None:
    """Register static frontend assets and API view once per Home Assistant instance."""
    http = getattr(hass, "http", None)
    if http is None:
        return
    hass_data = getattr(hass, "data", None)
    if isinstance(hass_data, dict) and hass_data.get(_HTTP_REGISTERED_KEY):
        return
    await http.async_register_static_paths(
        [StaticPathConfig(f"/{DOMAIN}", str(FRONTEND_DIR), cache_headers=False)]
    )
    http.register_view(BleAreaAPI())
    if isinstance(hass_data, dict):
        hass_data[_HTTP_REGISTERED_KEY] = True


async def _async_sync_sidebar_panel(hass: HomeAssistant, entry: BleAreaConfigEntry) -> None:
    """Register or remove the sidebar panel to match entry.options."""
    hass_data = getattr(hass, "data", None)
    panels = hass_data.get("frontend_panels", {}) if isinstance(hass_data, dict) else {}
    show_panel = entry.options.get(OPTION_SHOW_SIDEBAR_PANEL, True)
    if show_panel:
        if DOMAIN not in panels:
            await panel_custom.async_register_panel(
                hass,
                frontend_url_path=DOMAIN,
                webcomponent_name="ble-area-panel",
                module_url=f"/{DOMAIN}/ble-area-panel.js",
                sidebar_title="BLE Areas",
                sidebar_icon="mdi:floor-plan",
                require_admin=True,
                embed_iframe=False,
            )
    elif DOMAIN in panels:
        async_remove_panel(hass, DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    _register_services(hass)
    await _async_register_http(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BleAreaConfigEntry) -> bool:
    bucket = BleAreaRuntimeData(config_entry=entry)
    entry.runtime_data = bucket
    data = await load_data(hass)

    resolver = IdentityResolver()
    resolver.sync_irk_entries((entry.data or {}).get(CONF_IRK_DEVICES))
    resolver.sync_tracked_devices(data.get("tracked_devices") or {})
    bucket.resolver = resolver

    engine = BleScannerEngine(hass, resolver)
    engine.set_ignored_scanners(data.get("ignored_scanners") or [])
    bucket.scanner_engine = engine

    bucket.walk_sessions = WalkSessionManager()
    bucket.fp_tracker = FingerprintTracker()
    bucket.live = {}

    await _async_register_http(hass)
    await _async_sync_sidebar_panel(hass, entry)

    if hasattr(entry, "add_update_listener") and hasattr(entry, "async_on_unload"):
        entry.async_on_unload(entry.add_update_listener(_async_sync_sidebar_panel))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    persons = PersonTracker(hass)
    bucket.persons = persons
    persons.start(entry)

    bucket.loop_task = entry.async_create_background_task(
        hass, _tracking_loop(hass), name=f"{DOMAIN}_tracking"
    )

    @callback
    def _on_reg_update(event):
        engine.invalidate_registry_cache()
        if event.event_type == "device_registry_updated" and event.data.get("action") == "update":
            dev_id = event.data.get("device_id")
            if dev_id:
                try:
                    from homeassistant.helpers import device_registry as dr

                    dev = dr.async_get(hass).async_get(dev_id)
                    if dev:
                        for dom, ident in dev.identifiers or ():
                            if dom == DOMAIN:
                                cur = get_data(hass)
                                aliases = cur.get("device_aliases") or {}
                                ha_user_name = str(dev.name_by_user or "").strip()
                                if ha_user_name and aliases.get(ident) != ha_user_name:
                                    updated = copy.deepcopy(cur)
                                    updated["device_aliases"][ident] = ha_user_name
                                    hass.async_create_task(save_data(hass, updated))
                                break
                except Exception:
                    pass

    bucket._dev_reg_unsub = hass.bus.async_listen("device_registry_updated", _on_reg_update)
    bucket._area_reg_unsub = hass.bus.async_listen("area_registry_updated", _on_reg_update)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BleAreaConfigEntry) -> bool:
    bucket = getattr(entry, "runtime_data", None) or get_runtime(hass)
    if bucket is not None:
        task = bucket.pop("loop_task", None)
        if task:
            task.cancel()
        persons = bucket.pop("persons", None)
        if persons:
            persons.stop()
        fp_tracker = bucket.pop("fp_tracker", None)
        if fp_tracker and hasattr(fp_tracker, "stop_background_training"):
            fp_tracker.stop_background_training()
        for k in ("_dev_reg_unsub", "_area_reg_unsub"):
            unsub = bucket.pop(k, None)
            if unsub:
                unsub()
    if DOMAIN in hass.data.get("frontend_panels", {}):
        async_remove_panel(hass, DOMAIN)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: BleAreaConfigEntry, device_entry: Any
) -> bool:
    """Allow removing a device from the UI once it is no longer tracked."""
    rt = getattr(entry, "runtime_data", None) or get_runtime(hass)
    tracked = (rt.data or {}).get("tracked_devices", {}) if rt is not None else {}
    for dom, ident in getattr(device_entry, "identifiers", ()) or ():
        if dom == DOMAIN and ident in tracked:
            return False
    return True
