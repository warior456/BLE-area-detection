"""Sensors for BLE Area Detection (native habluetooth tracked devices & zones)."""
from __future__ import annotations

import logging
import re

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.util import slugify

from .const import DOMAIN
from .models import get_runtime
from .storage import get_data

_LOGGER = logging.getLogger(__name__)

SENSOR_KINDS = [
    ("ble_area", "Area"),
    ("ble_nearest_area", "Nearest Area"),
]


def alias_slug(text: str, fallback: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", str(slugify(text) or "").lower()).strip("_")
    return s or fallback


def tracked_device_name(hass, entity: str, *, include_ha_user_name: bool = True) -> str | None:
    """Resolve display name from HA device registry, tracked_devices, or IdentityResolver."""
    if include_ha_user_name:
        try:
            dev = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, entity)})
            if dev is not None and getattr(dev, "name_by_user", None):
                return str(dev.name_by_user).strip()
        except Exception:
            pass
    data = get_data(hass)
    tmeta = (data.get("tracked_devices") or {}).get(entity)
    if isinstance(tmeta, dict) and tmeta.get("name"):
        return str(tmeta["name"]).strip()
    rt = get_runtime(hass)
    resolver = rt.get("resolver") if rt is not None else None
    if resolver is not None:
        name = resolver.device_display_name(entity)
        if name:
            return str(name).strip()
    return None


def resolve_device_alias(hass, entity: str) -> str | None:
    """Explicit alias if configured, else tracked/private_ble device name."""
    aliases = get_data(hass).get("device_aliases") or {}
    explicit = aliases.get(entity)
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    return tracked_device_name(hass, entity)


def entity_target(hass, entity: str, suffix: str, label: str) -> tuple[str, str]:
    alias = resolve_device_alias(hass, entity)
    if alias:
        return f"sensor.{alias_slug(alias, entity)}_{suffix}", label
    return f"sensor.{entity}_{suffix}", label


def apply_device_alias(hass, entity: str, alias: str) -> None:
    """Rename a tracked device's HA sensors and device entry."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    rt = get_runtime(hass)
    sensors_cache = (rt.get("sensors") if rt is not None else None) or {}

    clean = str(alias or "").strip()
    effective = clean or tracked_device_name(hass, entity, include_ha_user_name=False) or entity
    target_slug = alias_slug(effective, entity)

    for suffix, label in SENSOR_KINDS:
        uid = f"{suffix}_{entity}"
        new_eid = f"sensor.{target_slug}_{suffix}"
        cached = sensors_cache.get(f"sensor.{entity}_{suffix}")
        if cached is not None:
            cached._attr_name = label
        entry_id = ent_reg.async_get_entity_id("sensor", DOMAIN, uid)
        if entry_id:
            kwargs: dict = {"name": None}
            if entry_id != new_eid:
                kwargs["new_entity_id"] = new_eid
            try:
                ent_reg.async_update_entity(entry_id, **kwargs)
                if cached is not None:
                    cached.entity_id = new_eid
            except ValueError:
                ent_reg.async_update_entity(entry_id, name=None)

    dev = dev_reg.async_get_device(identifiers={(DOMAIN, entity)})
    if dev is not None:
        dev_reg.async_update_device(dev.id, name=effective, name_by_user=None)


def get_tracked_device_keys(hass) -> list[str]:
    """Return all tracked canonical device keys."""
    data = get_data(hass)
    keys = set((data.get("tracked_devices") or {}).keys())
    return sorted(keys)


def ensure_sensors_for_entity(hass, entity: str, sensors_cache: dict, new_sensors: list) -> None:
    missing = [
        (suffix, label)
        for suffix, label in SENSOR_KINDS
        if f"sensor.{entity}_{suffix}" not in sensors_cache
    ]
    if not missing:
        return
    alias = resolve_device_alias(hass, entity)
    for suffix, label in missing:
        cache_key = f"sensor.{entity}_{suffix}"
        target_eid, _ = entity_target(hass, entity, suffix, label)
        sensor = BleAreaSensor(label, f"{suffix}_{entity}", target_eid, entity, alias=alias)
        sensors_cache[cache_key] = sensor
        new_sensors.append(sensor)


def sync_tracked_sensors(hass) -> None:
    """Ensure BleAreaSensor entities exist for all currently tracked devices."""
    bucket = get_runtime(hass)
    if bucket is None:
        return
    sensors_cache = bucket.setdefault("sensors", {})
    add_cb = bucket.get("_async_add_entities")
    new_sensors: list[BleAreaSensor] = []
    for entity in get_tracked_device_keys(hass):
        ensure_sensors_for_entity(hass, entity, sensors_cache, new_sensors)
    if new_sensors and callable(add_cb):
        add_cb(new_sensors, update_before_add=False)


def remove_tracked_sensors(hass, entity: str) -> None:
    """Remove cached sensors and HA entity registry entries for an untracked device."""
    rt = get_runtime(hass)
    sensors_cache = (rt.get("sensors") if rt is not None else None) or {}
    try:
        ent_reg = er.async_get(hass)
    except Exception:
        ent_reg = None
    for suffix, _label in SENSOR_KINDS:
        sensors_cache.pop(f"sensor.{entity}_{suffix}", None)
        if ent_reg is not None:
            eid = ent_reg.async_get_entity_id("sensor", DOMAIN, f"{suffix}_{entity}")
            if eid:
                ent_reg.async_remove(eid)


class BleAreaSensor(SensorEntity):
    """Published area sensor for a tracked BLE device."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        name: str,
        unique_id: str,
        entity_id: str,
        device_key: str,
        alias: str | None = None,
    ) -> None:
        self._attr_name = name
        self._attr_unique_id = unique_id
        self._state = "unknown"
        self._attrs: dict = {}
        self.entity_id = entity_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_key)},
            name=alias or device_key,
            manufacturer="BLE Area Detection",
            model="Walk-Calibrated BLE Area",
        )

    @property
    def native_value(self):
        return self._state

    @property
    def extra_state_attributes(self):
        return self._attrs


class BleAreaZoneSensor(SensorEntity):
    """Real HA sensor for people count in a calibrated area (auto-assigned to HA Area)."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_icon = "mdi:account-group"

    def __init__(self, zone_name: str, zslug: str) -> None:
        self._attr_name = f"{zone_name} people"
        self._attr_unique_id = f"ble_area_zone_{zslug}"
        self.entity_id = f"sensor.ble_area_zone_{zslug}"
        self._state = 0
        self._attrs = {"zone": zone_name}
        self._area_checked = False

    @property
    def native_value(self):
        return self._state

    @property
    def extra_state_attributes(self):
        return self._attrs


class BleAreaPersonSensor(SensorEntity):
    """Real HA sensor for a person's active BLE area."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_icon = "mdi:account-badge"

    def __init__(self, person_id: str, pslug: str, person_name: str) -> None:
        self._attr_name = f"{person_name} BLE Area"
        self._attr_unique_id = f"ble_area_person_{pslug}_area"
        self.entity_id = f"sensor.ble_area_person_{pslug}_area"
        self._state = "unknown"
        self._attrs = {"person": person_id}

    @property
    def native_value(self):
        return self._state

    @property
    def extra_state_attributes(self):
        return self._attrs


def _matching_area_id(hass, zone_name: str) -> str | None:
    try:
        area_reg = ar.async_get(hass)
        target = zone_name.strip().lower()
        for area in area_reg.async_list_areas():
            if area.name.strip().lower() == target:
                return area.id
            if any(str(a).strip().lower() == target for a in (area.aliases or [])):
                return area.id
    except Exception:
        pass
    return None


def ensure_zone_sensors(hass) -> None:
    """Create missing BleAreaZoneSensor entities and assign their HA Area."""
    bucket = get_runtime(hass)
    if bucket is None:
        return
    add_cb = bucket.get("_async_add_entities")
    if not callable(add_cb):
        return
    zone_sensors = bucket.setdefault("zone_sensors", {})
    zones = get_data(hass).get("zones") or {}
    new_ents = []
    for zname in zones:
        zslug = re.sub(r"[^a-z0-9]+", "_", zname.lower()).strip("_")
        if not zslug:
            continue
        eid = f"sensor.ble_area_zone_{zslug}"
        if eid not in zone_sensors:
            ent = BleAreaZoneSensor(zname, zslug)
            zone_sensors[eid] = ent
            new_ents.append(ent)
    if new_ents and callable(add_cb):
        add_cb(new_ents, update_before_add=False)
    unchecked = [
        (zname, zslug, ent)
        for zname in zones
        if (zslug := re.sub(r"[^a-z0-9]+", "_", zname.lower()).strip("_"))
        and (ent := zone_sensors.get(f"sensor.ble_area_zone_{zslug}")) is not None
        and not getattr(ent, "_area_checked", False)
    ]
    if not unchecked:
        return
    try:
        ent_reg = er.async_get(hass)
        for zname, zslug, ent in unchecked:
            reg_eid = ent_reg.async_get_entity_id("sensor", DOMAIN, f"ble_area_zone_{zslug}")
            if not reg_eid:
                continue
            ent._area_checked = True
            entry = ent_reg.async_get(reg_eid)
            if entry and not entry.area_id:
                area_id = _matching_area_id(hass, zname)
                if area_id:
                    ent_reg.async_update_entity(reg_eid, area_id=area_id)
    except Exception:
        pass


def ensure_person_sensors(hass) -> None:
    """Create missing BleAreaPersonSensor entities for configured persons."""
    bucket = get_runtime(hass)
    if bucket is None:
        return
    add_cb = bucket.get("_async_add_entities")
    if not callable(add_cb):
        return
    person_sensors = bucket.setdefault("person_sensors", {})
    persons_cfg = get_data(hass).get("persons") or {}
    new_ents = []
    for pid, pcfg in persons_cfg.items():
        if not (pcfg or {}).get("trackers") or "." not in pid:
            continue
        pslug = pid.split(".", 1)[1]
        eid = f"sensor.ble_area_person_{pslug}_area"
        if eid not in person_sensors:
            st = hass.states.get(pid)
            pname = (st.attributes.get("friendly_name") if st else None) or pid
            ent = BleAreaPersonSensor(pid, pslug, pname)
            person_sensors[eid] = ent
            new_ents.append(ent)
    if new_ents:
        add_cb(new_ents, update_before_add=False)


def remove_zone_sensor(hass, zone_name: str) -> None:
    """Remove cached BleAreaZoneSensor and its HA entity registry entry."""
    zslug = re.sub(r"[^a-z0-9]+", "_", str(zone_name or "").lower()).strip("_")
    if not zslug:
        return
    rt = get_runtime(hass)
    zone_sensors = (rt.get("zone_sensors") if rt is not None else None) or {}
    zone_sensors.pop(f"sensor.ble_area_zone_{zslug}", None)
    try:
        ent_reg = er.async_get(hass)
        eid = ent_reg.async_get_entity_id("sensor", DOMAIN, f"ble_area_zone_{zslug}")
        if eid:
            ent_reg.async_remove(eid)
    except Exception:
        pass


def prune_person_sensors(hass) -> None:
    """Remove BleAreaPersonSensor entities for persons that no longer have trackers."""
    rt = get_runtime(hass)
    person_sensors = (rt.get("person_sensors") if rt is not None else None) or {}
    persons_cfg = get_data(hass).get("persons") or {}
    active_slugs = {
        pid.split(".", 1)[1]
        for pid, pcfg in persons_cfg.items()
        if (pcfg or {}).get("trackers") and "." in pid
    }
    active_eids = {f"sensor.ble_area_person_{slug}_area" for slug in active_slugs}
    for eid in [k for k in person_sensors if k not in active_eids]:
        person_sensors.pop(eid, None)
    try:
        ent_reg = er.async_get(hass)
        for entry in list(getattr(ent_reg, "entities", {}).values()):
            if getattr(entry, "platform", None) != DOMAIN or getattr(entry, "domain", None) != "sensor":
                continue
            uid = str(getattr(entry, "unique_id", "") or "")
            if uid.startswith("ble_area_person_") and uid.endswith("_area"):
                pslug = uid[len("ble_area_person_") : -len("_area")]
                if pslug not in active_slugs:
                    ent_reg.async_remove(entry.entity_id)
    except Exception:
        pass


async def async_setup_entry(hass, config_entry, async_add_entities):
    bucket = getattr(config_entry, "runtime_data", None) or get_runtime(hass)
    if bucket is None:
        return
    bucket["_async_add_entities"] = async_add_entities
    sync_tracked_sensors(hass)
    ensure_zone_sensors(hass)
    ensure_person_sensors(hass)
