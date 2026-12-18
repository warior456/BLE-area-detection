# BLE Area Detection

[![hacs_badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://github.com/hacs/integration)

Room-level Bluetooth presence for Home Assistant — **no floor plan or Bermuda required**.

Instead of drawing rooms on a map or placing receivers on coordinates, you walk around each room for ~40–120 seconds with your phone or smartwatch. **BLE Area Detection** reads raw RSSI directly from Home Assistant's native Bluetooth stack (`habluetooth` — ESPHome proxies, Shelly gateways, and local adapters) in memory, learns the signal fingerprint of each room, and reports which room each device and person is in.

> **Tip:** If you only have a few Bluetooth proxies, set your phone's BLE transmitter power (in the Home Assistant Companion App) to at least **medium** for better room separation.

---

## Requirements

- Home Assistant **Bluetooth** integration enabled with one or more Bluetooth proxies or adapters (e.g., ESPHome Bluetooth proxies, Shelly, or a local BlueZ adapter).
- At least one trackable BLE device per person:
  - **iBeacon** *(easiest on Android)* — e.g. the Home Assistant Companion App's built-in **BLE Transmitter**, or a dedicated iBeacon tag.
  - **Private BLE (IRK)** *(best for iPhone / Apple Watch / Android without an iBeacon app)* — uses your device's 16-byte Identity Resolving Key to follow rotating MAC addresses. See [Getting a Device's IRK](#getting-a-devices-irk).
  - **Static BLE MAC** — tags, sensors, or trackers that advertise a fixed MAC address.

---

## Installation

### Option 1: HACS (Recommended)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=warior456&repository=BLE-area-detection&category=integration)

1. Open **HACS** in Home Assistant (or click the button above).
2. Search for **BLE Area Detection**.
3. Click **Download**, then **restart Home Assistant**.

### Option 2: Manual
1. Copy `custom_components/ble_area_detection` into your Home Assistant `/config/custom_components/` folder.
2. **Restart Home Assistant**.

### Add the Integration

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=ble_area_detection)

Go to **Settings → Devices & services → Add integration** (or click the button above), search for **BLE Area Detection**, and click **Submit**.

---

## Getting Started

### Step 1: Choose how to track your phone or watch
Pick whichever method fits your device:
- **Android / iBeacon:** Enable the **BLE Transmitter** sensor in the Home Assistant Companion App (Settings → Companion App → Manage Sensors → BLE Transmitter). Open **BLE Areas** in the HA sidebar, check **iBeacons only** under **Nearby BLE / iBeacons**, find your device, and click **Track**.
- **iPhone / Apple Watch / rotating-MAC devices (IRK):** Go to **Settings → Devices & services → BLE Area Detection → Configure → Add Private BLE device (IRK)**, enter a friendly name and your 16-byte IRK, and submit. The device is tracked automatically. See [Getting a Device's IRK](#getting-a-devices-irk) below.
- **Static BLE MAC / manual iBeacon:** Under **Tracked Devices & Scanners** in the sidebar, filter **Nearby BLE / iBeacons** by scanner, name/MAC/UUID, or **Min RSSI** and click **Track** — or expand **Add device manually** to enter an iBeacon UUID/Major/Minor or static MAC directly.

You can **Rename** any tracked device in the **Tracked Devices** list (or next to the walk device selector); names and entity IDs stay synchronized with Home Assistant.

### Step 2: Walk-calibrate each room
1. Open **BLE Areas** in the Home Assistant sidebar.
2. Under **Walk-Based Area Calibration**, pick an existing Home Assistant **Area** (or choose **Custom name…**), select the **Floor**, and choose your **Tracked Device**.
3. Click **Start Walk** and walk slowly around the edges, corners, and center of the room for **~40–120 seconds** (holding the device normally).
4. Click **Stop & Save Walk**, confirm the Area/Floor in the confirmation bar, and click **Confirm & Save** (or **Discard**).
5. Repeat for every room you want to detect. Once 2+ rooms have samples, the room classifier trains automatically in the background.
   - If a corner or doorway ever misclassifies later, select that room with **Append to existing samples** checked and do a quick 10–15 second walk in that spot.

### Step 3: Normalize additional devices *(optional)*
Different devices transmit at different BLE power levels. To reuse your room calibrations on a second device (e.g., a smartwatch or partner's phone) without re-walking every room:
1. Under **Spot Device Normalization**, place your calibrated reference device and the second device in the exact same spot.
2. Click **Capture Spot** for the reference device, then **Align Offset** for the second device to automatically compute and save its RSSI offset.

### Step 4: Link devices to people *(optional)*
Under **Persons**, assign each Home Assistant `person.*` to one or more tracked devices in priority order (e.g., watch first, phone second), optionally attach charging sensors (so a phone left on a charger is skipped in favor of a watch), and click **Save Persons**.

---

## Getting a Device's IRK

Modern phones and smartwatches randomize their BLE MAC address every ~15 minutes for privacy. Entering the device's **16-byte Identity Resolving Key (IRK)** lets BLE Area Detection recognize your device across MAC rotations without needing an iBeacon app.

### How to find your IRK
Home Assistant maintains an up-to-date guide covering iOS, macOS, Apple Watch, Android, and ESPresense enrollment:
- **[Home Assistant: Finding your IRK](https://www.home-assistant.io/integrations/private_ble_device/#finding-your-irk)**

In short:
- **iPhone / Apple Watch (with a Mac):** Open **Keychain Access** on a Mac signed into the same iCloud account, search for `Bluetooth` / your device's Bluetooth pairing key, and copy the **Remote IRK** (32 hex characters or Base64).
- **Android / iOS (without a Mac):** Use the [ESPresense BLE enrollment](https://espresense.com/beacons/apple) tool or an ESPHome/nRF Connect pairing helper to extract the 16-byte IRK.
- **Already using HA's Private BLE Device integration?** Home Assistant integrations are not allowed to read another integration's stored secrets, so paste the same 16-byte IRK once into BLE Area Detection.

### Where to enter the IRK
1. Go to **Settings → Devices & services → BLE Area Detection → Configure**.
2. Choose **Add Private BLE device (IRK)**.
3. Enter a friendly **Device name** and your **IRK** (accepted formats: 32 hexadecimal characters, with or without colons/spaces/hyphens, or a 16-byte Base64 string).
4. Click **Submit**. Your device is stored in BLE Area Detection's own config entry and tracked immediately.

*(To delete a stored IRK later, open **Configure → Remove Private BLE device (IRK)**.)*

> **Note (upgrading from before v0.2.8):** Base64 IRK byte order was fixed in v0.2.8 to match Home Assistant's Private BLE Device format. Existing keys aren't migrated automatically—if you previously entered an IRK in Base64, remove it and enter it again.

---

## Entities Created

For each tracked device (using its Home Assistant device name or your custom **Rename**):
- **`sensor.<device>_ble_area`** — Current calibrated room (or `unknown` when far from all calibrated rooms), with `confidence`, `min_dist`, and `floor` attributes.
- **`sensor.<device>_ble_nearest_area`** — Closest matching room.

For each configured person:
- **`sensor.ble_area_person_<person>_area`** — Person's current room (picks the highest-priority active, non-charging tracker with dwell hysteresis before switching rooms).

For each calibrated room:
- **`sensor.ble_area_zone_<room>`** — Number of tracked people currently in that room (automatically linked to the matching Home Assistant Area on creation).

---

## Settings & Database Impact

All per-scanner RSSI buffering and fingerprint matching happens **in memory** — no intermediate per-scanner `distance_to` entities are created, so Home Assistant's Recorder database stays clean automatically.

### Signal & Panel Settings *(Home Assistant Options)*
Configured under **Settings → Devices & services → BLE Area Detection → Configure → Signal & panel settings**:
- **Show sidebar panel** *(default `true`)* — Toggle the **BLE Areas** sidebar panel.
- **Device stale timeout** *(default `25 s`)* — How long a scanner reading stays valid without new packets.
- **RSSI smoothing window** *(default `3.0 s`)* — Rolling window used to smooth live RSSI readings.
- **Packet aggregation mode** *(default `weighted_median`)* — Choose `weighted_median` (fast movement with spike immunity), `median`, or `mean` (for slow-advertising beacons).
- **Nearby discovery RSSI filter** *(default `-90 dBm`)* — Minimum signal strength for untracked devices in Nearby discovery.
- **Unknown-area distance threshold** *(default `2.2`)* — Maximum standardized distance to calibrated rooms before reporting `unknown`.

### Advanced Polling & Per-Device Settings *(BLE Areas Sidebar)*
- **Show advanced polling settings** (bottom of the sidebar panel):
  - **Normal Poll** *(default `1.0 s`)* — Lower (`0.5 s`) for faster transitions; raise (`2–3 s`) to reduce CPU usage.
  - **Walk Learning Poll** *(default `0.25 s`)* — Fast sampling rate used only during active walk calibrations and spot captures.
- **Per-device timeouts** (under **Tracked Devices**): Optionally override `stale_timeout` or set an `away_timeout` per device (by default, if a device stops transmitting — e.g., a phone sleeping overnight — its last known room is preserved unless an explicit `away_timeout` is set).
- **Bluetooth Scanners & Proxies**: Toggle individual scanners on/off (ignored scanners are excluded from matching and discovery).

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
