---
trigger: always_on
---

# BLE Area Detection Development Checklist

1. **No native browser dialogs in panel JS:** Never use `window.prompt()`, `alert()`, or `confirm()` in `frontend/index.html`. The panel runs inside an `<iframe>` where Home Assistant and the Companion App block them. Use inline DOM inputs/buttons instead.
2. **Never clobber open `<select>` elements on polls (and reset confirmation state):** Only update `<select>.innerHTML` when the serialized option list actually changed and `document.activeElement !== sel`. For confirmation bars (e.g. `walkConfirmBar`), initialize `<select>` values explicitly when a new pending item appears and reset them on close so `syncSelect()` doesn't reuse the previous item's selection.
3. **Trace all consumers when renaming/aliasing devices:** Device aliases must stay synchronized across `sensor.py` (`entity_target`, `tracked_device_name`, `apply_device_alias` with `name=None` / `name_by_user=None`), `__init__.py` (`_state_payload` and `device_registry_updated`), and `persons.py` (`PersonTracker._alias_maps` and `entity_registry` lookup in `_info`).
4. **Keep read/poll paths cheap:** Reuse the cached `FingerprintTracker` model in `_state_payload` and `zone_quality`.
5. **Preserve last known room on empty `rssi_map`:** When a device stops transmitting (e.g. phone sleeping at night), keep its last known room on `sensor.<dev>_ble_area` unless an explicit per-device `away_timeout > 0` has elapsed.
6. **Always verify & rebuild before finishing:** Run `compileall -q custom_components/ble_area_detection tests` (avoid unexpanded `*.py` globs in PowerShell), run `pytest tests/ -q` directly (not `python -m pytest`, and import `from ble_area_detection...` in tests so CI passes), run `node --check` on `ble-area-panel.js`, run the inline `<script>` check on `index.html`, and rebuild `dist/ble_area_detection.tar.gz`.
7. **Commit feature-by-feature with clean unpushed history:** Never bundle multiple features into one commit, and fold fixes for unpushed commits into the original feature commit (instead of adding a `fix:` commit for unreleased code) so `.github/workflows/release.yml` generates clean, logical release notes.
8. **Use `(beta)` scope for beta-only fixes & pre-release tags:** For pre-releases, tag with a hyphenated version (e.g., `v0.2.7-beta.1`) and match `manifest.json` so `.github/workflows/release.yml` marks it as a GitHub pre-release. Prefix fixes for beta-only issues or release-prep commits with `(beta)` (e.g., `fix(beta): ...`, `chore(beta): ...`) so they appear in beta release notes but are excluded when generating stable release notes.
