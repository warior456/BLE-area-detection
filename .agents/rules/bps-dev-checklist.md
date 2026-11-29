---
trigger: always_on
---

# BPS Development Pitfalls & Checklist
# BLE Area Detection Development Checklist

1. **No native browser dialogs in panel JS:** Never use `window.prompt()`, `alert()`, or `confirm()` in `frontend/script.js`. The panel runs inside an `<iframe>` where Home Assistant and the Companion App block them. Use inline DOM inputs/buttons instead.
2. **Never clobber open `<select>` elements on polls:** Only update `<select>.innerHTML` when the serialized option list actually changed and `document.activeElement !== sel`, so mobile dropdowns do not close/reopen mid-selection.
3. **Trace all consumers when renaming/aliasing devices or entities:** Any device alias or entity-ID rename must stay synchronized across `sensor.py` (`_entity_target`, `normalize_bps_registry_entity_ids*`, `sensors_cache`), `__init__.py` (`_fingerprints_payload`, `_settings_payload`), and `bps_settings["persons"]` (`persons.py`) so devices do not duplicate or become `not tracked`.
4. **Never retrain ML models per-zone on HTTP GET polls:** Reuse the cached `FingerprintTracker` model in `_fingerprints_payload` and `zone_quality`.
5. **Always verify & rebuild before finishing:** Run `py_compile`, `pytest tests/ -q`, `node --check` on frontend JS, and rebuild `dist/bps_dev` + `.tar.gz` archives.
1. **No native browser dialogs in panel JS:** Never use `window.prompt()`, `alert()`, or `confirm()` in `frontend/index.html`. The panel runs inside an `<iframe>` where Home Assistant and the Companion App block them. Use inline DOM inputs/buttons instead.
2. **Never clobber open `<select>` elements on polls:** Only update `<select>.innerHTML` when the serialized option list actually changed and `document.activeElement !== sel`.
3. **Trace all consumers when renaming/aliasing devices:** Device aliases must stay synchronized across `sensor.py` (`entity_target`, `bermuda_device_name`, `apply_device_alias`), `__init__.py` (`_state_payload`), and `persons.py` (`PersonTracker._alias_maps`).
4. **Keep read/poll paths cheap:** Reuse the cached `FingerprintTracker` model in `_state_payload` and `zone_quality`.
5. **Always verify & rebuild before finishing:** Run `py_compile`, `pytest tests/ -q`, `node --check` on `ble-area-panel.js`, and rebuild `dist/ble_area_detection.tar.gz`.
6. **Always use git with descriptive commits:** Commit all completed changes with clear, descriptive commit messages (e.g. `feat: ...`, `fix: ...`, `docs: ...`).
