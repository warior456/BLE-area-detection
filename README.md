# BLE Area Learning

Room-level Bluetooth presence for Home Assistant — **no floor plan required**.

Instead of drawing rooms on a map or placing receivers on coordinates, you simply walk around each room for ~20–30 seconds with your phone or smartwatch. **BLE Area Learning** learns the Bluetooth signal fingerprint of each room from your [Bermuda](https://github.com/agittins/bermuda) receivers and tells Home Assistant which room each device and person is in.

---

## Requirements

- [Bermuda BLE Trilateration](https://github.com/agittins/bermuda) installed and seeing your ESPHome Bluetooth proxies / receivers.
- At least one tracked phone, watch, or BLE tag configured in Bermuda.

---

## Installation

### Option 1: HACS (Recommended)
1. Open **HACS → Integrations → ⋮ → Custom repositories**.
2. Add `https://github.com/warior456/BLE-area-detection` with category **Integration**.
3. Search for **BLE Area Learning**, download it, and **restart Home Assistant**.

### Option 2: Manual
1. Copy `custom_components/ble_area_learning` into your Home Assistant `/config/custom_components/` folder.
2. **Restart Home Assistant**.

### Add the Integration
Go to **Settings → Devices & services → Add integration**, search for **BLE Area Learning**, and click **Submit** (you can click **Skip and finish** on the area-assignment popup since phones and watches move between rooms).

---

## Quick Start

1. Open **BLE Areas** in the Home Assistant sidebar.
2. **Enable Bermuda distance sensors** (one-time per device):
   - Scroll to **Bermuda Devices** at the bottom and click **Enable** next to your phone/watch/tag.
   - New receivers you add later are enabled automatically for active devices.
3. **Walk-calibrate each room:**
   - Pick an existing Home Assistant **Area** (or choose **Custom name…**), select the **Floor**, and select your **Tracked Device**.
   - Click **Start Walk** and walk slowly around the edges and middle of the room for 20–30 seconds.
   - Click **Stop & Save Walk**.
   - Repeat for your other rooms. If a corner or doorway ever misbehaves later, select that room with **Append to existing samples** turned on and do a quick 10-second walk in that spot.
4. **Link devices to people (optional):**
   - Under **Persons**, link your Home Assistant people to their phone/watch trackers in priority order and click **Save Persons**.

---

## Entities Created

For each tracked device (automatically using the friendly name from Home Assistant/Bermuda, or your custom name from **Rename**):
- **`sensor.<device>_ble_area`** — Current calibrated room (or `unknown` when far from all calibrated rooms), with `confidence` and `floor` attributes.
- **`sensor.<device>_ble_nearest_area`** — Closest matching room.

For each configured person:
- **`sensor.ble_area_person_<person>_area`** — Person's current room (automatically picks the highest-priority active, non-charging tracker and waits briefly before switching rooms).

For each calibrated room:
- **`sensor.ble_area_zone_<room>`** — Number of tracked people currently in that room (automatically linked to the matching Home Assistant Area so it shows up in your Area dashboards).

---

## Recommended: Prevent Recorder Database Bloat

Enabling Bermuda's per-receiver `Distance to …` sensors lets BLE Area Learning read live distances, but Home Assistant's Recorder will otherwise save thousands of distance updates per hour to disk.

Add this to `/config/configuration.yaml` and restart Home Assistant:

```yaml
recorder:
  exclude:
    entity_globs:
      - sensor.*_distance_to_*
```

Live room detection continues working normally with zero `distance_to` history written to disk.

---

## Services (For Automations)

- `ble_area_learning.zone_calibration_start` — Start recording a walk (`zone`, `device` or `person`, `floor`, `append`).
- `ble_area_learning.zone_calibration_stop` — Stop recording and save samples (`device`, `person`, or `zone`).
- `ble_area_learning.zone_calibration_clear` — Delete learned samples for a room (`zone`).

---

## Development & Testing

```bash
pip install -r requirements_test.txt
python -m py_compile custom_components/ble_area_learning/*.py
pytest tests/ -q
node --check custom_components/ble_area_learning/frontend/ble-area-panel.js
```
