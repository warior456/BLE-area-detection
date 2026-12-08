# BLE Area Detection — Quality Scale Roadmap (Silver / Gold / Platinum)

This plan prioritizes the remaining Home Assistant Integration Quality Scale rules beyond Bronze, ordered by **effort-to-improvement ratio** so each wave delivers maximum practical value with clean, feature-by-feature commits.

---

## Wave 1 — Highest Effort-to-Impact Ratio (Quick, Massive Wins)

### 1. `diagnostics` (Gold)
- **Why it matters:** BLE room detection issues (missing proxies, stale RSSI, wrong predictions, alias mismatches, timeout settings) are difficult to diagnose from logs alone.
- **Changes:**
  - Create `custom_components/ble_area_detection/diagnostics.py` implementing `async_get_config_entry_diagnostics(hass: HomeAssistant, entry: BleAreaConfigEntry) -> dict[str, Any]`.
  - Redact sensitive identifiers (MAC addresses / keys / person IDs if needed) via `homeassistant.components.diagnostics.async_redact_data`.
  - Include:
    - Effective `ble_config` (`poll_interval`, `walk_poll_interval`, `stale_timeout`, `smoothing_window`, `aggregation_mode`, `rssi_filter`, `unknown_threshold`) and `entry.options`.
    - Scanner health summary (`BleScannerEngine.scanner_health_list()`).
    - Model summary (trained vs untrained, area names, sample counts per area, feature count — no raw bloat).
    - Tracked device count, per-device timeout overrides, and active walk/spot calibration status.
- **Verification:** Unit test calling `async_get_config_entry_diagnostics` and asserting redaction + expected top-level keys.

### 2. `action-exceptions` (Silver) + `exception-translations` (Gold)
- **Why it matters:** Currently `_start`, `_stop`, and `_clear` in `custom_components/ble_area_detection/__init__.py` raise plain `ValueError` or silently `return` when `zone` is empty. Raising proper HA exceptions gives immediate UI toasts and clean automation failures, localized via `translations/en.json`.
- **Changes:**
  - In `_register_services` (`custom_components/ble_area_detection/__init__.py`):
    - Raise `HomeAssistantError(translation_domain=DOMAIN, translation_key="integration_not_loaded")` when runtime data / `WalkSessionManager` is unavailable.
    - Raise `ServiceValidationError(translation_domain=DOMAIN, translation_key=...)` for missing `zone` / `device` / `person`, unknown `zone` in `zone_calibration_clear`, or person without tracked BLE devices.
  - Add `"exceptions"` entries to `custom_components/ble_area_detection/translations/en.json`.
- **Verification:** Unit tests verifying `ServiceValidationError` and `HomeAssistantError` on invalid service inputs and unloaded state.

### 3. `stale-devices` (Gold)
- **Why it matters:** Users who untrack a BLE device currently keep an orphaned HA Device entry until they remove/re-add the integration.
- **Changes:**
  - Implement `async_remove_config_entry_device(hass: HomeAssistant, entry: BleAreaConfigEntry, device_entry: dr.DeviceEntry) -> bool` in `custom_components/ble_area_detection/__init__.py`.
  - Extract the device key from `device_entry.identifiers` (`(DOMAIN, key)`). Return `True` if the device is no longer in `tracked_devices` (allowing deletion from the UI), and `False` if it is still actively tracked.
- **Verification:** Unit test for `async_remove_config_entry_device` returning `False` for actively tracked devices and `True` for untracked devices.

---

## Wave 2 — High-Impact UX & Reliability

### 4. `entity-unavailable` + `log-when-unavailable` (Silver)
- **Why it matters:** Preserve the existing rule of keeping the last known room when a *device* stops transmitting (`rssi_map` empty unless `away_timeout > 0`), **but** mark entities `unavailable` when *zero Bluetooth scanners/adapters* are online (`online_scanners()` is empty), logging once on transition to unavailable and once on recovery.
- **Changes:**
  - Track scanner availability state in `BleAreaRuntimeData` (`models.py`) and update `_state_payload` / tracking loop in `__init__.py`.
  - Expose `_attr_available` on `BleAreaSensor`, `BleAreaZoneSensor`, and `BleAreaPersonSensor` in `sensor.py`.
  - Emit a single `_LOGGER.warning(...)` when scanners drop to 0 and a single `_LOGGER.info(...)` when at least one scanner returns.
- **Verification:** Unit test simulating 0 online scanners -> sensors `available == False` -> scanner recovery -> `available == True`, asserting single log transition each way.

### 5. `entity-translations` & `icon-translations` (Gold)
- **Why it matters:** Removes hardcoded English strings and icon logic from Python, enables community translations, and avoids extra state-machine overhead.
- **Changes:**
  - Add `_attr_translation_key` on `BleAreaSensor`, `BleAreaZoneSensor`, and `BleAreaPersonSensor` in `sensor.py`.
  - Add `"entity": {"sensor": {...}}` in `custom_components/ble_area_detection/translations/en.json`.
  - Create `custom_components/ble_area_detection/icons.json` mapping entity translation keys and states (e.g., `unknown`, `away`, detected area).
- **Verification:** Validate JSON files, run test suite ensuring entity names/unique IDs remain intact without breaking existing entity IDs.

### 6. `reconfiguration-flow` (Gold)
- **Why it matters:** Lets users re-verify Bluetooth availability or adjust core integration settings from **Reconfigure** without deleting the config entry and losing calibrated fingerprints.
- **Changes:**
  - Add `async_step_reconfigure` in `custom_components/ble_area_detection/config_flow.py` (re-checking active Bluetooth scanners and updating entry/options cleanly).
  - Add `"step": {"reconfigure": ...}` and `"abort": {"reconfigure_successful": ...}` in `translations/en.json`.
- **Verification:** Add config flow reconfigure test (success + `no_bluetooth_scanners` error recovery) in `tests/test_ble_area_detection.py`.

---

## Wave 3 — Higher Effort, Long-Term Polish

### 7. `entity-category` + `entity-disabled-by-default` (Gold)
- **Why it matters:** Exposes secondary telemetry (e.g., prediction confidence, active scanner count, model status) as native HA diagnostic entities without cluttering default dashboards.
- **Changes:**
  - Add diagnostic sensor(s) with `EntityCategory.DIAGNOSTIC` in `sensor.py`; set `entity_registry_enabled_default = False` for noisy/high-frequency per-scanner or debug sensors.

### 8. `test-coverage` > 95% (Silver)
- **Why it matters:** Prevents regressions across state transitions (`stale_timeout`, `away_timeout`, device alias sync, walk confirmation, async model training cancellation/progress, `habluetooth` freshness checks).
- **Changes:**
  - Expand `tests/test_ble_area_detection.py` (or split into focused test modules under `tests/`) to cover `ble_scanner.py`, `persons.py`, `storage.py`, `fingerprinting.py`, and `__init__.py` tracking loop paths.
  - Add coverage reporting (`pytest --cov=custom_components/ble_area_detection`) to CI.

### 9. `strict-typing` (Platinum) & `async-dependency` Audit (Platinum)
- **Why it matters:** Catches `Optional` / `dict` / alias type bugs statically in CI and guarantees zero blocking work on Home Assistant's event loop (especially NumPy/SciPy training & inference on Raspberry Pi).
- **Changes:**
  - Add `mypy` configuration and fix remaining strict type annotations across `custom_components/ble_area_detection/*.py`.
  - Audit prediction/normalization paths to ensure any non-trivial CPU work runs in `async_add_executor_job`.

### 10. `docs-use-cases` & `docs-troubleshooting` (Gold)
- **Why it matters:** Improves first-time calibration accuracy and reduces support questions.
- **Changes:**
  - Expand `README.md` with automation examples (room-based lighting, sleeping-phone `away_timeout` setup, multi-floor calibration) and troubleshooting (iOS/Android randomized MACs & IRK, ESPHome proxy placement, overlapping rooms).

---

## Tracking
Update `custom_components/ble_area_detection/quality_scale.yaml` incrementally as each rule is completed and verified with:
- `compileall -q custom_components/ble_area_detection tests`
- `pytest tests/ -q`
- `node --check` on `ble-area-panel.js` & inline `<script>` check on `index.html`
- Rebuild `dist/ble_area_detection.tar.gz`
