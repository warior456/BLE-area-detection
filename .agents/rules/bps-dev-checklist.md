---
trigger: always_on
---

# BLE Area Detection Development Checklist

1. **No native browser dialogs in panel JS:** Never use `window.prompt()`, `alert()`, or `confirm()` in `frontend/index.html`. The panel runs inside an `<iframe>` where Home Assistant and the Companion App block them. Use inline DOM inputs/buttons instead.
2. **Never clobber open `<select>` elements on polls:** Only update `<select>.innerHTML` when the serialized option list actually changed and `document.activeElement !== sel`.
3. **Trace all consumers when renaming/aliasing devices:** Device aliases must stay synchronized across `sensor.py` (`entity_target`, `bermuda_device_name`, `apply_device_alias`), `__init__.py` (`_state_payload`), and `persons.py` (`PersonTracker._alias_maps`).
4. **Keep read/poll paths cheap:** Reuse the cached `FingerprintTracker` model in `_state_payload` and `zone_quality`.
5. **Always verify & rebuild before finishing:** Run `py_compile`, `pytest tests/ -q`, `node --check` on `ble-area-panel.js`, inline `<script>` check on `index.html`, and rebuild `dist/ble_area_detection.tar.gz`.
6. **Always use git with conventional commit prefixes:** Prefix every commit with `feat:`, `fix:`, `add:`, `perf:`, `refactor:`, `docs:`, or `chore:` so `.github/workflows/release.yml` sorts the release changelog into Features, Fixes, and Additions.
