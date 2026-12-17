"""Walk-based BLE zone fingerprinting (raw dBm MLP classifier + spot normalization)."""
from __future__ import annotations

import asyncio
import copy
import logging
import math
import statistics
import time
import uuid
from typing import Any, Callable

import numpy as np
from scipy.optimize import minimize

from .const import DEFAULT_RSSI_FLOOR_DBM, DEFAULT_UNKNOWN_THRESHOLD

_LOGGER = logging.getLogger(__name__)

MIN_RSSI_DBM = DEFAULT_RSSI_FLOOR_DBM
MAX_RSSI_DBM = -25.0
MAX_SAMPLES_PER_ZONE = 600
MIN_SAMPLE_INTERVAL_S = 0.4

PROB_SMOOTHING = 0.45
SWITCH_MARGIN = 0.12
SWITCH_CYCLES = 2
UNKNOWN_GRACE_CYCLES = 2

DEFAULT_FLOOR_NAME = "Default"
MLP_HIDDEN_UNITS = 16
MLP_L2_REG = 0.08


def _clamp_rssi(val: float) -> float:
    return min(max(float(val), MIN_RSSI_DBM), MAX_RSSI_DBM)


def _featurize(
    rssi_map: dict[str, float],
    receivers: list[str],
    *,
    device_offset: float = 0.0,
) -> np.ndarray:
    """Build [rssi, centered_rssi, visibility_mask] feature vector."""
    n = len(receivers)
    rssi_vals = np.empty(n, dtype=float)
    mask = np.zeros(n, dtype=float)
    observed: list[float] = []
    for i, r in enumerate(receivers):
        if r in rssi_map:
            v = _clamp_rssi(float(rssi_map[r]) - device_offset)
            rssi_vals[i] = v
            mask[i] = 1.0
            observed.append(v)
        else:
            rssi_vals[i] = MIN_RSSI_DBM
    mean_obs = float(np.mean(observed)) if observed else MIN_RSSI_DBM
    centered = np.where(mask > 0, rssi_vals - mean_obs, 0.0)
    return np.concatenate([rssi_vals, centered, mask])


def compute_spot_offset(ref_rssi: dict[str, float], target_rssi: dict[str, float]) -> float | None:
    """Compute median RSSI offset (target - ref) across shared scanners at a single spot."""
    common = sorted(set(ref_rssi) & set(target_rssi))
    if not common:
        return None
    diffs = [float(target_rssi[s]) - float(ref_rssi[s]) for s in common]
    return round(float(statistics.median(diffs)), 2)


def aggregate_spot_samples(samples: list[dict[str, float]]) -> dict[str, float]:
    """Aggregate multiple spot RSSI snapshots using per-scanner median."""
    by_scanner: dict[str, list[float]] = {}
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        for scanner, val in sample.items():
            if isinstance(val, (int, float)):
                by_scanner.setdefault(str(scanner), []).append(float(val))
    return {
        scanner: round(float(statistics.median(vals)), 2)
        for scanner, vals in by_scanner.items()
        if vals
    }


class ZoneNeuralModel:
    """Regularized 2-layer MLP classifier + masked per-zone OOD distance guard."""

    def __init__(
        self,
        zones: dict[str, dict[str, Any]],
        *,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> None:
        self.receivers: list[str] = []
        self.zone_names: list[str] = []
        self.single_zone: str | None = None
        self.mean: np.ndarray | None = None
        self.std: np.ndarray | None = None
        self.zone_centroids: dict[str, np.ndarray] = {}
        self.w1: np.ndarray | None = None
        self.b1: np.ndarray | None = None
        self.w2: np.ndarray | None = None
        self.b2: np.ndarray | None = None
        self._fit(zones, progress_cb=progress_cb)

    @staticmethod
    def _sample_rssi(sample: Any) -> dict[str, float] | None:
        if not isinstance(sample, dict):
            return None
        r = sample.get("rssi")
        return r if isinstance(r, dict) and r else None

    def _fit(
        self,
        zones: dict[str, dict[str, Any]],
        *,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> None:
        non_empty = {
            z: zd
            for z, zd in zones.items()
            if any(self._sample_rssi(s) for s in (zd.get("samples") or []))
        }
        if not non_empty:
            return

        rec_set: set[str] = set()
        for zd in non_empty.values():
            for s in zd.get("samples") or []:
                rmap = self._sample_rssi(s)
                if rmap:
                    rec_set.update(rmap.keys())
        self.receivers = sorted(rec_set)
        if not self.receivers:
            return

        self.zone_names = sorted(non_empty.keys())
        rows: list[np.ndarray] = []
        labels: list[int] = []
        for zi, zname in enumerate(self.zone_names):
            for s in non_empty[zname].get("samples") or []:
                rmap = self._sample_rssi(s)
                if rmap:
                    rows.append(_featurize(rmap, self.receivers))
                    labels.append(zi)

        X_raw = np.vstack(rows)
        y = np.array(labels, dtype=int)
        self.mean = np.mean(X_raw, axis=0)
        # Floor std for dBm features (~3.0 dB) and mask features (0.15)
        n_rec = len(self.receivers)
        min_std = np.concatenate([np.full(2 * n_rec, 3.0), np.full(n_rec, 0.15)])
        self.std = np.maximum(np.std(X_raw, axis=0), min_std)
        X = (X_raw - self.mean) / self.std

        for zi, zname in enumerate(self.zone_names):
            self.zone_centroids[zname] = np.mean(X[y == zi], axis=0)

        if len(self.zone_names) == 1:
            self.single_zone = self.zone_names[0]
            return

        n_samples, d_in = X.shape
        n_classes = len(self.zone_names)
        h = min(MLP_HIDDEN_UNITS, max(6, n_classes * 4))

        rng = np.random.default_rng(42)
        w1_0 = rng.normal(0.0, 0.15 / math.sqrt(d_in), size=(d_in, h))
        b1_0 = np.zeros(h)
        w2_0 = rng.normal(0.0, 0.15 / math.sqrt(h), size=(h, n_classes))
        b2_0 = np.zeros(n_classes)
        theta0 = np.concatenate([w1_0.ravel(), b1_0, w2_0.ravel(), b2_0])

        s1 = d_in * h
        s2 = s1 + h
        s3 = s2 + h * n_classes

        counts = np.bincount(y, minlength=n_classes).astype(float)
        sample_w = 1.0 / np.maximum(counts[y], 1.0)
        sample_w /= np.sum(sample_w)

        def _loss_and_grad(theta: np.ndarray):
            w1 = theta[:s1].reshape(d_in, h)
            b1 = theta[s1:s2]
            w2 = theta[s2:s3].reshape(h, n_classes)
            b2 = theta[s3:]

            z1 = X @ w1 + b1
            a1 = np.tanh(z1)
            logits = a1 @ w2 + b2
            logits -= np.max(logits, axis=1, keepdims=True)
            exp_l = np.exp(logits)
            probs = exp_l / np.sum(exp_l, axis=1, keepdims=True)

            ce = -np.sum(sample_w * np.log(np.maximum(probs[np.arange(n_samples), y], 1e-12)))
            reg = 0.5 * MLP_L2_REG * (np.sum(w1 * w1) + np.sum(w2 * w2)) / n_samples
            loss = ce + reg

            dlogits = probs
            dlogits[np.arange(n_samples), y] -= 1.0
            dlogits *= sample_w[:, None]

            dw2 = a1.T @ dlogits + (MLP_L2_REG / n_samples) * w2
            db2 = np.sum(dlogits, axis=0)
            da1 = dlogits @ w2.T
            dz1 = da1 * (1.0 - a1 * a1)
            dw1 = X.T @ dz1 + (MLP_L2_REG / n_samples) * w1
            db1 = np.sum(dz1, axis=0)

            return float(loss), np.concatenate([dw1.ravel(), db1, dw2.ravel(), db2])

        maxiter = 80
        if progress_cb is not None:
            progress_cb(0, maxiter)
        step = [0]

        def _on_iter(_xk: np.ndarray) -> None:
            step[0] = min(maxiter, step[0] + 1)
            if progress_cb is not None:
                progress_cb(step[0], maxiter)

        res = minimize(
            _loss_and_grad,
            theta0,
            jac=True,
            method="L-BFGS-B",
            options={"maxiter": maxiter},
            callback=_on_iter if progress_cb is not None else None,
        )
        if progress_cb is not None:
            progress_cb(maxiter, maxiter)
        th = res.x
        self.w1 = th[:s1].reshape(d_in, h)
        self.b1 = th[s1:s2]
        self.w2 = th[s2:s3].reshape(h, n_classes)
        self.b2 = th[s3:]

    def predict(
        self,
        live_rssi: dict[str, float],
        *,
        online_scanners: set[str] | None = None,
        unknown_threshold: float = DEFAULT_UNKNOWN_THRESHOLD,
        device_offset: float = 0.0,
    ) -> dict[str, Any]:
        if not self.receivers or not self.zone_names or not live_rssi:
            return {"zone": "unknown", "confidence": 0.0, "min_dist": float("inf"), "scores": {}}

        if not (live_rssi.keys() & set(self.receivers)):
            return {"zone": "unknown", "confidence": 0.0, "min_dist": float("inf"), "scores": {}}

        n_rec = len(self.receivers)
        if online_scanners is None:
            active = np.ones(n_rec, dtype=bool)
        else:
            active = np.array([(r in online_scanners or r in live_rssi) for r in self.receivers], dtype=bool)
            if not np.any(active):
                return {"zone": "unknown", "confidence": 0.0, "min_dist": float("inf"), "scores": {}}

        # Center only over active scanners, and zero-out offline scanner dimensions after standardization
        active_live = {r: live_rssi[r] for i, r in enumerate(self.receivers) if active[i] and r in live_rssi}
        x_raw = _featurize(active_live, self.receivers, device_offset=device_offset)
        x = (x_raw - self.mean) / self.std

        if not np.all(active):
            full_mask = np.concatenate([active, active, active])
            x = np.where(full_mask, x, 0.0)

        active_count = int(np.sum(active))
        inv_sqrt_n = 1.0 / math.sqrt(max(1, active_count))
        dists = {
            z: float(np.linalg.norm((x[:n_rec] - c[:n_rec])[active]) * inv_sqrt_n)
            for z, c in self.zone_centroids.items()
        }
        min_dist = min(dists.values())

        if self.single_zone is not None:
            if min_dist > unknown_threshold:
                return {"zone": "unknown", "confidence": 0.0, "min_dist": round(min_dist, 4), "scores": {self.single_zone: 0.0}}
            conf = round(max(0.0, min(1.0, 1.0 - (min_dist / unknown_threshold) ** 2)), 3)
            return {"zone": self.single_zone, "confidence": conf, "min_dist": round(min_dist, 4), "scores": {self.single_zone: conf}}

        a1 = np.tanh(x @ self.w1 + self.b1)
        logits = a1 @ self.w2 + self.b2
        logits -= np.max(logits)
        exp_l = np.exp(logits)
        probs_arr = exp_l / np.sum(exp_l)
        scores = {z: float(probs_arr[i]) for i, z in enumerate(self.zone_names)}
        best_zone = max(scores, key=scores.get)
        best_prob = scores[best_zone]

        if min_dist > unknown_threshold:
            return {
                "zone": "unknown",
                "confidence": 0.0,
                "min_dist": round(min_dist, 4),
                "scores": {z: round(p, 3) for z, p in scores.items()},
            }

        return {
            "zone": best_zone,
            "confidence": round(best_prob, 3),
            "min_dist": round(min_dist, 4),
            "scores": {z: round(p, 3) for z, p in scores.items()},
        }


def classify_sample(
    zones: dict[str, dict[str, Any]],
    live_rssi: dict[str, float],
    *,
    online_scanners: set[str] | None = None,
    unknown_threshold: float = DEFAULT_UNKNOWN_THRESHOLD,
    device_offset: float = 0.0,
) -> dict[str, Any]:
    return ZoneNeuralModel(zones).predict(
        live_rssi,
        online_scanners=online_scanners,
        unknown_threshold=unknown_threshold,
        device_offset=device_offset,
    )


class FingerprintTracker:
    """Cached neural model + per-entity temporal smoothing and hysteresis."""

    def __init__(self) -> None:
        self._probs: dict[str, dict[str, float]] = {}
        self._incumbent: dict[str, str] = {}
        self._challenge: dict[str, tuple[str, int]] = {}
        self._unknown_streak: dict[str, int] = {}
        self._model: ZoneNeuralModel | None = None
        self._model_sig: tuple | None = None
        self._failed_sig: tuple | None = None
        self._training_task: asyncio.Task | None = None
        self._training_sig: tuple | None = None
        self._training_progress: dict[str, Any] | None = None

    def clear_entity(self, entity: str) -> None:
        self._probs.pop(entity, None)
        self._incumbent.pop(entity, None)
        self._challenge.pop(entity, None)
        self._unknown_streak.pop(entity, None)

    @staticmethod
    def zones_signature(zones: dict[str, dict[str, Any]]) -> tuple:
        return tuple(
            sorted((z, len(zd.get("samples") or []), zd.get("updated_at", 0)) for z, zd in zones.items())
        )

    def get_cached_model(self) -> ZoneNeuralModel | None:
        return self._model

    def stop_background_training(self) -> None:
        task = self._training_task
        if task is not None and not task.done():
            task.cancel()
        self._training_task = None
        self._training_sig = None
        self._training_progress = None

    def clear_model(self) -> None:
        self.stop_background_training()
        self._model = None
        self._model_sig = None
        self._failed_sig = None

    def needs_training(self, zones: dict[str, dict[str, Any]]) -> bool:
        if not any(isinstance(zd, dict) and zd.get("samples") for zd in zones.values()):
            return False
        sig = self.zones_signature(zones)
        if sig == self._failed_sig:
            return False
        return self._model is None or sig != self._model_sig

    def training_status(self) -> dict[str, Any] | None:
        if self._training_task is None or self._training_task.done():
            return None
        return dict(self._training_progress) if self._training_progress else None

    def get_model(self, zones: dict[str, dict[str, Any]]) -> ZoneNeuralModel:
        sig = self.zones_signature(zones)
        if self._model is None or sig != self._model_sig:
            self._model = ZoneNeuralModel(zones)
            self._model_sig = sig
        return self._model

    def start_background_training(self, hass: Any, zones: dict[str, dict[str, Any]]) -> asyncio.Task | None:
        if not self.needs_training(zones):
            return None
        sig = self.zones_signature(zones)
        if self._training_task is not None and not self._training_task.done():
            if self._training_sig == sig:
                return self._training_task
            self._training_task.cancel()

        zones_copy = copy.deepcopy(zones)
        zone_count = sum(1 for zd in zones_copy.values() if isinstance(zd, dict) and zd.get("samples"))
        self._training_sig = sig
        self._training_progress = {
            "active": True,
            "step": 0,
            "total": 80,
            "pct": 0,
            "zones": zone_count,
        }

        def _on_progress(step: int, total: int) -> None:
            if self._training_sig == sig:
                self._training_progress = {
                    "active": True,
                    "step": step,
                    "total": total,
                    "pct": min(100, int(round(100 * step / max(1, total)))),
                    "zones": zone_count,
                }

        def _fit_sync() -> ZoneNeuralModel:
            return ZoneNeuralModel(zones_copy, progress_cb=_on_progress)

        async def _runner() -> ZoneNeuralModel | None:
            try:
                if hasattr(hass, "async_add_executor_job"):
                    model = await hass.async_add_executor_job(_fit_sync)
                else:
                    model = await asyncio.to_thread(_fit_sync)
                if self._training_sig == sig:
                    self._model = model
                    self._model_sig = sig
                    self._failed_sig = None
                return model
            except asyncio.CancelledError:
                raise
            except Exception as err:
                if self._training_sig == sig:
                    self._failed_sig = sig
                _LOGGER.warning("BLE Area model training failed: %s", err)
                return None
            finally:
                if self._training_sig == sig:
                    self._training_progress = None
                    self._training_task = None

        if hasattr(hass, "async_create_background_task"):
            task = hass.async_create_background_task(_runner(), name="ble_area_detection_train")
        elif hasattr(hass, "async_create_task"):
            task = hass.async_create_task(_runner())
        else:
            task = asyncio.create_task(_runner())
        self._training_task = task
        return task

    async def async_ensure_model(self, hass: Any, zones: dict[str, dict[str, Any]]) -> ZoneNeuralModel | None:
        sig = self.zones_signature(zones)
        if self._model is not None and sig == self._model_sig:
            return self._model
        if sig == self._failed_sig:
            return self._model
        task = self.start_background_training(hass, zones)
        if task is not None:
            await asyncio.wait({task})
            if not task.cancelled():
                exc = task.exception()
                if exc is not None:
                    if self._training_sig == sig or self._training_sig is None:
                        self._failed_sig = sig
                    _LOGGER.warning("BLE Area model training failed: %s", exc)
        return self._model

    def update(
        self,
        entity: str,
        zones: dict[str, dict[str, Any]],
        live_rssi: dict[str, float],
        *,
        online_scanners: set[str] | None = None,
        unknown_threshold: float = DEFAULT_UNKNOWN_THRESHOLD,
        device_offset: float = 0.0,
        allow_sync_train: bool = True,
    ) -> dict[str, Any]:
        model = self.get_model(zones) if allow_sync_train else self._model
        if model is None:
            return {"zone": "unknown", "confidence": 0.0, "min_dist": float("inf"), "scores": {}}
        raw = model.predict(
            live_rssi,
            online_scanners=online_scanners,
            unknown_threshold=unknown_threshold,
            device_offset=device_offset,
        )
        valid_zones = set(zones.keys())

        incumbent = self._incumbent.get(entity)
        if incumbent is not None and incumbent not in valid_zones:
            incumbent = None
            self._incumbent.pop(entity, None)
            self._challenge.pop(entity, None)

        if raw["zone"] == "unknown":
            streak = self._unknown_streak.get(entity, 0) + 1
            self._unknown_streak[entity] = streak
            if incumbent is None or streak >= UNKNOWN_GRACE_CYCLES:
                self._incumbent[entity] = "unknown"
                self._challenge.pop(entity, None)
                return {**raw, "zone": "unknown"}
            return {
                **raw,
                "zone": incumbent,
                "confidence": round(self._probs.get(entity, {}).get(incumbent, 0.0), 3),
            }

        self._unknown_streak.pop(entity, None)
        probs = self._probs.setdefault(entity, {})
        for z in list(probs):
            if z not in valid_zones:
                del probs[z]

        scores = raw["scores"]
        for z in set(probs) | set(scores):
            probs[z] = PROB_SMOOTHING * probs.get(z, 0.0) + (1.0 - PROB_SMOOTHING) * scores.get(z, 0.0)
        for z in [k for k, v in probs.items() if v < 0.01]:
            del probs[z]
        norm = sum(probs.values())
        if norm > 0:
            for z in probs:
                probs[z] /= norm

        best = max(probs, key=probs.get) if probs else raw["zone"]
        if incumbent is None or incumbent == "unknown" or incumbent not in probs:
            self._incumbent[entity] = best
            self._challenge.pop(entity, None)
            elected = best
        elif best == incumbent or probs[best] - probs[incumbent] < SWITCH_MARGIN:
            self._challenge.pop(entity, None)
            elected = incumbent
        else:
            prev_cand, cnt = self._challenge.get(entity, (None, 0))
            cnt = cnt + 1 if prev_cand == best else 1
            if cnt >= SWITCH_CYCLES:
                self._incumbent[entity] = best
                self._challenge.pop(entity, None)
                elected = best
            else:
                self._challenge[entity] = (best, cnt)
                elected = incumbent

        return {
            "zone": elected,
            "confidence": raw["confidence"] if elected == raw["zone"] else round(probs.get(elected, 0.0), 3),
            "min_dist": raw["min_dist"],
            "scores": {z: round(p, 3) for z, p in probs.items()},
        }


def zone_quality(
    zones: dict[str, dict[str, Any]],
    zone_name: str,
    model: ZoneNeuralModel | None = None,
) -> dict[str, Any]:
    """Compute sample coverage and training-fit accuracy for a zone."""
    zdata = zones.get(zone_name) or {}
    samples = zdata.get("samples") or []
    n = len(samples)
    if n == 0:
        return {"samples": 0, "receivers": 0, "accuracy": 0.0, "rating": "uncalibrated"}

    receivers = {r for s in samples for r in (s.get("rssi") or {})}
    if len(zones) >= 2:
        if model is None or zone_name not in getattr(model, "zone_names", ()):
            return {"samples": n, "receivers": len(receivers), "accuracy": None, "rating": "training"}
        step = max(1, n // 30)
        correct = 0
        tested = 0
        for idx in range(0, n, step):
            rmap = (samples[idx] or {}).get("rssi") or {}
            if not rmap:
                continue
            tested += 1
            if model.predict(rmap)["zone"] == zone_name:
                correct += 1
        acc = round(correct / tested, 3) if tested > 0 else 1.0
    else:
        acc = 1.0

    if n >= 15 and len(receivers) >= 2 and acc >= 0.8:
        rating = "good"
    elif n >= 5 and len(receivers) >= 1 and acc >= 0.5:
        rating = "fair"
    else:
        rating = "poor"

    return {"samples": n, "receivers": len(receivers), "accuracy": acc, "rating": rating}


class WalkSessionManager:
    """Tracks active walk-calibration recording sessions per tracked device."""

    def __init__(self) -> None:
        self._sessions: dict[str, dict[str, Any]] = {}

    def start(
        self,
        zone: str,
        device: str,
        *,
        floor: str | None = None,
        append: bool = True,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = time.time() if now is None else now
        zone_clean = str(zone or "").strip()
        dev_clean = str(device or "").strip()
        if not zone_clean:
            raise ValueError("Zone name is required")
        if not dev_clean:
            raise ValueError("Device is required")

        session = {
            "zone": zone_clean,
            "device": dev_clean,
            "floor": str(floor or DEFAULT_FLOOR_NAME).strip() or DEFAULT_FLOOR_NAME,
            "append": bool(append),
            "started_at": now,
            "last_sample_at": 0.0,
            "samples": [],
        }
        self._sessions[dev_clean] = session
        return self._public_session(session, now)

    def record(
        self,
        device: str,
        rssi_map: dict[str, float],
        *,
        now: float | None = None,
        device_offset: float = 0.0,
    ) -> bool:
        session = self._sessions.get(device)
        if not session or not rssi_map:
            return False
        now = time.time() if now is None else now
        if now - session["last_sample_at"] < MIN_SAMPLE_INTERVAL_S:
            return False
        cleaned = {
            str(r): round(_clamp_rssi(float(v) - device_offset), 2)
            for r, v in rssi_map.items()
            if isinstance(v, (int, float)) and math.isfinite(v) and v < 0
        }
        if not cleaned:
            return False
        if session["samples"] and cleaned == session["samples"][-1]["rssi"]:
            if now - session["last_sample_at"] < 4.0:
                return False
        session["samples"].append({"ts": round(now, 2), "device": device, "rssi": cleaned})
        session["last_sample_at"] = now
        return True

    def stop(self, device: str) -> dict[str, Any] | None:
        return self._sessions.pop(device, None)

    def active_for_zone(self, zone: str) -> list[str]:
        return [dev for dev, s in self._sessions.items() if s["zone"] == zone]

    def status(self, now: float | None = None) -> list[dict[str, Any]]:
        now = time.time() if now is None else now
        return [self._public_session(s, now) for s in self._sessions.values()]

    @staticmethod
    def _public_session(session: dict[str, Any], now: float) -> dict[str, Any]:
        last_rssi = session["samples"][-1]["rssi"] if session["samples"] else {}
        return {
            "zone": session["zone"],
            "device": session["device"],
            "floor": session["floor"],
            "append": session["append"],
            "started_at": session["started_at"],
            "elapsed_s": round(max(0.0, now - session["started_at"]), 1),
            "sample_count": len(session["samples"]),
            "receivers_seen": len({r for s in session["samples"] for r in s["rssi"]}),
            "last_rssi": last_rssi,
        }


def merge_walk_samples(
    store_data: dict[str, Any],
    zone_name: str,
    new_samples: list[dict[str, Any]],
    *,
    floor: str = DEFAULT_FLOOR_NAME,
    append: bool = True,
) -> dict[str, Any]:
    """Insert or append walked samples into ``store_data['zones']``."""
    zones = store_data.setdefault("zones", {})
    existing = zones.get(zone_name)
    if existing is None or not append:
        zone_id = (existing or {}).get("zone_id") or str(uuid.uuid4())
        entry = {
            "name": zone_name,
            "zone_id": zone_id,
            "floor": floor or DEFAULT_FLOOR_NAME,
            "samples": [],
        }
    else:
        entry = existing
        if floor:
            entry["floor"] = floor

    combined = list(entry.get("samples") or []) + list(new_samples)
    if len(combined) > MAX_SAMPLES_PER_ZONE:
        keep_new = min(len(new_samples), MAX_SAMPLES_PER_ZONE // 2)
        head_budget = MAX_SAMPLES_PER_ZONE - keep_new
        head = combined[: len(combined) - keep_new]
        if head_budget > 0 and len(head) > head_budget:
            idxs = np.linspace(0, len(head) - 1, head_budget, dtype=int)
            head = [head[i] for i in idxs]
        combined = head + combined[len(combined) - keep_new :]

    entry["samples"] = combined
    entry["updated_at"] = time.time()
    zones[zone_name] = entry
    return entry
