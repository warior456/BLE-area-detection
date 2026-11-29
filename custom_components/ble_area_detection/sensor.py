"""Sensors for BLE Area Detection (clean has_entity_name + Bermuda device names)."""
from __future__ import annotations

import logging
import re

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.util import slugify

from .const import DOMAIN
from .storage import get_data

_LOGGER = logging.getLogger(__name__)

_HAS_VIA_DEVICE_ID = "via_device_id" in getattr(DeviceInfo, "_field_set", ())

SENSOR_KINDS = [
    ("ble_area", "Area"),
    ("ble_nearest_area", "Nearest Area"),
]


def alias_slug(text: str, fallback: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", str(slugify(text) or "").lower()).strip("_")
    return s or fallback


def bermuda_device_name(hass, entity: str) -> str | None:
    """Read the user/HA device name from Bermuda's device registry entry."""
    try:
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)
    except Exception:
        return None
    prefix = f"sensor.{entity}_distance_to_"
    for e in getattr(ent_reg, "entities", {}).values():
        if e.platform == "bermuda" and e.device_id and e.entity_id.startswith(prefix):
            dev = dev_reg.async_get(e.device_id)
            if dev:
                name = dev.name_by_user or dev.name
                if name and not str(name).lower().startswith("bermuda_"):
                    return str(name).strip()
    return None


def resolve_device_alias(hass, entity: str) -> str | None:
    """Explicit alias if configured, else Bermuda's HA device name."""
    aliases = get_data(hass).get("device_aliases") or {}
    explicit = aliases.get(entity)
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    return bermuda_device_name(hass, entity)


def entity_target(hass, entity: str, suffix: str, label: str) -> tuple[str, str]:
    alias = resolve_device_alias(hass, entity)
    if alias:
        return f"sensor.{alias_slug(alias, entity)}_{suffix}", label
    return f"sensor.{entity}_{suffix}", label


def find_bermuda_via_device(hass, entity: str) -> dict | None:
    try:
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)
    except Exception:
        return None
    prefix = f"sensor.{entity}_distance_to_"
    for e in ent_reg.entities.values():
        if e.platform == "bermuda" and e.device_id and e.entity_id.startswith(prefix):
            dev = dev_reg.async_get(e.device_id)
            if dev and _HAS_VIA_DEVICE_ID:
                return {"via_device_id": dev.id}
            if dev and dev.identifiers:
                berm = [i for i in dev.identifiers if i[0] == "bermuda"]
                return {"via_device": berm[0] if berm else next(iter(dev.identifiers))}
    return None


def apply_device_alias(hass, entity: str, alias: str) -> None:
    """Rename a tracked device's HA sensors and device entry."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    sensors_cache = hass.data.get(DOMAIN, {}).get("sensors") or {}

    clean = str(alias or "").strip()
    effective = clean or bermuda_device_name(hass, entity) or entity
    target_slug = alias_slug(effective, entity)

    for suffix, label in SENSOR_KINDS:
        uid = f"{suffix}_{entity}"
        new_eid = f"sensor.{target_slug}_{suffix}"
        cached = sensors_cache.get(f"sensor.{entity}_{suffix}")
        if cached is not None:
            cached._attr_name = label
        entry_id = ent_reg.async_get_entity_id("sensor", DOMAIN, uid)
        if entry_id:
            kwargs = {"name": label}
            if entry_id != new_eid:
                kwargs["new_entity_id"] = new_eid
            try:
                ent_reg.async_update_entity(entry_id, **kwargs)
            except ValueError:
                ent_reg.async_update_entity(entry_id, name=label)

    dev = dev_reg.async_get_device(identifiers={(DOMAIN, entity)})
    if dev is not None:
        dev_reg.async_update_device(dev.id, name=effective)


def get_bermuda_entities(hass) -> list[str]:
    ent_reg = er.async_get(hass)
    found = set()
    for st in hass.states.async_all("sensor"):
        eid = st.entity_id
        if "_distance_to_" not in eid:
            continue
        entry = ent_reg.async_get(eid)
        if entry is not None and entry.platform == "bermuda":
            found.add(eid[len("sensor."):].split("_distance_to_", 1)[0])
    return sorted(found)


def ensure_sensors_for_entity(hass, entity: str, sensors_cache: dict, new_sensors: list) -> None:
    missing = [
        (suffix, label) for suffix, label in SENSOR_KINDS
        if f"sensor.{entity}_{suffix}" not in sensors_cache
    ]
    if not missing:
        return
    via = find_bermuda_via_device(hass, entity)
    alias = resolve_device_alias(hass, entity)
    for suffix, label in missing:
        cache_key = f"sensor.{entity}_{suffix}"
        target_eid, _ = entity_target(hass, entity, suffix, label)
        sensor = BleAreaSensor(label, f"{suffix}_{entity}", target_eid, entity, via, alias=alias)
        sensors_cache[cache_key] = sensor
        new_sensors.append(sensor)


class BleAreaSensor(SensorEntity):
    """Published area sensor for a tracked BLE device."""

    _attr_has_entity_name = True

    def __init__(self, name: str, unique_id: str, entity_id: str, device_key: str, via_device: dict | None, alias: str | None = None) -> None:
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
            **(via_device or {}),
        )

    @property
    def native_value(self):
        return self._state

    @property
    def extra_state_attributes(self):
        return self._attrs


class BleAreaZoneSensor(SensorEntity):
    """Real HA sensor for people count in a calibrated area (auto-assigned to HA Area)."""

    _attr_icon = "mdi:account-group"

    def __init__(self, zone_name: str, zslug: str) -> None:
        self._attr_name = f"{zone_name} people"
        self._attr_unique_id = f"ble_area_zone_{zslug}"
        self.entity_id = f"sensor.ble_area_zone_{zslug}"
        self._state = 0
        self._attrs = {"zone": zone_name}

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
    bucket = hass.data.setdefault(DOMAIN, {})
    zone_sensors = bucket.setdefault("zone_sensors", {})
    add_cb = bucket.get("_async_add_entities")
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
        add_cb(new_ents, update_before_add=True)
    try:
        ent_reg = er.async_get(hass)
        for zname in zones:
            zslug = re.sub(r"[^a-z0-9]+", "_", zname.lower()).strip("_")
            if not zslug:
                continue
            area_id = _matching_area_id(hass, zname)
            if not area_id:
                continue
            reg_eid = ent_reg.async_get_entity_id("sensor", DOMAIN, f"ble_area_zone_{zslug}")
            if reg_eid:
                entry = ent_reg.async_get(reg_eid)
                if entry and not entry.area_id:
                    ent_reg.async_update_entity(reg_eid, area_id=area_id)
    except Exception:
        pass


async def async_setup_entry(hass, config_entry, async_add_entities):
    bucket = hass.data.setdefault(DOMAIN, {})
    bucket["_async_add_entities"] = async_add_entities
    sensors_cache = bucket.setdefault("sensors", {})

    entities = get_bermuda_entities(hass)
    new_sensors: list[BleAreaSensor] = []
    for entity in entities:
        ensure_sensors_for_entity(hass, entity, sensors_cache, new_sensors)
    if new_sensors:
        async_add_entities(new_sensors, update_before_add=True)

    ensure_zone_sensors(hass)

    @callback
    def _on_state_change(event):
        eid = event.data.get("entity_id") or ""
        if "_distance_to_" not in eid or event.data.get("old_state") is not None:
            return
        added: list[BleAreaSensor] = []
        for entity in get_bermuda_entities(hass):
            ensure_sensors_for_entity(hass, entity, sensors_cache, added)
        if added:
            async_add_entities(added, update_before_add=True)

    unsub = bucket.pop("_sensor_unsub", None)
    if unsub:
        unsub()
    bucket["_sensor_unsub"] = hass.bus.async_listen("state_changed", _on_state_change)
