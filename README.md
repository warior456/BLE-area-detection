# BLE Area Learning

Map-free, walk-calibrated BLE room/area tracking for Home Assistant using [Bermuda](https://github.com/agittins/bermuda) distance sensors.

## Features
- **Walk-based calibration:** Pick an existing Home Assistant Area (or custom name), select a tracked device, click **Start Walk**, and walk around the room. Append extra walks anytime to reinforce weak spots.
- **MLP Neural Network classifier:** Trained on log-distances, mean-centered relative log-distances (invariant to phone-in-pocket attenuation), and receiver visibility masks, with an `unknown` out-of-distribution guard and temporal hysteresis.
- **Native Home Assistant entities:**
  - `sensor.<device>_ble_area` & `sensor.<device>_ble_nearest_area` (auto-uses Bermuda's HA Device Registry names)
  - `sensor.ble_area_person_<id>_area` (multi-tracker priority with dwell hysteresis)
  - `sensor.ble_area_zone_<area>` (people count, auto-assigned to the matching HA Area)
- **1-click Bermuda sensor enabler:** Enable `Distance to …` sensors from the **BLE Areas** panel and automatically enable new receivers added later.

## Recommended Recorder Exclusion
To avoid writing high-frequency `distance_to` sensor history to disk, add to `/config/configuration.yaml`:

```yaml
recorder:
  exclude:
    entity_globs:
      - sensor.*_distance_to_*
```
