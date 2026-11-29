"""Tests for the standalone ble_area_detection integration."""
import sys
import time
import types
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
    "homeassistant.util",
    "homeassistant.util.unit_conversion",
    "homeassistant.helpers",
    "homeassistant.helpers.config_validation",
    "homeassistant.helpers.storage",
    "homeassistant.helpers.entity",
    "homeassistant.helpers.area_registry",
    "homeassistant.helpers.device_registry",
    "homeassistant.helpers.entity_registry",
    "homeassistant.components",
    "homeassistant.components.http",
    "homeassistant.components.frontend",
    "homeassistant.components.panel_custom",
    "homeassistant.components.sensor",
):
    sys.modules.setdefault(mod_name, types.ModuleType(mod_name))

sys.modules["aiohttp"].web = types.SimpleNamespace(Response=object, FileResponse=object, json_response=lambda d: d)
sys.modules["voluptuous"].Schema = lambda s: s
sys.modules["voluptuous"].Required = lambda k, **kw: k
sys.modules["homeassistant"].config_entries = sys.modules["homeassistant.config_entries"]
sys.modules["homeassistant.config_entries"].ConfigFlow = type("ConfigFlow", (), {"__init_subclass__": classmethod(lambda cls, **k: None)})
sys.modules["homeassistant.config_entries"].OptionsFlow = object
sys.modules["homeassistant.const"].Platform = types.SimpleNamespace(SENSOR="sensor")
sys.modules["homeassistant.const"].UnitOfLength = types.SimpleNamespace(METERS="m")
sys.modules["homeassistant.util.unit_conversion"].DistanceConverter = types.SimpleNamespace(VALID_UNITS={"m"})
sys.modules["homeassistant.components.http"].HomeAssistantView = object
sys.modules["homeassistant.components.frontend"].async_remove_panel = lambda *a, **k: None
sys.modules["homeassistant.core"].HomeAssistant = object
sys.modules["homeassistant.core"].callback = lambda f: f
sys.modules["homeassistant.util"].slugify = lambda s: str(s).lower().replace(" ", "_")
sys.modules["homeassistant.helpers.config_validation"].config_entry_only_config_schema = lambda d: (lambda c: c)
sys.modules["homeassistant.helpers.storage"].Store = object
sys.modules["homeassistant.helpers.entity"].DeviceInfo = dict
sys.modules["homeassistant.components.sensor"].SensorEntity = object

from ble_area_detection import fingerprinting as fp  # noqa: E402
from ble_area_detection.persons import PersonTracker  # noqa: E402
from ble_area_detection.sensor import entity_target  # noqa: E402


def test_mlp_classification_and_pocket_invariance():
    zones = {
        "Kitchen": {
            "samples": [
                {"distances": {"r_k": 1.5, "r_g": 4.2, "r_l": 5.0}},
                {"distances": {"r_k": 2.8, "r_g": 2.2, "r_l": 6.0}},
                {"distances": {"r_k": 2.0, "r_g": 3.5, "r_l": 5.5}},
            ]
        },
        "Garage": {
            "samples": [
                {"distances": {"r_k": 6.0, "r_g": 1.2, "r_l": 9.5}},
                {"distances": {"r_k": 7.5, "r_g": 2.0, "r_l": 11.0}},
                {"distances": {"r_k": 6.8, "r_g": 1.6, "r_l": 10.2}},
            ]
        },
    }
    assert fp.classify_sample(zones, {"r_k": 2.7, "r_g": 2.3, "r_l": 5.9})["zone"] == "Kitchen"
    assert fp.classify_sample(zones, {"r_k": 1.5 * 1.8, "r_g": 4.2 * 1.8, "r_l": 5.0 * 1.8})["zone"] == "Kitchen"
    assert fp.classify_sample(zones, {"r_k": 25.0, "r_g": 28.0, "r_l": 30.0})["zone"] == "unknown"


def test_walk_session_dedup_and_merge():
    mgr = fp.WalkSessionManager()
    mgr.start("Bureau", "gsm_matteo", now=100.0)
    assert mgr.record("gsm_matteo", {"r1": 2.0, "r2": 4.0}, now=101.0)
    assert not mgr.record("gsm_matteo", {"r1": 2.0, "r2": 4.0}, now=102.0)
    assert mgr.record("gsm_matteo", {"r1": 2.5, "r2": 3.5}, now=102.0)
    stopped = mgr.stop("gsm_matteo")
    assert len(stopped["samples"]) == 2
    store = {"zones": {}}
    entry = fp.merge_walk_samples(store, "Bureau", stopped["samples"])
    assert len(entry["samples"]) == 2


def test_entity_target_and_person_tracker_with_alias():
    now = time.time()
    states_map = {
        "person.matteo": SimpleNamespace(state="home", attributes={"friendly_name": "Matteo"}),
        "sensor.gsm_matteo_ble_area": SimpleNamespace(state="Bureau", attributes={}),
    }
    written = {}

    class _States:
        @staticmethod
        def get(eid):
            return states_map.get(eid)

        @staticmethod
        def async_set(eid, val, attrs):
            written[eid] = (val, attrs)

        @staticmethod
        def async_remove(eid):
            written.pop(eid, None)

    hass = SimpleNamespace(
        states=_States(),
        bus=SimpleNamespace(async_fire=lambda *a, **k: None),
        data={"ble_area_detection": {
            "data": {
                "zones": {"Bureau": {"samples": []}},
                "device_aliases": {"bermuda_123": "Gsm matteo"},
                "persons": {"person.matteo": {"trackers": [{"key": "bermuda_123", "kind": "phone", "charging": None}]}},
                "tracking": {"dwell_s": 0, "still_min": 10, "moved_recent_s": 120, "stale_s": 120},
            },
            "live": {"bermuda_123": {"zone": "Bureau", "conf": 0.99, "updated": now}},
        }},
    )

    eid, label = entity_target(hass, "bermuda_123", "ble_area", "Area")
    assert eid == "sensor.gsm_matteo_ble_area"
    assert label == "Area"

    pt = PersonTracker(hass)
    pt.tick(now)
    assert written["sensor.ble_area_person_matteo_area"][0] == "Bureau"
    assert written["sensor.ble_area_zone_bureau"][0] == "1"
    assert pt.status["person.matteo"]["trackers"]["bermuda_123"] == "active"


def test_person_tracker_falls_back_to_live_and_cached_sensor():
    now = time.time()
    written = {}

    class _States:
        @staticmethod
        def get(eid):
            if eid == "person.matteo":
                return SimpleNamespace(state="not_home", attributes={"friendly_name": "Matteo"})
            if eid == "sensor.custom_renamed_area":
                return SimpleNamespace(state="Bureau", attributes={})
            return None

        @staticmethod
        def async_set(eid, state, attrs=None):
            written[eid] = (state, attrs or {})

        @staticmethod
        def async_remove(eid):
            written.pop(eid, None)

    hass = SimpleNamespace(
        states=_States(),
        bus=SimpleNamespace(async_fire=lambda *a, **k: None),
        data={"ble_area_detection": {
            "data": {
                "zones": {"Bureau": {"samples": []}},
                "device_aliases": {},
                "persons": {"person.matteo": {"trackers": [{"key": "bermuda_123", "kind": "phone", "charging": None}]}},
                "tracking": {"dwell_s": 0, "still_min": 10, "moved_recent_s": 120, "stale_s": 120},
            },
            "sensors": {"sensor.bermuda_123_ble_area": SimpleNamespace(entity_id="sensor.custom_renamed_area", _state="Bureau")},
            "live": {"bermuda_123": {"zone": "Bureau", "conf": 0.95, "updated": now}},
        }},
    )
    pt = PersonTracker(hass)
    pt.tick(now)
    assert written["sensor.ble_area_person_matteo_area"][0] == "Bureau"
    assert written["sensor.ble_area_zone_bureau"][0] == "1"
