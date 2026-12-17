"""Tests for the native habluetooth ble_area_detection integration."""
import sys
import time
import types
import uuid as uuid_lib
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1] / "custom_components"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Minimal HA/aiohttp stubs so the package imports without Home Assistant installed.
for mod_name in (
    "aiohttp",
    "voluptuous",
    "homeassistant",
    "homeassistant.config_entries",
    "homeassistant.core",
    "homeassistant.const",
    "homeassistant.data_entry_flow",
    "homeassistant.exceptions",
    "homeassistant.util",
    "homeassistant.helpers",
    "homeassistant.helpers.config_validation",
    "homeassistant.helpers.storage",
    "homeassistant.helpers.entity",
    "homeassistant.helpers.area_registry",
    "homeassistant.helpers.device_registry",
    "homeassistant.helpers.entity_registry",
    "homeassistant.helpers.issue_registry",
    "homeassistant.components",
    "homeassistant.components.bluetooth",
    "homeassistant.components.http",
    "homeassistant.components.frontend",
    "homeassistant.components.panel_custom",
    "homeassistant.components.sensor",
    "homeassistant.components.diagnostics",
):
    sys.modules.setdefault(mod_name, types.ModuleType(mod_name))

sys.modules["aiohttp"].web = types.SimpleNamespace(Response=object, FileResponse=object, json_response=lambda d: d)
sys.modules["voluptuous"].Schema = lambda s: s
sys.modules["voluptuous"].Required = lambda k, **kw: k
sys.modules["voluptuous"].Optional = lambda k, **kw: k
sys.modules["voluptuous"].All = lambda *a: a[0]
sys.modules["voluptuous"].Coerce = lambda t: t
sys.modules["voluptuous"].Range = lambda **kw: (lambda v: v)
sys.modules["voluptuous"].In = lambda opts: opts
sys.modules["homeassistant"].config_entries = sys.modules["homeassistant.config_entries"]
sys.modules["homeassistant.config_entries"].ConfigFlow = type("ConfigFlow", (), {"__init_subclass__": classmethod(lambda cls, **k: None)})
sys.modules["homeassistant.config_entries"].OptionsFlow = object
sys.modules["homeassistant.data_entry_flow"].section = lambda schema, options=None: schema
sys.modules["homeassistant.const"].Platform = types.SimpleNamespace(SENSOR="sensor")
sys.modules["homeassistant.components.http"].HomeAssistantView = object
sys.modules["homeassistant.components.http"].StaticPathConfig = (
    lambda url_path, path, cache_headers=True: SimpleNamespace(
        url_path=url_path, path=path, cache_headers=cache_headers
    )
)
sys.modules["homeassistant.components.frontend"].async_remove_panel = lambda *a, **k: None
sys.modules["homeassistant.core"].HomeAssistant = object
def _stub_callback(f):
    setattr(f, "_hass_callback", True)
    return f


sys.modules["homeassistant.core"].callback = _stub_callback
sys.modules["homeassistant.util"].slugify = lambda s: str(s).lower().replace(" ", "_")
sys.modules["homeassistant.helpers.config_validation"].config_entry_only_config_schema = lambda d: (lambda c: c)
sys.modules["homeassistant.helpers.storage"].Store = object
sys.modules["homeassistant.helpers.entity"].DeviceInfo = dict
class _StubSensorEntity:
    def async_write_ha_state(self):
        pass


sys.modules["homeassistant.components.sensor"].SensorEntity = _StubSensorEntity
sys.modules["homeassistant.helpers.issue_registry"].IssueSeverity = types.SimpleNamespace(WARNING="warning", ERROR="error")


def _stub_redact_data(data, to_redact):
    if isinstance(data, dict):
        return {k: ("**REDACTED**" if k in to_redact else _stub_redact_data(v, to_redact)) for k, v in data.items()}
    if isinstance(data, list):
        return [_stub_redact_data(v, to_redact) for v in data]
    return data


sys.modules["homeassistant.components.diagnostics"].async_redact_data = _stub_redact_data


class _StubHAError(Exception):
    def __init__(self, *args, translation_domain=None, translation_key=None, translation_placeholders=None, **kwargs):
        super().__init__(translation_key or (args[0] if args else ""))
        self.translation_domain = translation_domain
        self.translation_key = translation_key
        self.translation_placeholders = translation_placeholders or {}


class _StubServiceValidationError(_StubHAError):
    pass


sys.modules["homeassistant.exceptions"].HomeAssistantError = _StubHAError
sys.modules["homeassistant.exceptions"].ServiceValidationError = _StubServiceValidationError

from ble_area_detection import fingerprinting as fp  # noqa: E402
from ble_area_detection.ble_scanner import BleScannerEngine  # noqa: E402
from ble_area_detection.identity import (  # noqa: E402
    APPLE_COMPANY_ID,
    IdentityResolver,
    canonical_ibeacon_key,
    canonical_irk_key,
    canonical_mac_key,
    irk_key_from_bytes,
    parse_ibeacon,
    parse_irk,
)
from ble_area_detection.persons import PersonTracker, pick_tracker  # noqa: E402
from ble_area_detection.sensor import entity_target  # noqa: E402
from ble_area_detection.storage import migrate_v1_to_v2  # noqa: E402


def _fake_encrypt(key: bytes, block: bytes) -> bytes:
    """Deterministic 16-byte keyed permutation for testing RPA resolution without cryptography."""
    out = bytearray(16)
    for i in range(16):
        out[i] = (key[i] ^ block[i] ^ ((i * 37) & 0xFF)) & 0xFF
    return bytes(out)


def _make_rpa(irk: bytes, prand3: bytes) -> str:
    """Construct a valid BLE RPA MAC (MSB 0b01) matching _fake_encrypt."""
    p0 = (prand3[0] & 0x3F) | 0x40
    prand = bytes([p0, prand3[1], prand3[2]])
    h = _fake_encrypt(irk, b"\x00" * 13 + prand)[13:16]
    raw = prand + h
    return ":".join(f"{b:02x}" for b in raw)


def test_raw_dbm_classification_tx_invariance_and_offline_masking():
    zones = {
        "Kitchen": {
            "samples": [
                {"rssi": {"s_k": -52.0, "s_g": -78.0, "s_l": -84.0}},
                {"rssi": {"s_k": -56.0, "s_g": -75.0, "s_l": -86.0}},
                {"rssi": {"s_k": -54.0, "s_g": -76.0, "s_l": -85.0}},
            ]
        },
        "Garage": {
            "samples": [
                {"rssi": {"s_k": -86.0, "s_g": -48.0, "s_l": -95.0}},
                {"rssi": {"s_k": -89.0, "s_g": -52.0, "s_l": -97.0}},
                {"rssi": {"s_k": -87.0, "s_g": -50.0, "s_l": -96.0}},
            ]
        },
    }
    # Normal match
    assert fp.classify_sample(zones, {"s_k": -53.0, "s_g": -77.0, "s_l": -85.0})["zone"] == "Kitchen"
    # Watch with -8 dB lower TX power (spot offset = -8.0 dB)
    assert fp.classify_sample(
        zones,
        {"s_k": -61.0, "s_g": -85.0, "s_l": -93.0},
        device_offset=-8.0,
    )["zone"] == "Kitchen"
    # Offline scanner s_l masked out + newly added post-calibration scanner s_new ignored
    assert fp.classify_sample(
        zones,
        {"s_k": -53.0, "s_g": -77.0, "s_new": -45.0},
        online_scanners={"s_k", "s_g", "s_new"},
    )["zone"] == "Kitchen"
    # Out-of-distribution signal
    assert fp.classify_sample(zones, {"s_k": -104.0, "s_g": -104.0, "s_l": -104.0})["zone"] == "unknown"


def test_spot_offset_normalization():
    offset = fp.compute_spot_offset(
        {"s1": -55.0, "s2": -70.0, "s3": -82.0},
        {"s1": -63.0, "s2": -77.0, "s3": -90.0},
    )
    assert offset == -8.0


def test_multi_scanner_polling_fresh_gating_and_local_adapter():
    class BaseHaRemoteScanner:
        pass

    class HaScanner:
        pass

    mac = "aa:bb:cc:dd:ee:01"
    sc1 = BaseHaRemoteScanner()
    sc1.source = "11:22:33:44:55:01"
    sc1.name = "Kitchen Proxy"
    sc1.discovered_devices_and_advertisement_data = {
        mac: (SimpleNamespace(rssi=-55), SimpleNamespace(rssi=-55, manufacturer_data={}, local_name="Tag"))
    }
    sc1.time_since_last_device_detection = {mac: 0.2}

    sc2 = BaseHaRemoteScanner()
    sc2.source = "11:22:33:44:55:02"
    sc2.name = "Hall Proxy"
    sc2.discovered_devices_and_advertisement_data = {
        mac: (SimpleNamespace(rssi=-79), SimpleNamespace(rssi=-79, manufacturer_data={}, local_name="Tag"))
    }
    sc2.time_since_last_device_detection = {mac: 0.3}

    local_sc = HaScanner()
    local_sc.source = "hci0"
    local_sc.name = "Local BlueZ"
    local_sc.discovered_devices_and_advertisement_data = {
        mac: (SimpleNamespace(rssi=-65), SimpleNamespace(rssi=-65, manufacturer_data={}, local_name="Tag"))
    }
    local_sc.time_since_last_device_detection = {}

    sys.modules["homeassistant.components.bluetooth"].async_current_scanners = lambda hass: [sc1, sc2, local_sc]

    resolver = IdentityResolver()
    key = canonical_mac_key(mac)
    resolver.sync_tracked_devices({key: {"key": key, "type": "mac", "mac": mac, "name": "Tag"}})
    engine = BleScannerEngine(SimpleNamespace(), resolver)

    # First poll: both remote scanners record fresh packets
    fresh1 = engine.poll(now_mono=100.0)
    assert fresh1[key] == {sc1.source: -55, sc2.source: -79}
    assert engine.scanners["hci0"]["is_remote"] is False
    assert engine.scanners[sc1.source]["is_remote"] is True

    # Second poll at 101.0: elapsed increased by 1.0s -> cached, NO ghost sample!
    sc1.time_since_last_device_detection[mac] = 1.2
    sc2.time_since_last_device_detection[mac] = 1.3
    fresh2 = engine.poll(now_mono=101.0)
    assert fresh2 == {}

    # Third poll at 101.5: sc1 resets elapsed to 0.1s (new packet -59), sc2 stays stale
    sc1.discovered_devices_and_advertisement_data[mac] = (
        SimpleNamespace(rssi=-59),
        SimpleNamespace(rssi=-59, manufacturer_data={}, local_name="Tag"),
    )
    sc1.time_since_last_device_detection[mac] = 0.1
    sc2.time_since_last_device_detection[mac] = 1.8
    fresh3 = engine.poll(now_mono=101.5)
    assert fresh3[key] == {sc1.source: -59}

    # Per-sample median aggregation over window
    rssi_med = engine.get_device_rssi(key, window_s=3.0, aggregation_mode="median", now_mono=101.5)
    assert rssi_med[sc1.source] == -57.0
    assert rssi_med[sc2.source] == -79.0

    # Scanner health list sorts cleanly without tuple.lower() errors
    health = engine.scanner_health_list()
    assert len(health) == 3


def test_weighted_median_recency_and_spike_rejection():
    from collections import deque

    engine = BleScannerEngine(hass=None, resolver=IdentityResolver())
    key = "mac:AA:BB:CC:DD:EE:FF"

    # 1) Single recent outlier spike (-80) should not skew stable -60 readings
    engine._buffers[(key, "sc1")] = deque([
        (98.5, -60),
        (99.5, -60),
        (100.2, -60),
        (100.8, -80),
    ])
    res_spike = engine.get_device_rssi(key, window_s=3.0, now_mono=101.0)
    assert res_spike["sc1"] == -60.0

    # 2) Fast movement: 3 older -70 readings vs 2 newer -50 readings;
    #    weighted_median flips to -50 while unweighted median lags at -70.
    engine._buffers[(key, "sc1")] = deque([
        (98.2, -70),
        (98.4, -70),
        (98.6, -70),
        (100.5, -50),
        (100.9, -50),
    ])
    res_weighted = engine.get_device_rssi(key, window_s=3.0, now_mono=101.0)
    res_plain = engine.get_device_rssi(key, window_s=3.0, aggregation_mode="median", now_mono=101.0)
    assert res_weighted["sc1"] == -50.0
    assert res_plain["sc1"] == -70.0


def test_private_ble_irk_resolution_cache_and_rpa_rotation():
    irk_hex = "00112233445566778899aabbccddeeff"
    irk = parse_irk(irk_hex)
    assert irk is not None

    resolver = IdentityResolver(encrypt_fn=_fake_encrypt)
    key = irk_key_from_bytes(irk)
    resolver.sync_irk_entries({key: {"name": "Matteo Phone", "irk": irk_hex}})
    resolver.sync_tracked_devices({key: {"key": key, "type": "private_ble", "name": "Matteo Phone"}})

    rpa1 = _make_rpa(irk, b"\x01\x02\x03")
    rpa2 = _make_rpa(irk, b"\x04\x05\x06")
    other_rpa = _make_rpa(b"\xff" * 16, b"\x07\x08\x09")

    assert resolver.resolve(rpa1, now=10.0) == key
    assert resolver.resolve(rpa2, now=12.0) == key
    # Negative cache hit
    assert resolver.resolve(other_rpa, now=12.0) is None
    assert other_rpa in resolver._rpa_cache
    assert resolver._rpa_cache[other_rpa][0] is None


def test_ibeacon_parsing_across_rotating_macs():
    u = uuid_lib.UUID("e2c56db5-dffb-48d2-b060-d0f5a71096e0")
    payload = b"\x02\x15" + u.bytes + (100).to_bytes(2, "big") + (7).to_bytes(2, "big") + (-59).to_bytes(1, "big", signed=True)
    parsed = parse_ibeacon({APPLE_COMPANY_ID: payload})
    assert parsed == (str(u), 100, 7, -59)

    resolver = IdentityResolver()
    key = canonical_ibeacon_key(str(u), 100, 7)
    resolver.sync_tracked_devices({key: {"key": key, "type": "ibeacon", "uuid": str(u), "major": 100, "minor": 7, "name": "Companion"}})
    assert resolver.resolve("41:00:00:00:00:01", {APPLE_COMPANY_ID: payload}, now=1.0) == key
    assert resolver.resolve("42:00:00:00:00:99", {APPLE_COMPANY_ID: payload}, now=2.0) == key


def test_v1_to_v2_storage_migration():
    v1 = {
        "zones": {
            "Kitchen": {"name": "Kitchen", "floor": "Ground", "samples": [{"ts": 1, "device": "d1", "distances": {"r1": 2.0}}]}
        },
        "device_aliases": {"d1": "Phone"},
        "persons": {"person.matteo": {"trackers": []}},
    }
    v2, had_legacy = migrate_v1_to_v2(v1)
    assert had_legacy is True
    assert v2["schema_version"] == 2
    assert "legacy_zones_v1" not in v2
    assert v2["zones"]["Kitchen"]["samples"] == []
    assert v2["zones"]["Kitchen"]["floor"] == "Ground"
    assert v2["device_aliases"]["d1"] == "Phone"


def test_walk_session_debounce_and_person_priority_charging():
    mgr = fp.WalkSessionManager()
    mgr.start("Bureau", "irk_abc", now=100.0)
    assert mgr.record("irk_abc", {"r1": -58.0, "r2": -74.0}, now=101.0)
    assert not mgr.record("irk_abc", {"r1": -58.0, "r2": -74.0}, now=102.0)
    assert mgr.record("irk_abc", {"r1": -62.0, "r2": -71.0}, now=102.0)
    stopped = mgr.stop("irk_abc")
    assert len(stopped["samples"]) == 2
    store = {"zones": {}}
    entry = fp.merge_walk_samples(store, "Bureau", stopped["samples"], append=True)
    assert len(entry["samples"]) == 2

    # Person priority + charging exclusion
    now = time.time()
    trackers = [
        {"key": "watch_1", "kind": "watch", "charging": "binary_sensor.watch_charging"},
        {"key": "phone_1", "kind": "phone", "charging": None},
    ]
    infos = {
        "watch_1": {"zone": "Bedroom", "updated": now, "charging": True},
        "phone_1": {"zone": "Bureau", "updated": now, "charging": False},
    }
    picked, statuses = pick_tracker(trackers, infos, now, {"stale_s": 120})
    assert picked == "phone_1"
    assert statuses["watch_1"] == "charging"
    assert statuses["phone_1"] == "active"

    # PersonTracker integration with alias (publishes via real SensorEntity instances, never states.async_set)
    added = []
    states_map = {
        "person.matteo": SimpleNamespace(state="home", attributes={"friendly_name": "Matteo"}),
        "sensor.gsm_matteo_ble_area": SimpleNamespace(state="Bureau", attributes={}),
    }

    class _States:
        @staticmethod
        def get(eid):
            return states_map.get(eid)

    hass = SimpleNamespace(
        states=_States(),
        bus=SimpleNamespace(async_fire=lambda *a, **k: None),
        data={"ble_area_detection": {
            "data": {
                "zones": {"Bureau": {"samples": []}},
                "tracked_devices": {"irk_abc": {"key": "irk_abc", "type": "private_ble", "name": "Gsm matteo"}},
                "device_aliases": {"irk_abc": "Gsm matteo"},
                "persons": {"person.matteo": {"trackers": [{"key": "irk_abc", "kind": "phone", "charging": None}]}},
                "tracking": {"dwell_s": 0, "stale_s": 120},
            },
            "live": {"irk_abc": {"zone": "Bureau", "conf": 0.99, "updated": now}},
            "_async_add_entities": lambda ents, update_before_add=True: added.extend(ents),
        }},
    )
    eid, label = entity_target(hass, "irk_abc", "ble_area", "Area")
    assert eid == "sensor.gsm_matteo_ble_area"
    assert label == "Area"

    pt = PersonTracker(hass)
    pt.tick(now)
    person_sensors = hass.data["ble_area_detection"]["person_sensors"]
    zone_sensors = hass.data["ble_area_detection"]["zone_sensors"]
    assert person_sensors["sensor.ble_area_person_matteo_area"].native_value == "Bureau"
    assert zone_sensors["sensor.ble_area_zone_bureau"].native_value == 1


def test_nearby_per_scanner_rssi_and_pruning():
    from ble_area_detection.ble_scanner import BleScannerEngine, NEARBY_TTL_S
    from ble_area_detection.identity import IdentityResolver

    hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(async_entries=lambda *a, **k: []))
    engine = BleScannerEngine(hass, IdentityResolver())
    engine.scanners = {
        "proxy_bureau": {"source": "proxy_bureau", "name": "ESP32 Desk", "area_name": "Bureau", "online": True},
        "proxy_kitchen": {"source": "proxy_kitchen", "name": "Kitchen Proxy", "area_name": "Keuken", "online": True},
    }

    ble_dev = SimpleNamespace(name="TestTag")
    adv_data = SimpleNamespace(local_name="TestTag")
    engine._record_nearby("aa:bb:cc:dd:ee:ff", ble_dev, adv_data, None, -58, "proxy_bureau", 100.0)
    engine._record_nearby("aa:bb:cc:dd:ee:ff", ble_dev, adv_data, None, -82, "proxy_kitchen", 101.0)

    nearby = engine.get_nearby_devices(rssi_filter=-90, now_mono=102.0)
    assert len(nearby) == 1
    item = nearby[0]
    assert item["rssi"] == -58
    assert item["scanner"] == "proxy_bureau"
    assert item["scanner_name"] == "ESP32 Desk (Bureau)"
    assert item["scanner_rssi"] == {"proxy_bureau": -58, "proxy_kitchen": -82}

    # Refresh only proxy_kitchen after proxy_bureau expires
    t_later = 100.0 + NEARBY_TTL_S + 5.0
    engine._record_nearby("aa:bb:cc:dd:ee:ff", ble_dev, adv_data, None, -80, "proxy_kitchen", t_later)
    nearby_later = engine.get_nearby_devices(rssi_filter=-90, now_mono=t_later + 1.0)
    assert len(nearby_later) == 1
    assert nearby_later[0]["rssi"] == -80
    assert nearby_later[0]["scanner"] == "proxy_kitchen"
    assert nearby_later[0]["scanner_rssi"] == {"proxy_kitchen": -80}


def test_device_rename_and_ha_entity_rename_sync(monkeypatch):
    from ble_area_detection import sensor as sensor_mod

    ent_updates = []
    dev_updates = []
    fake_ent_map = {("sensor", "ble_area_detection", "ble_area_ibeacon_1_2"): "sensor.ibeacon_1_2_ble_area",
                    ("sensor", "ble_area_detection", "ble_nearest_area_ibeacon_1_2"): "sensor.ibeacon_1_2_ble_nearest_area"}
    fake_dev = SimpleNamespace(id="dev_1", name="Old Name", name_by_user="HA Custom Name")

    class _EntReg:
        def async_get_entity_id(self, domain, plat, uid):
            return fake_ent_map.get((domain, plat, uid))

        def async_update_entity(self, eid, **kwargs):
            ent_updates.append((eid, kwargs))
            if "new_entity_id" in kwargs:
                for k, v in list(fake_ent_map.items()):
                    if v == eid:
                        fake_ent_map[k] = kwargs["new_entity_id"]

    class _DevReg:
        def async_get_device(self, identifiers=None):
            return fake_dev

        def async_update_device(self, did, **kwargs):
            dev_updates.append((did, kwargs))
            if "name" in kwargs:
                fake_dev.name = kwargs["name"]
            if "name_by_user" in kwargs:
                fake_dev.name_by_user = kwargs["name_by_user"]

    monkeypatch.setattr(sensor_mod.er, "async_get", lambda hass: _EntReg(), raising=False)
    monkeypatch.setattr(sensor_mod.dr, "async_get", lambda hass: _DevReg(), raising=False)

    cached_area = SimpleNamespace(entity_id="sensor.ibeacon_1_2_ble_area", _attr_name="Area", _state="Bureau")
    hass = SimpleNamespace(
        states=SimpleNamespace(get=lambda eid: SimpleNamespace(state="Keuken", attributes={}) if eid == "sensor.custom_ha_eid" else None),
        data={"ble_area_detection": {
            "data": {"tracked_devices": {"ibeacon_1_2": {"key": "ibeacon_1_2", "name": "iBeacon 1:2"}}, "device_aliases": {}},
            "sensors": {"sensor.ibeacon_1_2_ble_area": cached_area},
        }},
    )

    # 1. HA device rename (name_by_user) is picked up by tracked_device_name
    assert sensor_mod.tracked_device_name(hass, "ibeacon_1_2") == "HA Custom Name"

    # 2. Renaming in integration updates HA entity IDs, clears pinned entity name, and updates device name
    sensor_mod.apply_device_alias(hass, "ibeacon_1_2", "Matteo Keys")
    assert ("sensor.ibeacon_1_2_ble_area", {"name": None, "new_entity_id": "sensor.matteo_keys_ble_area"}) in ent_updates
    assert cached_area.entity_id == "sensor.matteo_keys_ble_area"
    assert ("dev_1", {"name": "Matteo Keys", "name_by_user": None}) in dev_updates

    # 3. If user renames entity_id in HA to sensor.custom_ha_eid, PersonTracker still reads it
    fake_ent_map[("sensor", "ble_area_detection", "ble_area_ibeacon_1_2")] = "sensor.custom_ha_eid"
    pt = PersonTracker(hass)
    info = pt._info({"key": "ibeacon_1_2"}, {}, {}, {})
    assert info["zone"] == "Keuken"


def test_aggregate_spot_samples_and_offset():
    samples_ref = [
        {"r1": -60.0, "r2": -74.0},
        {"r1": -62.0, "r2": -76.0},
        {"r1": -58.0, "r2": -72.0},
        {"r1": -61.0, "r2": -95.0},  # outlier
    ]
    agg_ref = fp.aggregate_spot_samples(samples_ref)
    assert agg_ref == {"r1": -60.5, "r2": -75.0}
    agg_target = fp.aggregate_spot_samples([
        {"r1": -66.0, "r2": -81.0},
        {"r1": -67.0, "r2": -80.0},
        {"r1": -66.5, "r2": -81.0},
    ])
    assert fp.compute_spot_offset(agg_ref, agg_target) == -6.0


def test_async_training_and_progress_clears_when_done():
    import asyncio

    zones = {
        "Kitchen": {"samples": [{"rssi": {"r1": -55, "r2": -82}}, {"rssi": {"r1": -57, "r2": -80}}]},
        "Living": {"samples": [{"rssi": {"r1": -82, "r2": -56}}, {"rssi": {"r1": -80, "r2": -58}}]},
    }
    tracker = fp.FingerprintTracker()
    assert tracker.needs_training(zones) is True
    assert tracker.get_cached_model() is None

    hass = SimpleNamespace()
    model = asyncio.run(tracker.async_ensure_model(hass, zones))
    assert model is not None
    assert tracker.needs_training(zones) is False
    assert tracker.training_status() is None
    assert model.predict({"r1": -56, "r2": -81})["zone"] == "Kitchen"


def test_ignored_scanner_excluded_from_online_and_buffers():
    from collections import deque
    from ble_area_detection.ble_scanner import BleScannerEngine
    from ble_area_detection.identity import IdentityResolver

    hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(async_entries=lambda *a, **k: []))
    engine = BleScannerEngine(hass, IdentityResolver())
    engine.scanners = {
        "proxy_a": {"source": "proxy_a", "name": "Proxy A", "online": True, "ignored": False},
        "proxy_b": {"source": "proxy_b", "name": "Proxy B", "online": True, "ignored": False},
    }
    engine._buffers[("dev_1", "proxy_a")] = deque([(100.0, -60)])
    engine._buffers[("dev_1", "proxy_b")] = deque([(100.0, -70)])

    engine.set_ignored_scanners(["proxy_b"])
    assert engine.online_scanners() == {"proxy_a"}
    assert ("dev_1", "proxy_b") not in engine._buffers
    assert engine.scanners["proxy_b"]["ignored"] is True


def test_per_device_away_timeout_in_pick_tracker():
    now = 1000.0
    trackers = [{"key": "tag_1", "kind": "tag", "charging": None}]
    infos = {"tag_1": {"zone": "Bureau", "updated": now - 40.0, "charging": False}}

    # With default stale_s=120, tag_1 is active
    picked, statuses = pick_tracker(trackers, infos, now, {"stale_s": 120})
    assert picked == "tag_1"
    assert statuses["tag_1"] == "active"

    # With per-device away_timeout=30, tag_1 is marked "not seen"
    picked2, statuses2 = pick_tracker(
        trackers,
        infos,
        now,
        {"stale_s": 120},
        device_timeouts={"tag_1": {"away_timeout": 30.0}},
    )
    assert picked2 is None
    assert statuses2["tag_1"] == "not seen"


def test_config_and_options_flow(monkeypatch):
    import asyncio
    from ble_area_detection import config_flow as cf

    class _AbortFlow(Exception):
        def __init__(self, reason):
            self.reason = reason

    class _FlowMixin:
        def __init__(self, hass=None, already_configured=False):
            self.hass = hass or SimpleNamespace()
            self._already = already_configured
            self._unique_id = None

        async def async_set_unique_id(self, uid):
            self._unique_id = uid

        def _abort_if_unique_id_configured(self):
            if self._already:
                raise _AbortFlow("single_instance_allowed")

        def async_show_form(self, *, step_id, data_schema=None, errors=None, description_placeholders=None):
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
                "description_placeholders": description_placeholders or {},
            }

        def async_show_menu(self, *, step_id, menu_options):
            return {"type": "menu", "step_id": step_id, "menu_options": list(menu_options)}

        def async_create_entry(self, *, title, data):
            return {"type": "create_entry", "title": title, "data": data}

    class _TestConfigFlow(_FlowMixin, cf.BleAreaLearningConfigFlow):
        pass

    class _TestOptionsFlow(cf.BleAreaLearningOptionsFlow, _FlowMixin):
        pass

    # 1. Initial form step
    flow = _TestConfigFlow()
    res_form = asyncio.run(flow.async_step_user(None))
    assert res_form["type"] == "form"
    assert res_form["step_id"] == "user"

    # 2. Submit fails cleanly when no Bluetooth scanners are available
    monkeypatch.setattr(cf, "_has_bluetooth_scanners", lambda hass: False)
    res_err = asyncio.run(flow.async_step_user({}))
    assert res_err["type"] == "form"
    assert res_err["errors"] == {"base": "no_bluetooth_scanners"}

    # 3. Submit succeeds when Bluetooth scanners are present
    monkeypatch.setattr(cf, "_has_bluetooth_scanners", lambda hass: True)
    res_ok = asyncio.run(flow.async_step_user({}))
    assert res_ok == {"type": "create_entry", "title": "BLE Area Detection", "data": {}}

    # 4. Already configured aborts with single_instance_allowed
    dup_flow = _TestConfigFlow(already_configured=True)
    try:
        asyncio.run(dup_flow.async_step_user(None))
        assert False, "Expected _AbortFlow"
    except _AbortFlow as exc:
        assert exc.reason == "single_instance_allowed"

    # 5. Options flow shows menu, excludes polling intervals in settings, preserves existing options, and manages IRKs in own entry
    entry = SimpleNamespace(data={}, options={"show_sidebar_panel": True, "poll_interval": 0.5})
    def _update_entry(e, *, data=None, options=None):
        if data is not None:
            e.data = data
        if options is not None:
            e.options = options
    opt_flow = _TestOptionsFlow()
    opt_flow.config_entry = entry
    opt_flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda dom: [entry] if dom == "ble_area_detection" else [],
            async_update_entry=_update_entry,
        )
    )
    opt_menu = asyncio.run(opt_flow.async_step_init(None))
    assert opt_menu == {"type": "menu", "step_id": "init", "menu_options": ["settings", "add_irk"]}

    opt_form = asyncio.run(opt_flow.async_step_settings(None))
    assert opt_form["type"] == "form"
    assert "poll_interval" not in opt_form["data_schema"]
    assert "walk_poll_interval" not in opt_form["data_schema"]
    opt_saved = asyncio.run(opt_flow.async_step_settings({"show_sidebar_panel": False, "stale_timeout": 30.0}))
    assert opt_saved["type"] == "create_entry"
    assert opt_saved["data"]["show_sidebar_panel"] is False
    assert opt_saved["data"]["poll_interval"] == 0.5

    # Add invalid IRK -> error + help URL placeholders
    bad_irk = asyncio.run(opt_flow.async_step_add_irk({"name": "Phone", "irk": "not-a-valid-irk"}))
    assert bad_irk["type"] == "form"
    assert bad_irk["errors"] == {"irk": "invalid_irk"}
    assert "irk_guide_url" in bad_irk["description_placeholders"]
    assert "ha_irk_docs_url" in bad_irk["description_placeholders"]

    # Add valid IRK -> stored in own config entry data
    irk_hex = "00112233445566778899aabbccddeeff"
    ok_irk = asyncio.run(opt_flow.async_step_add_irk({"name": "Phone", "irk": irk_hex}))
    assert ok_irk["type"] == "create_entry"
    irk_key = irk_key_from_bytes(bytes.fromhex(irk_hex))
    assert entry.data["irk_devices"][irk_key] == {"name": "Phone", "irk": irk_hex}

    # Duplicate IRK rejected
    dup_irk = asyncio.run(opt_flow.async_step_add_irk({"name": "Phone 2", "irk": irk_hex}))
    assert dup_irk["type"] == "form"
    assert dup_irk["errors"] == {"irk": "irk_already_configured"}

    # Menu now includes remove_irk, and removing clears it from config entry data
    opt_menu2 = asyncio.run(opt_flow.async_step_init(None))
    assert "remove_irk" in opt_menu2["menu_options"]
    rem_res = asyncio.run(opt_flow.async_step_remove_irk({"device": irk_key}))
    assert rem_res["type"] == "create_entry"
    assert irk_key not in entry.data["irk_devices"]


def test_async_setup_services_and_entity_classes():
    import asyncio
    import ble_area_detection as init_mod
    from ble_area_detection.models import BleAreaRuntimeData
    from ble_area_detection.sensor import BleAreaPersonSensor, BleAreaZoneSensor, ensure_person_sensors

    # 1. async_setup registers all three domain services
    registered = {}

    class _Services:
        @staticmethod
        def has_service(domain, name):
            return (domain, name) in registered

        @staticmethod
        def async_register(domain, name, fn):
            registered[(domain, name)] = fn

    hass_setup = SimpleNamespace(services=_Services())
    assert asyncio.run(init_mod.async_setup(hass_setup, {})) is True
    assert set(registered.keys()) == {
        ("ble_area_detection", "zone_calibration_start"),
        ("ble_area_detection", "zone_calibration_stop"),
        ("ble_area_detection", "zone_calibration_clear"),
    }

    # 2. BleAreaZoneSensor and BleAreaPersonSensor follow Bronze naming & unique_id
    z_ent = BleAreaZoneSensor("Bureau", "bureau")
    assert z_ent._attr_has_entity_name is True
    assert z_ent._attr_unique_id == "ble_area_zone_bureau"

    added = []
    rt = BleAreaRuntimeData(
        data={
            "zones": {"Bureau": {"samples": []}},
            "tracked_devices": {"irk_abc": {"key": "irk_abc", "name": "Phone"}},
            "device_aliases": {"irk_abc": "Phone"},
            "persons": {"person.matteo": {"trackers": [{"key": "irk_abc", "kind": "phone", "charging": None}]}},
            "tracking": {"dwell_s": 0, "stale_s": 120},
        },
        live={"irk_abc": {"zone": "Bureau", "conf": 0.99, "updated": time.time()}},
        _async_add_entities=lambda ents, update_before_add=True: added.extend(ents),
    )
    entry = SimpleNamespace(runtime_data=rt)
    states_map = {
        "person.matteo": SimpleNamespace(state="home", attributes={"friendly_name": "Matteo"}),
        "sensor.phone_ble_area": SimpleNamespace(state="Bureau", attributes={}),
    }
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda dom: [entry] if dom == "ble_area_detection" else []),
        states=SimpleNamespace(get=lambda eid: states_map.get(eid), async_set=lambda *a, **k: None, async_remove=lambda *a: None),
        bus=SimpleNamespace(async_fire=lambda *a, **k: None),
    )
    ensure_person_sensors(hass)
    assert len(added) == 1
    pent = added[0]
    assert isinstance(pent, BleAreaPersonSensor)
    assert pent._attr_has_entity_name is True
    assert pent._attr_unique_id == "ble_area_person_matteo_area"
    pent.async_write_ha_state = lambda: None

    pt = PersonTracker(hass)
    pt.tick(time.time())
    assert pent.native_value == "Bureau"


def test_diagnostics_redacts_sensitive_fields():
    import asyncio
    from ble_area_detection.diagnostics import async_get_config_entry_diagnostics
    from ble_area_detection.models import BleAreaRuntimeData

    class _FakeScannerEngine:
        @staticmethod
        def scanner_health_list():
            return [{"source": "AA:BB:CC:DD:EE:FF", "name": "Living Proxy", "online": True}]

    rt = BleAreaRuntimeData(
        data={
            "zones": {"Bureau": {"floor": "1st", "samples": [{"rssi": {"AA:BB:CC:DD:EE:FF": -60}}]}},
            "tracked_devices": {"irk_secret123": {"key": "irk_secret123", "name": "Phone", "type": "irk"}},
            "device_aliases": {"irk_secret123": "Phone"},
            "device_offsets": {"irk_secret123": -3.0},
            "device_timeouts": {"irk_secret123": {"stale_timeout": 20.0, "away_timeout": 90.0}},
            "persons": {"person.matteo": {}},
        },
        live={"irk_secret123": {"zone": "Bureau", "conf": 0.95}},
        scanner_engine=_FakeScannerEngine(),
        fp_tracker=SimpleNamespace(get_cached_model=lambda: object()),
        walk_sessions=SimpleNamespace(status=lambda: {"active": []}),
    )
    entry = SimpleNamespace(options={"stale_timeout": 45.0}, runtime_data=rt)
    rt.config_entry = entry
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda dom: [entry] if dom == "ble_area_detection" else []),
    )

    diag = asyncio.run(async_get_config_entry_diagnostics(hass, entry))
    assert diag["loaded"] is True
    assert diag["model"]["trained"] is True
    assert diag["zones"]["Bureau"]["sample_count"] == 1
    assert diag["scanners"][0]["source"] == "**REDACTED**"
    assert diag["scanners"][0]["name"] == "Living Proxy"
    assert diag["tracked_devices"][0]["key"] == "**REDACTED**"
    assert diag["tracked_devices"][0]["type"] == "irk"
    assert diag["tracked_devices"][0]["stale_timeout"] == 20.0
    assert diag["tracked_devices"][0]["away_timeout"] == 90.0
    assert diag["tracked_devices"][0]["live_zone"] == "Bureau"


def test_service_action_exceptions():
    import asyncio
    import ble_area_detection as init_mod
    from ble_area_detection.models import BleAreaRuntimeData

    registered = {}

    class _Services:
        @staticmethod
        def has_service(domain, name):
            return (domain, name) in registered

        @staticmethod
        def async_register(domain, name, fn):
            registered[(domain, name)] = fn

    # 1. Unloaded integration raises HomeAssistantError with translation_key
    hass_unloaded = SimpleNamespace(
        services=_Services(),
        config_entries=SimpleNamespace(async_entries=lambda dom: []),
    )
    asyncio.run(init_mod.async_setup(hass_unloaded, {}))
    start_fn = registered[("ble_area_detection", "zone_calibration_start")]
    stop_fn = registered[("ble_area_detection", "zone_calibration_stop")]
    clear_fn = registered[("ble_area_detection", "zone_calibration_clear")]

    for fn, payload in (
        (start_fn, {"zone": "Kitchen", "device": "irk_1"}),
        (stop_fn, {"zone": "Kitchen"}),
        (clear_fn, {"zone": "Kitchen"}),
    ):
        try:
            asyncio.run(fn(SimpleNamespace(data=payload)))
            assert False, "Expected HomeAssistantError"
        except _StubHAError as exc:
            assert exc.translation_key == "integration_not_loaded"

    # 2. Loaded integration raises ServiceValidationError on invalid inputs
    rt = BleAreaRuntimeData(
        data={"zones": {"Bureau": {"samples": []}}, "persons": {}},
        walk_sessions=SimpleNamespace(active_for_zone=lambda z: []),
    )
    entry = SimpleNamespace(runtime_data=rt)
    registered.clear()
    hass_loaded = SimpleNamespace(
        services=_Services(),
        config_entries=SimpleNamespace(async_entries=lambda dom: [entry] if dom == "ble_area_detection" else []),
    )
    asyncio.run(init_mod.async_setup(hass_loaded, {}))
    start_fn = registered[("ble_area_detection", "zone_calibration_start")]
    stop_fn = registered[("ble_area_detection", "zone_calibration_stop")]
    clear_fn = registered[("ble_area_detection", "zone_calibration_clear")]

    try:
        asyncio.run(start_fn(SimpleNamespace(data={"zone": ""})))
        assert False
    except _StubServiceValidationError as exc:
        assert exc.translation_key == "zone_required"

    try:
        asyncio.run(start_fn(SimpleNamespace(data={"zone": "Kitchen"})))
        assert False
    except _StubServiceValidationError as exc:
        assert exc.translation_key == "device_or_person_required"

    try:
        asyncio.run(stop_fn(SimpleNamespace(data={})))
        assert False
    except _StubServiceValidationError as exc:
        assert exc.translation_key == "device_person_or_zone_required"

    try:
        asyncio.run(stop_fn(SimpleNamespace(data={"zone": "Kitchen"})))
        assert False
    except _StubServiceValidationError as exc:
        assert exc.translation_key == "no_active_walk_session"

    try:
        asyncio.run(clear_fn(SimpleNamespace(data={"zone": "NonExistent"})))
        assert False
    except _StubServiceValidationError as exc:
        assert exc.translation_key == "unknown_zone"
        assert exc.translation_placeholders == {"zone": "NonExistent"}


def test_stale_device_removal():
    import asyncio
    import ble_area_detection as init_mod
    from ble_area_detection.models import BleAreaRuntimeData

    rt = BleAreaRuntimeData(data={"tracked_devices": {"irk_active": {"key": "irk_active"}}})
    entry = SimpleNamespace(runtime_data=rt)
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda dom: [entry] if dom == "ble_area_detection" else [])
    )

    active_dev = SimpleNamespace(identifiers={("ble_area_detection", "irk_active")})
    stale_dev = SimpleNamespace(identifiers={("ble_area_detection", "irk_old")})

    assert asyncio.run(init_mod.async_remove_config_entry_device(hass, entry, active_dev)) is False
    assert asyncio.run(init_mod.async_remove_config_entry_device(hass, entry, stale_dev)) is True


def test_person_tracker_never_calls_states_async_set():
    from ble_area_detection.models import BleAreaRuntimeData

    async_set_called = []
    rt = BleAreaRuntimeData(
        data={
            "zones": {"Bureau": {"samples": []}},
            "tracked_devices": {"irk_abc": {"key": "irk_abc", "name": "Phone"}},
            "device_aliases": {"irk_abc": "Phone"},
            "persons": {"person.matteo": {"trackers": [{"key": "irk_abc", "kind": "phone", "charging": None}]}},
            "tracking": {"dwell_s": 0, "stale_s": 120},
        },
        live={"irk_abc": {"zone": "Bureau", "conf": 0.99, "updated": time.time()}},
    )
    entry = SimpleNamespace(runtime_data=rt)
    states_map = {
        "person.matteo": SimpleNamespace(state="home", attributes={"friendly_name": "Matteo"}),
        "sensor.phone_ble_area": SimpleNamespace(state="Bureau", attributes={}),
    }
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda dom: [entry] if dom == "ble_area_detection" else []),
        states=SimpleNamespace(
            get=lambda eid: states_map.get(eid),
            async_set=lambda *a, **k: async_set_called.append((a, k)),
            async_remove=lambda *a: None,
        ),
        bus=SimpleNamespace(async_fire=lambda *a, **k: None),
    )
    pt = PersonTracker(hass)
    pt.tick(time.time())
    assert async_set_called == []
    assert pt.status["person.matteo"]["zone"] == "Bureau"


def test_zone_quality_never_trains_without_cached_model(monkeypatch):
    zones = {
        "Kitchen": {"samples": [{"rssi": {"s1": -55.0, "s2": -80.0}}]},
        "Garage": {"samples": [{"rssi": {"s1": -85.0, "s2": -50.0}}]},
    }

    def _forbid_train(*args, **kwargs):
        raise AssertionError("ZoneNeuralModel must not be trained synchronously on the event loop")

    monkeypatch.setattr(fp, "ZoneNeuralModel", _forbid_train)
    q = fp.zone_quality(zones, "Kitchen", model=None)
    assert q["samples"] == 1
    assert q["receivers"] == 2
    assert q["accuracy"] is None
    assert q["rating"] == "training"


def test_frontend_view_removed_in_favor_of_static_paths():
    import ble_area_detection as init_mod

    assert not hasattr(init_mod, "BleAreaFrontendView")


def test_sensors_disable_polling_and_guard_hass_none():
    import ble_area_detection as init_mod
    from ble_area_detection.models import BleAreaRuntimeData
    from ble_area_detection.sensor import (
        BleAreaPersonSensor,
        BleAreaSensor,
        BleAreaZoneSensor,
        ensure_person_sensors,
        ensure_zone_sensors,
    )

    dev_ent = BleAreaSensor("Area", "ble_area_dev1", "sensor.dev1_ble_area", "dev1")
    zone_ent = BleAreaZoneSensor("Kitchen", "kitchen")
    person_ent = BleAreaPersonSensor("person.alice", "alice", "Alice")
    assert dev_ent._attr_should_poll is False
    assert zone_ent._attr_should_poll is False
    assert person_ent._attr_should_poll is False

    writes = []

    def _boom_write():
        writes.append("called")

    dev_ent.async_write_ha_state = _boom_write
    rt = BleAreaRuntimeData(
        data={
            "zones": {"Kitchen": {"samples": []}},
            "tracked_devices": {"dev1": {"key": "dev1", "name": "Phone"}},
            "persons": {"person.alice": {"trackers": [{"key": "dev1", "kind": "phone", "charging": None}]}},
            "tracking": {"dwell_s": 0, "stale_s": 120},
        },
        live={"dev1": {"zone": "Kitchen", "conf": 0.9, "updated": time.time()}},
        sensors={"sensor.dev1_ble_area": dev_ent},
        _async_add_entities=lambda ents, update_before_add=False: None,
    )
    entry = SimpleNamespace(runtime_data=rt)
    states_map = {
        "person.alice": SimpleNamespace(state="home", attributes={"friendly_name": "Alice"}),
        "sensor.dev1_ble_area": SimpleNamespace(state="Kitchen", attributes={}),
    }
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda dom: [entry] if dom == "ble_area_detection" else []),
        states=SimpleNamespace(get=lambda eid: states_map.get(eid)),
        bus=SimpleNamespace(async_fire=lambda *a, **k: None),
    )

    # Before entity.hass is set, state updates must NOT call async_write_ha_state
    init_mod._update_sensor_state(hass, "sensor.dev1_ble_area", "Kitchen", {"confidence": 0.9})
    assert dev_ent.native_value == "Kitchen"
    assert writes == []

    ensure_person_sensors(hass)
    ensure_zone_sensors(hass)
    pent = rt.person_sensors["sensor.ble_area_person_alice_area"]
    zent = rt.zone_sensors["sensor.ble_area_zone_kitchen"]
    pent.async_write_ha_state = lambda: writes.append("person")
    zent.async_write_ha_state = lambda: writes.append("zone")

    pt = PersonTracker(hass)
    pt.tick(time.time())
    assert pent.native_value == "Kitchen"
    assert zent.native_value == 1
    assert writes == []

    # Once entity.hass is attached, async_write_ha_state IS called
    dev_ent.hass = hass
    pent.hass = hass
    zent.hass = hass
    init_mod._update_sensor_state(hass, "sensor.dev1_ble_area", "Garage", {"confidence": 0.8})
    assert "called" in writes


def test_remove_zone_sensor_and_prune_person_sensors(monkeypatch):
    from homeassistant.helpers import entity_registry as er
    from ble_area_detection.models import BleAreaRuntimeData
    from ble_area_detection.sensor import (
        BleAreaPersonSensor,
        BleAreaZoneSensor,
        prune_person_sensors,
        remove_zone_sensor,
    )

    removed = []
    reg_entries = {
        "sensor.ble_area_zone_kitchen": SimpleNamespace(
            entity_id="sensor.ble_area_zone_kitchen",
            platform="ble_area_detection",
            domain="sensor",
            unique_id="ble_area_zone_kitchen",
        ),
        "sensor.ble_area_person_alice_area": SimpleNamespace(
            entity_id="sensor.ble_area_person_alice_area",
            platform="ble_area_detection",
            domain="sensor",
            unique_id="ble_area_person_alice_area",
        ),
        "sensor.ble_area_person_bob_area": SimpleNamespace(
            entity_id="sensor.ble_area_person_bob_area",
            platform="ble_area_detection",
            domain="sensor",
            unique_id="ble_area_person_bob_area",
        ),
    }

    class _FakeER:
        entities = reg_entries

        @staticmethod
        def async_get_entity_id(domain, platform, unique_id):
            for eid, e in reg_entries.items():
                if e.domain == domain and e.platform == platform and e.unique_id == unique_id:
                    return eid
            return None

        @staticmethod
        def async_remove(eid):
            removed.append(eid)
            reg_entries.pop(eid, None)

    monkeypatch.setattr(er, "async_get", lambda hass: _FakeER(), raising=False)

    rt = BleAreaRuntimeData(
        data={
            "zones": {},
            "persons": {
                "person.alice": {"trackers": [{"key": "dev1"}]},
                "person.bob": {"trackers": []},
            },
        },
        zone_sensors={"sensor.ble_area_zone_kitchen": BleAreaZoneSensor("Kitchen", "kitchen")},
        person_sensors={
            "sensor.ble_area_person_alice_area": BleAreaPersonSensor("person.alice", "alice", "Alice"),
            "sensor.ble_area_person_bob_area": BleAreaPersonSensor("person.bob", "bob", "Bob"),
        },
    )
    entry = SimpleNamespace(runtime_data=rt)
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda dom: [entry] if dom == "ble_area_detection" else [])
    )

    remove_zone_sensor(hass, "Kitchen")
    assert "sensor.ble_area_zone_kitchen" not in rt.zone_sensors
    assert "sensor.ble_area_zone_kitchen" in removed

    prune_person_sensors(hass)
    assert "sensor.ble_area_person_alice_area" in rt.person_sensors
    assert "sensor.ble_area_person_bob_area" not in rt.person_sensors
    assert "sensor.ble_area_person_bob_area" in removed


def test_tracker_no_sync_train_and_stale_zone_quality(monkeypatch):
    zones = {
        "Kitchen": {"samples": [{"rssi": {"s1": -55.0, "s2": -80.0}}]},
        "Garage": {"samples": [{"rssi": {"s1": -85.0, "s2": -50.0}}]},
    }
    tracker = fp.FingerprintTracker()

    def _forbid_train(*args, **kwargs):
        raise AssertionError("ZoneNeuralModel must not be trained synchronously")

    monkeypatch.setattr(fp, "ZoneNeuralModel", _forbid_train)
    res = tracker.update("dev1", zones, {"s1": -55.0, "s2": -80.0}, allow_sync_train=False)
    assert res["zone"] == "unknown"

    # A stale model that does not know about a newly added zone should report "training"
    stale_model = SimpleNamespace(zone_names=["Kitchen", "Garage"])
    zones_with_new = {**zones, "Bedroom": {"samples": [{"rssi": {"s1": -70.0, "s2": -70.0}}]}}
    q_new = fp.zone_quality(zones_with_new, "Bedroom", model=stale_model)
    assert q_new["rating"] == "training"
    assert q_new["accuracy"] is None

    # clear_model clears cached model and cancels any active task
    cancelled = []
    fake_task = SimpleNamespace(done=lambda: False, cancel=lambda: cancelled.append(True))
    tracker._model = stale_model
    tracker._training_task = fake_task
    tracker.clear_model()
    assert tracker.get_cached_model() is None
    assert cancelled == [True]


def test_http_registration_sidebar_sync_and_admin_guard(monkeypatch):
    import asyncio
    import ble_area_detection as init_mod
    from ble_area_detection.models import get_runtime

    static_calls = []
    view_calls = []

    class _FakeHttp:
        async def async_register_static_paths(self, configs):
            static_calls.append(configs)

        def register_view(self, view):
            view_calls.append(view)

    hass = SimpleNamespace(http=_FakeHttp(), data={"frontend_panels": {}})
    asyncio.run(init_mod._async_register_http(hass))
    asyncio.run(init_mod._async_register_http(hass))
    assert len(static_calls) == 1
    assert len(view_calls) == 1
    assert not hasattr(hass, "_ble_area_views_registered")
    assert get_runtime(hass) is None

    panel_ops = []

    async def _fake_register_panel(hass_arg, **kwargs):
        hass_arg.data["frontend_panels"][kwargs["frontend_url_path"]] = kwargs
        panel_ops.append(("register", kwargs))

    def _fake_remove_panel(hass_arg, url_path):
        hass_arg.data["frontend_panels"].pop(url_path, None)
        panel_ops.append(("remove", url_path))

    monkeypatch.setattr(init_mod.panel_custom, "async_register_panel", _fake_register_panel, raising=False)
    monkeypatch.setattr(init_mod, "async_remove_panel", _fake_remove_panel)

    entry_on = SimpleNamespace(options={"show_sidebar_panel": True})
    asyncio.run(init_mod._async_sync_sidebar_panel(hass, entry_on))
    assert panel_ops[-1][0] == "register"
    assert panel_ops[-1][1]["require_admin"] is True

    # Calling sync again while already registered must be a no-op (no flicker/re-register)
    ops_before = len(panel_ops)
    asyncio.run(init_mod._async_sync_sidebar_panel(hass, entry_on))
    assert len(panel_ops) == ops_before

    entry_off = SimpleNamespace(options={"show_sidebar_panel": False})
    asyncio.run(init_mod._async_sync_sidebar_panel(hass, entry_off))
    assert panel_ops[-1] == ("remove", "ble_area_detection")

    # Non-admin GET and POST to BleAreaAPI must be rejected with 403
    monkeypatch.setattr(
        init_mod.web,
        "Response",
        lambda status=200, text="": SimpleNamespace(status=status, text=text),
        raising=False,
    )
    req = {"hass_user": SimpleNamespace(is_admin=False)}
    resp_get = asyncio.run(init_mod.BleAreaAPI().get(req))
    assert resp_get.status == 403
    resp = asyncio.run(init_mod.BleAreaAPI().post(req))
    assert resp.status == 403

    # Internal error in BleAreaAPI.get must not leak raw exception text
    monkeypatch.setattr(init_mod, "_state_payload", lambda _h: (_ for _ in ()).throw(RuntimeError("secret-boom")))
    req_admin = SimpleNamespace(get=lambda k, d=None: SimpleNamespace(is_admin=True) if k == "hass_user" else d, app={"hass": hass})
    resp_err = asyncio.run(init_mod.BleAreaAPI().get(req_admin))
    assert resp_err.status == 500
    assert resp_err.text == "Internal server error"
    assert "secret-boom" not in resp_err.text


def test_scanner_prunes_seen_caches():
    resolver = IdentityResolver()
    engine = BleScannerEngine(SimpleNamespace(), resolver)

    # Populate stale and fresh entries in _seen_state and _seen_ts
    engine._seen_state[("s1", "aa:bb:cc:dd:ee:01")] = (1.0, 100.0, -70)
    engine._seen_state[("s1", "aa:bb:cc:dd:ee:02")] = (1.0, 500.0, -72)
    engine._seen_ts[("s1", "aa:bb:cc:dd:ee:01")] = 100.0
    engine._seen_ts[("s1", "aa:bb:cc:dd:ee:02")] = 500.0
    engine._seen_state[("s2", "aa:bb:cc:dd:ee:03")] = (1.0, 500.0, -68)
    engine._seen_ts[("s2", "aa:bb:cc:dd:ee:03")] = 500.0

    # Ignoring s2 immediately clears its seen caches
    engine.set_ignored_scanners(["s2"])
    assert ("s2", "aa:bb:cc:dd:ee:03") not in engine._seen_state
    assert ("s2", "aa:bb:cc:dd:ee:03") not in engine._seen_ts

    # Pruning at t=520 with stale_timeout=25 -> cutoff = 520 - 300 = 220 -> drops t=100, keeps t=500
    engine._prune_seen_caches(now_mono=520.0, stale_timeout=25.0)
    assert ("s1", "aa:bb:cc:dd:ee:01") not in engine._seen_state
    assert ("s1", "aa:bb:cc:dd:ee:01") not in engine._seen_ts
    assert ("s1", "aa:bb:cc:dd:ee:02") in engine._seen_state
    assert ("s1", "aa:bb:cc:dd:ee:02") in engine._seen_ts

    # Cap eviction bounds both caches at MAX_SEEN_CACHE_SIZE even when all entries are fresh
    from ble_area_detection.ble_scanner import MAX_SEEN_CACHE_SIZE

    for i in range(MAX_SEEN_CACHE_SIZE + 25):
        mac = f"aa:bb:cc:{(i >> 16) & 0xff:02x}:{(i >> 8) & 0xff:02x}:{i & 0xff:02x}"
        engine._seen_state[("s1", mac)] = (1.0, 600.0 + i * 0.001, -70)
        engine._seen_ts[("s1", mac)] = 600.0 + i * 0.001
    engine._prune_seen_caches(now_mono=610.0, stale_timeout=25.0)
    assert len(engine._seen_state) == MAX_SEEN_CACHE_SIZE
    assert len(engine._seen_ts) == MAX_SEEN_CACHE_SIZE


def test_ensure_zone_sensors_respects_manual_area_clear(monkeypatch):
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import entity_registry as er
    from ble_area_detection.models import BleAreaRuntimeData
    from ble_area_detection.sensor import ensure_zone_sensors

    reg_entry = SimpleNamespace(entity_id="sensor.ble_area_zone_kitchen", area_id=None)
    updates = []

    class _FakeER:
        @staticmethod
        def async_get_entity_id(domain, platform, unique_id):
            return "sensor.ble_area_zone_kitchen" if unique_id == "ble_area_zone_kitchen" else None

        @staticmethod
        def async_get(eid):
            return reg_entry if eid == "sensor.ble_area_zone_kitchen" else None

        @staticmethod
        def async_update_entity(eid, **kwargs):
            updates.append((eid, kwargs))
            if "area_id" in kwargs:
                reg_entry.area_id = kwargs["area_id"]

    class _FakeAR:
        @staticmethod
        def async_list_areas():
            return [SimpleNamespace(id="area_kitchen", name="Kitchen", aliases=[])]

    monkeypatch.setattr(er, "async_get", lambda hass: _FakeER(), raising=False)
    monkeypatch.setattr(ar, "async_get", lambda hass: _FakeAR(), raising=False)

    rt = BleAreaRuntimeData(
        data={"zones": {"Kitchen": {"samples": []}}},
        _async_add_entities=lambda ents, update_before_add=False: None,
    )
    entry = SimpleNamespace(runtime_data=rt)
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda dom: [entry] if dom == "ble_area_detection" else [])
    )

    ensure_zone_sensors(hass)
    assert reg_entry.area_id == "area_kitchen"
    assert len(updates) == 1

    # User manually unassigns area in HA; subsequent ensure_zone_sensors must NOT overwrite it
    reg_entry.area_id = None
    ensure_zone_sensors(hass)
    assert reg_entry.area_id is None
    assert len(updates) == 1


def test_background_training_uses_background_task_and_cancels_superseded(monkeypatch):
    import asyncio

    tracker = fp.FingerprintTracker()
    created_tasks = []

    def _fake_bg_task(coro, name=None):
        task = asyncio.create_task(coro)
        created_tasks.append((name, task))
        return task

    async def _slow_fit(hass_zones):
        zones1 = {"Kitchen": {"samples": [{"rssi": {"s1": -55.0}}], "updated_at": 1.0}}
        zones2 = {"Kitchen": {"samples": [{"rssi": {"s1": -55.0}}, {"rssi": {"s1": -56.0}}], "updated_at": 2.0}}
        hass = SimpleNamespace(async_create_background_task=_fake_bg_task)
        t1 = tracker.start_background_training(hass, zones1)
        t2 = tracker.start_background_training(hass, zones2)
        assert t1 is not None and t2 is not None and t1 is not t2
        assert created_tasks[0][0] == "ble_area_detection_train"
        await asyncio.gather(t1, t2, return_exceptions=True)
        assert t1.cancelled()
        assert tracker.get_cached_model() is not None

    asyncio.run(_slow_fit(None))


def test_setup_entry_registers_callback_reg_listeners(monkeypatch):
    import asyncio
    import ble_area_detection as init_mod

    listeners = {}

    class _FakeBus:
        @staticmethod
        def async_listen(event_type, listener):
            listeners[event_type] = listener
            return lambda: None

    async def _fake_load_data(hass):
        return {"zones": {}, "tracked_devices": {}, "ignored_scanners": []}

    async def _fake_noop(*args, **kwargs):
        return None

    created_bg = []

    def _fake_bg(hass, coro, name=None):
        coro.close()
        created_bg.append(name)
        return SimpleNamespace(cancel=lambda: None)

    monkeypatch.setattr(init_mod, "load_data", _fake_load_data)
    monkeypatch.setattr(init_mod, "_async_register_http", _fake_noop)
    monkeypatch.setattr(init_mod, "_async_sync_sidebar_panel", _fake_noop)

    entry = SimpleNamespace(
        data={},
        options={},
        runtime_data=None,
        add_update_listener=lambda fn: (lambda: None),
        async_on_unload=lambda fn: None,
        async_create_background_task=_fake_bg,
    )
    hass = SimpleNamespace(
        bus=_FakeBus(),
        data={"frontend_panels": {}},
        config_entries=SimpleNamespace(
            async_entries=lambda dom: [entry] if dom == "ble_area_detection" else [],
            async_forward_entry_setups=_fake_noop,
        ),
    )

    ok = asyncio.run(init_mod.async_setup_entry(hass, entry))
    assert ok is True
    assert "device_registry_updated" in listeners
    assert "area_registry_updated" in listeners
    assert getattr(listeners["device_registry_updated"], "_hass_callback", False) is True
    assert getattr(listeners["area_registry_updated"], "_hass_callback", False) is True


def test_async_ensure_model_survives_cancelled_training_task():
    import asyncio

    async def _run():
        tracker = fp.FingerprintTracker()
        zones1 = {"Kitchen": {"samples": [{"rssi": {"s1": -55.0}}], "updated_at": 1.0}}
        zones2 = {"Kitchen": {"samples": [{"rssi": {"s1": -55.0}}, {"rssi": {"s1": -56.0}}], "updated_at": 2.0}}

        gate = asyncio.Event()
        first_started = asyncio.Event()
        call_count = 0

        async def _fake_executor(fn):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                first_started.set()
                await gate.wait()
            return fn()

        hass = SimpleNamespace(
            async_create_background_task=lambda coro, name=None: asyncio.create_task(coro),
            async_add_executor_job=_fake_executor,
        )

        waiter = asyncio.create_task(tracker.async_ensure_model(hass, zones1))
        await first_started.wait()

        # Superseding the in-flight training cancels task 1; async_ensure_model must not raise CancelledError.
        t2 = tracker.start_background_training(hass, zones2)
        assert t2 is not None
        res = await waiter
        assert res is None or isinstance(res, fp.ZoneNeuralModel)

        # Next tick picks up the new training and produces a trained model.
        model = await tracker.async_ensure_model(hass, zones2)
        assert model is not None
        assert tracker.needs_training(zones2) is False

        # Cancelling via clear_model while awaiting must also not raise CancelledError.
        call_count = 0
        first_started.clear()
        tracker.clear_model()
        waiter2 = asyncio.create_task(tracker.async_ensure_model(hass, zones1))
        await first_started.wait()
        tracker.clear_model()
        assert await waiter2 is None

        # Cancelling the awaiting caller itself must still propagate CancelledError.
        call_count = 0
        first_started.clear()
        waiter3 = asyncio.create_task(tracker.async_ensure_model(hass, zones1))
        await first_started.wait()
        waiter3.cancel()
        cancelled = False
        try:
            await waiter3
        except asyncio.CancelledError:
            cancelled = True
        assert cancelled is True
        tracker.stop_background_training()

    asyncio.run(_run())


def test_parse_irk_base64_reverses_byte_order():
    import base64

    irk_hex = "00112233445566778899aabbccddeeff"
    expected_bytes = bytes.fromhex(irk_hex)
    irk_b64 = base64.b64encode(bytes(reversed(expected_bytes))).decode("ascii")

    parsed_hex = parse_irk(irk_hex)
    parsed_b64 = parse_irk(irk_b64)
    assert parsed_hex == expected_bytes
    assert parsed_b64 == expected_bytes
    assert irk_key_from_bytes(parsed_b64) == irk_key_from_bytes(parsed_hex)

    resolver = IdentityResolver(encrypt_fn=_fake_encrypt)
    key = irk_key_from_bytes(parsed_b64)
    resolver.sync_irk_entries({key: {"name": "Phone", "irk": irk_b64}})
    resolver.sync_tracked_devices({key: {"key": key, "type": "private_ble", "name": "Phone"}})

    rpa = _make_rpa(expected_bytes, b"\x01\x02\x03")
    assert resolver.resolve(rpa, now=10.0) == key


def test_async_ensure_model_handles_training_failure_without_retry_loop():
    import asyncio

    async def _run():
        tracker = fp.FingerprintTracker()
        zones1 = {"Kitchen": {"samples": [{"rssi": {"s1": -55.0}}], "updated_at": 1.0}}
        zones2 = {"Kitchen": {"samples": [{"rssi": {"s1": -55.0}}, {"rssi": {"s1": -56.0}}], "updated_at": 2.0}}
        zones3 = {"Kitchen": {"samples": [{"rssi": {"s1": -55.0}}, {"rssi": {"s1": -57.0}}], "updated_at": 3.0}}

        fail_next = False
        calls = 0

        async def _fake_executor(fn):
            nonlocal calls
            calls += 1
            if fail_next:
                raise RuntimeError("boom")
            return fn()

        hass = SimpleNamespace(
            async_create_background_task=lambda coro, name=None: asyncio.create_task(coro),
            async_add_executor_job=_fake_executor,
        )

        # Initial training succeeds.
        m1 = await tracker.async_ensure_model(hass, zones1)
        assert m1 is not None
        assert calls == 1

        # Subsequent training fails: must not raise, must keep previous model, and must not retry same sig.
        fail_next = True
        m_after_fail = await tracker.async_ensure_model(hass, zones2)
        assert m_after_fail is m1
        assert calls == 2
        assert tracker.needs_training(zones2) is False
        assert await tracker.async_ensure_model(hass, zones2) is m1
        assert calls == 2

        # Changing zones clears the skip and trains normally again.
        fail_next = False
        assert tracker.needs_training(zones3) is True
        m3 = await tracker.async_ensure_model(hass, zones3)
        assert m3 is not None and m3 is not m1
        assert calls == 3

        # clear_model() also clears _failed_sig so retrying the same zones works after reset.
        fail_next = True
        await tracker.async_ensure_model(hass, zones2)
        assert tracker.needs_training(zones2) is False
        tracker.clear_model()
        assert tracker.needs_training(zones2) is True

    asyncio.run(_run())
