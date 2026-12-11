"""Native habluetooth in-memory multi-scanner RSSI ingestion engine."""
from __future__ import annotations

from collections import deque
import logging
import statistics
import time
from typing import Any

from .const import (
    DEFAULT_AGGREGATION_MODE,
    DEFAULT_RSSI_FILTER_DBM,
    DEFAULT_SMOOTHING_WINDOW_S,
    DEFAULT_STALE_TIMEOUT_S,
)
from .identity import (
    IdentityResolver,
    canonical_ibeacon_key,
    canonical_mac_key,
    is_rpa,
    normalize_mac,
    parse_ibeacon,
)

_LOGGER = logging.getLogger(__name__)

SCANNER_OFFLINE_MULTIPLIER = 2.0
NEARBY_TTL_S = 30.0
MAX_NEARBY_DEVICES = 150
SEEN_CACHE_PRUNE_INTERVAL_S = 30.0
MIN_SEEN_CACHE_TTL_S = 300.0
MAX_SEEN_CACHE_SIZE = 4096


def _weighted_median(
    samples: list[tuple[float, int | float]], now_mono: float, window_s: float
) -> float:
    """Compute time-decayed weighted median RSSI over timestamped (ts, rssi) samples."""
    half_life = max(0.25, window_s * 0.35)
    weighted = sorted(
        (float(rssi), 2.0 ** (-max(0.0, now_mono - ts) / half_life))
        for ts, rssi in samples
    )
    half_total = sum(w for _, w in weighted) * 0.5
    cum = 0.0
    for rssi, w in weighted:
        cum += w
        if cum >= half_total:
            return rssi
    return weighted[-1][0]


def _aggregate(
    samples: list[tuple[float, int | float]],
    mode: str,
    now_mono: float,
    window_s: float,
) -> float:
    if len(samples) == 1:
        return float(samples[0][1])
    if mode == "mean":
        return float(statistics.fmean(r for _, r in samples))
    if mode == "median":
        return float(statistics.median(r for _, r in samples))
    return _weighted_median(samples, now_mono, window_s)


def _is_remote_scanner(scanner: Any) -> bool:
    """Heuristically determine if a habluetooth scanner is a remote proxy vs local adapter."""
    cls_name = type(scanner).__name__
    if "Remote" in cls_name or "ESPHome" in cls_name or "Shelly" in cls_name:
        return True
    if hasattr(scanner, "discovered_device_timestamps"):
        return True
    mro_names = {c.__name__ for c in type(scanner).__mro__}
    if "BaseHaRemoteScanner" in mro_names:
        return True
    if cls_name == "HaScanner":
        return False
    # Fallback: if it exposes time_since_last_device_detection as a non-empty dict, treat as remote-capable
    tsld = getattr(scanner, "time_since_last_device_detection", None)
    return isinstance(tsld, dict) and len(tsld) > 0


class BleScannerEngine:
    """Polls habluetooth scanners in memory and maintains time-bounded RSSI buffers."""

    def __init__(self, hass: Any, resolver: IdentityResolver) -> None:
        self.hass = hass
        self.resolver = resolver
        # (scanner_source, norm_mac) -> (last_elapsed, last_poll_mono, last_rssi)
        self._seen_state: dict[tuple[str, str], tuple[float | None, float, int | None]] = {}
        # (scanner_source, norm_mac) -> last_monotonic_ts (when scanner exposes discovered_device_timestamps)
        self._seen_ts: dict[tuple[str, str], float] = {}
        # (device_key, scanner_source) -> deque[(mono_ts, rssi)]
        self._buffers: dict[tuple[str, str], deque[tuple[float, int]]] = {}
        # scanner_source -> metadata + health dict
        self.scanners: dict[str, dict[str, Any]] = {}
        # scanner_source -> last monotonic time any fresh packet was seen
        self._scanner_last_traffic: dict[str, float] = {}
        # nearby discovered untracked devices: discovery_key -> info dict
        self._nearby: dict[str, dict[str, Any]] = {}
        # cached device/area registry lookup by normalized source MAC
        self._scanner_reg_cache: dict[str, dict[str, Any]] = {}
        # ignored/disabled scanner sources
        self._ignored_scanners: set[str] = set()
        self._last_seen_prune_mono: float = 0.0

    def set_ignored_scanners(self, sources: list[str] | set[str] | tuple[str, ...]) -> None:
        self._ignored_scanners = {str(s) for s in (sources or []) if s}
        for pair in [k for k in self._buffers if k[1] in self._ignored_scanners]:
            del self._buffers[pair]
        for pair in [k for k in self._seen_state if k[0] in self._ignored_scanners]:
            del self._seen_state[pair]
        for pair in [k for k in self._seen_ts if k[0] in self._ignored_scanners]:
            del self._seen_ts[pair]
        for entry in self._nearby.values():
            scanners = entry.get("scanners") or {}
            for src in [s for s in scanners if s in self._ignored_scanners]:
                del scanners[src]
        for src, info in self.scanners.items():
            info["ignored"] = src in self._ignored_scanners

    def invalidate_registry_cache(self) -> None:
        self._scanner_reg_cache.clear()

    def _resolve_scanner_metadata(self, source: str, fallback_name: str | None) -> dict[str, Any]:
        if source in self._scanner_reg_cache:
            return self._scanner_reg_cache[source]

        norm_source = normalize_mac(source)
        name = fallback_name or source
        area_id: str | None = None
        area_name: str | None = None
        ha_device_id: str | None = None

        try:
            from homeassistant.helpers import area_registry as ar
            from homeassistant.helpers import device_registry as dr

            dev_reg = dr.async_get(self.hass)
            area_reg = ar.async_get(self.hass)
            matched_dev = None
            for dev in getattr(dev_reg, "devices", {}).values():
                for _conn_type, conn_val in getattr(dev, "connections", ()) or ():
                    if norm_source and normalize_mac(conn_val) == norm_source:
                        matched_dev = dev
                        break
                if matched_dev:
                    break
                for _id_domain, id_val in getattr(dev, "identifiers", ()) or ():
                    if id_val == source or (norm_source and normalize_mac(str(id_val)) == norm_source):
                        matched_dev = dev
                        break
                if matched_dev:
                    break

            if matched_dev is not None:
                ha_device_id = matched_dev.id
                name = matched_dev.name_by_user or matched_dev.name or name
                area_id = getattr(matched_dev, "area_id", None)
                if area_id is not None:
                    area = area_reg.async_get_area(area_id)
                    if area is not None:
                        area_name = area.name
        except Exception:
            pass

        meta = {
            "source": source,
            "name": str(name),
            "area_id": area_id,
            "area_name": area_name,
            "ha_device_id": ha_device_id,
        }
        self._scanner_reg_cache[source] = meta
        return meta

    def _is_fresh_packet(
        self,
        source: str,
        raw_addr: str,
        norm_mac: str,
        rssi: int,
        scanner: Any,
        tsld_map: dict[str, float] | None,
        is_remote: bool,
        now_mono: float,
        stale_timeout: float,
    ) -> bool:
        """Return True only if this observation represents a newly received advertisement."""
        pair = (source, norm_mac)

        # 1. Best signal: explicit per-device monotonic timestamp from habluetooth
        ts_map = getattr(scanner, "discovered_device_timestamps", None)
        if isinstance(ts_map, dict) and raw_addr in ts_map:
            pkt_ts = ts_map.get(raw_addr)
            if isinstance(pkt_ts, (int, float)):
                prev_ts = self._seen_ts.get(pair)
                if prev_ts is None:
                    if now_mono - pkt_ts > stale_timeout:
                        return False
                    self._seen_ts[pair] = float(pkt_ts)
                    return True
                if pkt_ts > prev_ts:
                    self._seen_ts[pair] = float(pkt_ts)
                    return True
                return False

        # 2. Remote scanner time_since_last_device_detection delta check
        elapsed = tsld_map.get(raw_addr) if isinstance(tsld_map, dict) else None
        if isinstance(elapsed, (int, float)):
            prev = self._seen_state.get(pair)
            if prev is None:
                if elapsed > stale_timeout:
                    return False
                self._seen_state[pair] = (float(elapsed), now_mono, rssi)
                return True
            prev_elapsed, prev_mono, _ = prev
            dt = max(0.0, now_mono - prev_mono)
            self._seen_state[pair] = (float(elapsed), now_mono, rssi)
            if prev_elapsed is None:
                return elapsed <= stale_timeout
            # Timer reset (elapsed dropped) or grew significantly less than wall-clock dt
            if elapsed < prev_elapsed or (dt > 0.15 and elapsed < prev_elapsed + dt - 0.15):
                return True
            return False

        # 3. Local USB/BlueZ adapter without reliable timestamps: never poison stale timers on identical cache
        if not is_remote:
            prev = self._seen_state.get(pair)
            self._seen_state[pair] = (None, now_mono, rssi)
            if prev is None:
                return False
            return prev[2] != rssi

        return False

    def poll(
        self,
        *,
        stale_timeout: float = DEFAULT_STALE_TIMEOUT_S,
        rssi_filter: int = DEFAULT_RSSI_FILTER_DBM,
        now_mono: float | None = None,
    ) -> dict[str, dict[str, int]]:
        """Poll all active habluetooth scanners once. Returns fresh {device_key: {source: rssi}}."""
        now_mono = time.monotonic() if now_mono is None else now_mono
        try:
            from homeassistant.components import bluetooth

            current = bluetooth.async_current_scanners(self.hass) or []
        except Exception as e:
            _LOGGER.debug("bluetooth.async_current_scanners failed: %s", e)
            current = []

        fresh_by_device: dict[str, dict[str, int]] = {}
        seen_sources: set[str] = set()
        offline_cutoff = max(stale_timeout * SCANNER_OFFLINE_MULTIPLIER, 30.0)

        for scanner in current:
            source = str(getattr(scanner, "source", "") or "")
            if not source:
                continue
            seen_sources.add(source)
            is_remote = _is_remote_scanner(scanner)
            is_ignored = source in self._ignored_scanners
            tsld_map = getattr(scanner, "time_since_last_device_detection", None)
            adv_map = getattr(scanner, "discovered_devices_and_advertisement_data", None) or {}
            reg_meta = self._resolve_scanner_metadata(source, getattr(scanner, "name", None))

            devices_heard = 0
            any_fresh = False

            if not is_ignored:
                for raw_addr, pair_val in adv_map.items():
                    if not isinstance(pair_val, (tuple, list)) or len(pair_val) != 2:
                        continue
                    ble_dev, adv_data = pair_val
                    rssi = getattr(adv_data, "rssi", None)
                    if rssi is None:
                        rssi = getattr(ble_dev, "rssi", None)
                    if not isinstance(rssi, (int, float)) or rssi >= 0 or rssi < -127:
                        continue
                    rssi_int = int(round(rssi))
                    norm_mac = normalize_mac(raw_addr)
                    if not norm_mac:
                        continue

                    if not self._is_fresh_packet(
                        source, raw_addr, norm_mac, rssi_int, scanner, tsld_map, is_remote, now_mono, stale_timeout
                    ):
                        continue

                    any_fresh = True
                    devices_heard += 1
                    mdata = getattr(adv_data, "manufacturer_data", None)
                    dev_key = self.resolver.resolve(norm_mac, mdata, now=now_mono)
                    if dev_key is not None:
                        buf = self._buffers.setdefault((dev_key, source), deque(maxlen=128))
                        buf.append((now_mono, rssi_int))
                        fresh_by_device.setdefault(dev_key, {})[source] = rssi_int
                    elif rssi_int >= rssi_filter:
                        self._record_nearby(norm_mac, ble_dev, adv_data, mdata, rssi_int, source, now_mono)

            if any_fresh or (isinstance(tsld_map, dict) and any(isinstance(v, (int, float)) and v < offline_cutoff for v in tsld_map.values())):
                self._scanner_last_traffic[source] = now_mono

            last_traffic = self._scanner_last_traffic.get(source)
            online = last_traffic is not None and (now_mono - last_traffic) <= offline_cutoff
            self.scanners[source] = {
                **reg_meta,
                "online": online,
                "ignored": is_ignored,
                "is_remote": is_remote,
                "reliable_timestamps": is_remote or (isinstance(tsld_map, dict) and len(tsld_map) > 0),
                "connectable": bool(getattr(scanner, "connectable", False)),
                "scanning_mode": str(getattr(scanner, "current_mode", None) or getattr(scanner, "scanning_mode", "") or ""),
                "devices_seen": len(adv_map),
                "last_seen_s": round(now_mono - last_traffic, 1) if last_traffic is not None else None,
            }

        # Mark previously seen scanners that disappeared from async_current_scanners as offline
        for src in list(self.scanners):
            if src not in seen_sources:
                last_traffic = self._scanner_last_traffic.get(src)
                self.scanners[src]["online"] = False
                self.scanners[src]["last_seen_s"] = (
                    round(now_mono - last_traffic, 1) if last_traffic is not None else None
                )

        self._prune_nearby(now_mono)
        self._prune_seen_caches(now_mono, stale_timeout)
        return fresh_by_device

    def _prune_seen_caches(self, now_mono: float, stale_timeout: float) -> None:
        """Bound _seen_state and _seen_ts so rotating BLE RPAs cannot leak memory."""
        over_cap = (
            len(self._seen_state) > MAX_SEEN_CACHE_SIZE
            or len(self._seen_ts) > MAX_SEEN_CACHE_SIZE
        )
        if not over_cap and (now_mono - self._last_seen_prune_mono) < SEEN_CACHE_PRUNE_INTERVAL_S:
            return
        self._last_seen_prune_mono = now_mono
        cutoff = now_mono - max(stale_timeout * 4.0, MIN_SEEN_CACHE_TTL_S)

        stale_state = [k for k, v in self._seen_state.items() if v[1] < cutoff]
        for k in stale_state:
            del self._seen_state[k]
        if len(self._seen_state) > MAX_SEEN_CACHE_SIZE:
            ordered = sorted(self._seen_state.items(), key=lambda kv: kv[1][1], reverse=True)
            self._seen_state = dict(ordered[:MAX_SEEN_CACHE_SIZE])

        stale_ts = [k for k, ts in self._seen_ts.items() if ts < cutoff]
        for k in stale_ts:
            del self._seen_ts[k]
        if len(self._seen_ts) > MAX_SEEN_CACHE_SIZE:
            ordered_ts = sorted(self._seen_ts.items(), key=lambda kv: kv[1], reverse=True)
            self._seen_ts = dict(ordered_ts[:MAX_SEEN_CACHE_SIZE])

    def _record_nearby(
        self,
        norm_mac: str,
        ble_dev: Any,
        adv_data: Any,
        mdata: dict[int, bytes] | None,
        rssi: int,
        source: str,
        now_mono: float,
    ) -> None:
        ibeacon = parse_ibeacon(mdata)
        if ibeacon is not None:
            u, maj, min_, txp = ibeacon
            dkey = canonical_ibeacon_key(u, maj, min_)
            if dkey in self.resolver.tracked_devices:
                return
            default_name = f"iBeacon {maj}:{min_}"
            adv_name = getattr(adv_data, "local_name", None) or getattr(ble_dev, "name", None)
            entry = self._nearby.get(dkey)
            if entry is None:
                entry = {
                    "key": dkey,
                    "type": "ibeacon",
                    "uuid": u,
                    "major": maj,
                    "minor": min_,
                    "tx_power": txp,
                    "mac": norm_mac,
                    "name": adv_name or default_name,
                    "rssi": rssi,
                    "scanner": source,
                    "scanners": {},
                    "last_seen_mono": now_mono,
                }
                self._nearby[dkey] = entry
            else:
                entry["mac"] = norm_mac
                entry["tx_power"] = txp
                if adv_name and entry["name"] == default_name:
                    entry["name"] = adv_name
        elif not is_rpa(norm_mac):
            dkey = canonical_mac_key(norm_mac)
            if dkey in self.resolver.tracked_devices:
                return
            adv_name = getattr(adv_data, "local_name", None) or getattr(ble_dev, "name", None)
            entry = self._nearby.get(dkey)
            if entry is None:
                entry = {
                    "key": dkey,
                    "type": "mac",
                    "mac": norm_mac,
                    "name": adv_name or norm_mac,
                    "rssi": rssi,
                    "scanner": source,
                    "scanners": {},
                    "last_seen_mono": now_mono,
                }
                self._nearby[dkey] = entry
            elif adv_name and entry["name"] == norm_mac:
                entry["name"] = adv_name
        else:
            return

        entry["scanners"][source] = {"rssi": rssi, "last_seen_mono": now_mono}
        entry["last_seen_mono"] = now_mono
        best_src, best_info = max(entry["scanners"].items(), key=lambda kv: kv[1]["rssi"])
        entry["rssi"] = best_info["rssi"]
        entry["scanner"] = best_src

    def _prune_nearby(self, now_mono: float) -> None:
        stale: list[str] = []
        for k, v in self._nearby.items():
            scanners = v.get("scanners") or {}
            for src in [s for s, sinfo in scanners.items() if now_mono - sinfo["last_seen_mono"] > NEARBY_TTL_S]:
                del scanners[src]
            if not scanners or now_mono - v["last_seen_mono"] > NEARBY_TTL_S:
                stale.append(k)
            else:
                best_src, best_info = max(scanners.items(), key=lambda kv: kv[1]["rssi"])
                v["rssi"] = best_info["rssi"]
                v["scanner"] = best_src
        for k in stale:
            del self._nearby[k]
        if len(self._nearby) > MAX_NEARBY_DEVICES:
            ordered = sorted(self._nearby.items(), key=lambda kv: kv[1]["rssi"], reverse=True)
            self._nearby = dict(ordered[:MAX_NEARBY_DEVICES])

    def _scanner_label(self, source: str) -> str:
        info = self.scanners.get(source)
        if not info:
            return source
        name = info.get("name") or source
        area = info.get("area_name")
        return f"{name} ({area})" if area and area.lower() not in name.lower() else name

    def get_nearby_devices(self, *, rssi_filter: int = DEFAULT_RSSI_FILTER_DBM, now_mono: float | None = None) -> list[dict[str, Any]]:
        now_mono = time.monotonic() if now_mono is None else now_mono
        self._prune_nearby(now_mono)
        out: list[dict[str, Any]] = []
        for item in self._nearby.values():
            if item["rssi"] < rssi_filter:
                continue
            row = {k: v for k, v in item.items() if k not in ("last_seen_mono", "scanners")}
            row["scanner_rssi"] = {src: sinfo["rssi"] for src, sinfo in item["scanners"].items()}
            row["scanner_name"] = self._scanner_label(item["scanner"])
            out.append(row)
        return sorted(out, key=lambda x: x["rssi"], reverse=True)

    def get_device_rssi(
        self,
        device_key: str,
        *,
        window_s: float = DEFAULT_SMOOTHING_WINDOW_S,
        stale_timeout: float = DEFAULT_STALE_TIMEOUT_S,
        aggregation_mode: str = DEFAULT_AGGREGATION_MODE,
        now_mono: float | None = None,
    ) -> dict[str, float]:
        """Return aggregated RSSI per scanner for ``device_key`` within ``stale_timeout``."""
        now_mono = time.monotonic() if now_mono is None else now_mono
        keep_after = now_mono - max(window_s, stale_timeout)
        win_after = now_mono - max(0.2, window_s)
        stale_after = now_mono - stale_timeout

        result: dict[str, float] = {}
        for (dk, src), buf in list(self._buffers.items()):
            if dk != device_key:
                continue
            while buf and buf[0][0] < keep_after:
                buf.popleft()
            if not buf:
                del self._buffers[(dk, src)]
                continue
            if buf[-1][0] < stale_after:
                continue
            recent = [(ts, r) for ts, r in buf if ts >= win_after]
            if not recent:
                recent = [buf[-1]]
            result[src] = round(_aggregate(recent, aggregation_mode, now_mono, window_s), 2)
        return result

    def online_scanners(self) -> set[str]:
        return {
            src
            for src, info in self.scanners.items()
            if info.get("online") and not info.get("ignored") and src not in self._ignored_scanners
        }

    def scanner_health_list(self) -> list[dict[str, Any]]:
        return sorted(
            self.scanners.values(),
            key=lambda s: (str(s.get("area_name") or "").lower(), str(s.get("name") or s["source"]).lower()),
        )
