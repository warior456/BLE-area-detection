# BLE Area Detection

Room-level Bluetooth presence for Home Assistant — **no floor plan or Bermuda required**.

Instead of drawing rooms on a map or placing receivers on coordinates, you simply walk around each room for ~40–120 seconds with your phone or smartwatch. **BLE Area Detection** reads raw RSSI directly from Home Assistant's native Bluetooth stack (`habluetooth` — ESPHome proxies, Shelly gateways, and local adapters) in memory, learns the signal fingerprint of each room, and tells Home Assistant which room each device and person is in.

> **Tip:** If you don't have many Bluetooth proxies, set your BLE transmitter in the settings of your app to at least **medium** for good accuracy.

---

## Requirements

- Home Assistant **Bluetooth** integration enabled with one or more Bluetooth proxies/adapters (e.g. ESPHome Bluetooth proxies, Shelly, or local BlueZ).
- Optional (recommended for phones/watches with rotating MAC addresses): Home Assistant's **Private BLE Device** integration, or an iBeacon / static BLE MAC device.

---

## Installation

### Option 1: HACS (Recommended)
1. Open **HACS → Integrations → ⋮ → Custom repositories**.
2. Add `https://github.com/warior456/BLE-area-detection` with category **Integration**.
3. Search for **BLE Area Detection**, download it, and **restart Home Assistant**.

### Option 2: Manual
1. Copy `custom_components/ble_area_detection` into your Home Assistant `/config/custom_components/` folder.
2. **Restart Home Assistant**.

### Add the Integration
Go to **Settings → Devices & services → Add integration**, search for **BLE Area Detection**, and click **Submit** (you can click **Skip and finish** on the area-assignment popup since phones and watches move between rooms).

---

## Quick Start

1. Open **BLE Areas** in the Home Assistant sidebar.
2. **Track your devices** under **Tracked Devices & Scanners**:
   - **Private BLE Devices (IRK):** Click **Track** next to any device configured in Home Assistant's Private BLE Device integration (handles rotating MACs automatically).
   - **Nearby BLE / iBeacons:** Filter by **scanner** (e.g. a specific room's proxy), name/MAC/UUID, **iBeacons only**, or **Min RSSI**, then click **Track**—or expand **Add device manually** to enter an iBeacon UUID/Major/Minor or static MAC.
   - You can **Rename** any tracked device from **Tracked Devices** (or next to the walk device selector); names and entity IDs stay synchronized with Home Assistant.
3. **Walk-calibrate each room:**
   - Pick an existing Home Assistant **Area** (or choose **Custom name…**), select the **Floor**, and select your **Tracked Device**.
   - Click **Start Walk** and walk slowly around the edges and middle of the room for ~40–120 seconds.
   - Click **Stop & Save Walk**, verify the area/floor in the confirmation bar, and click **Confirm & Save** (or **Discard**).
   - Repeat for your other rooms. If a corner or doorway ever misbehaves later, select that room with **Append to existing samples** enabled and do a quick 10-second walk in that spot.
4. **Normalize additional devices (optional):**
   - Under **Spot Device Normalization**, place a calibrated reference device (e.g. your phone) and a second device (e.g. a smartwatch) in the exact same spot, click **Capture Spot**, then **Align Offset** so both share the same room fingerprints without re-walking every room.
5. **Link devices to people (optional):**
   - Under **Persons**, link your Home Assistant people to their phone/watch trackers in priority order (with optional charging sensors) and click **Save Persons**.

---

## Entities Created

For each tracked device (using its Home Assistant device name or your custom **Rename**):
- **`sensor.<device>_ble_area`** — Current calibrated room (or `unknown` when far from all calibrated rooms), with `confidence`, `min_dist`, and `floor` attributes.
- **`sensor.<device>_ble_nearest_area`** — Closest matching room.

For each configured person:
- **`sensor.ble_area_person_<person>_area`** — Person's current room (automatically picks the highest-priority active, non-charging tracker and waits briefly before switching rooms).

For each calibrated room:
- **`sensor.ble_area_zone_<room>`** — Number of tracked people currently in that room (automatically linked to the matching Home Assistant Area so it shows up in your Area dashboards).

---

## Polling, Signal Settings & Database Impact

All per-scanner RSSI buffering and fingerprint matching happens **in memory**—no intermediate per-scanner `distance_to` entities are created, so Home Assistant's Recorder database stays clean automatically.

Under **Polling & Signal Settings**, the defaults (`1.0 s` normal poll, `0.25 s` walk poll, `3.0 s` smoothing window, `Median` aggregation, `25 s` stale timeout, `2.2` unknown threshold) work well for most homes. Built-in tuning tips in the panel explain when to adjust them (for example, lowering the smoothing window for faster room switching or raising stale timeout for slow-advertising beacons).

---

## Services (For Automations)

- **`ble_area_detection.zone_calibration_start`** — Start recording BLE signal samples while walking around a room.
  - `zone` *(required)*: Area/room name to calibrate.
  - `device` *(optional)*: Canonical tracked device key (required unless `person` is provided).
  - `person` *(optional)*: Home Assistant `person.*` entity ID whose primary configured tracker is used.
  - `floor` *(optional)*: Floor name (defaults to `Default`).
  - `append` *(optional, default `true`)*: Append to existing room samples instead of replacing them.
- **`ble_area_detection.zone_calibration_stop`** — Stop recording and save the learned fingerprint for the room.
  - `device` *(optional)*: Tracked device key to stop.
  - `person` *(optional)*: Person entity ID whose primary tracker is recording.
  - `zone` *(optional)*: Stop all active walks for this zone.
- **`ble_area_detection.zone_calibration_clear`** — Delete all learned samples for a room.
  - `zone` *(required)*: Name of the room to clear.

---

## Removing the Integration

1. Go to **Settings → Devices & services → BLE Area Detection**.
2. Click the **⋮** menu on the integration entry and select **Delete**.
3. If installed via **HACS**, open **HACS → Integrations → BLE Area Detection → ⋮ → Remove** (or delete `/config/custom_components/ble_area_detection/` manually) and **restart Home Assistant**.

---

## Upgrading from v0.1.x (Bermuda)

Upgrading to `v0.2.x` switches the backend from Bermuda distance sensors to Home Assistant's native `habluetooth` RSSI engine. Your existing room names, floors, device aliases, and person links are preserved, and a Home Assistant repair/banner will prompt you to re-walk each room once using native RSSI.
