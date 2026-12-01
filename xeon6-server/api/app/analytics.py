"""
Classical ML layer, accelerated by oneDAL through Intel® Extension for Scikit-learn.

`patch_sklearn()` must run BEFORE any scikit-learn estimator is imported: from
then on RandomForestClassifier, KMeans, PCA and LinearRegression call oneDAL
kernels (AVX-512 / AMX-aware) instead of stock scikit-learn, with no other code
change. If the extension is missing (for example on a dev laptop), the same
code runs on stock scikit-learn and /api/v1/system reports it.

What this module does
---------------------
1. Feature engineering: turns a vehicle's last N minutes of OBD-II PIDs and its
   active DTCs into a fixed-length feature vector.
2. Failure-mode classifier (RandomForest): probability of each failure mode,
   including "healthy". Risk = 1 - P(healthy), blended with DTC severity.
3. Anomaly score (KMeans): distance to the nearest "healthy" centroid.
4. Fleet signature map (PCA): 2-D coordinates for the dashboard scatter plot.
5. Remaining useful life (LinearRegression): trend of battery voltage, coolant
   temperature and fuel trim versus time, extrapolated to a failure threshold.

The bootstrap model is trained on SYNTHETIC data whose distributions encode
well-known failure signatures. That is enough for the demo. In production,
retrain on your own labelled history (closed work orders → labels) with
POST /api/v1/ml/retrain after placing a CSV in DATA_DIR/training.csv.
"""
from __future__ import annotations

import importlib.metadata
import json
import logging
import os
import threading
import time

import numpy as np

log = logging.getLogger("analytics")

# --- 1. Turn on oneDAL acceleration BEFORE importing estimators -----------------
ONEDAL = {"enabled": False, "package": "scikit-learn-intelex", "version": None, "error": None}
try:
    from sklearnex import patch_sklearn  # Intel® Extension for Scikit-learn

    patch_sklearn()
    ONEDAL["enabled"] = True
    for pkg in ("scikit-learn-intelex", "daal"):
        try:
            ONEDAL["version" if pkg.startswith("scikit") else "onedal_version"] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            pass
except Exception as exc:  # pragma: no cover - depends on the platform
    ONEDAL["error"] = f"{type(exc).__name__}: {exc}"
    if "distutils" in str(exc) or "packaging" in str(exc):
        ONEDAL["hint"] = ("Python 3.12+ has no distutils: install 'packaging' and 'setuptools' in the API "
                          "environment (pip install -r requirements.txt) or rebuild the image "
                          "(docker compose build --no-cache api).")
    elif isinstance(exc, ImportError):
        ONEDAL["hint"] = "pip install scikit-learn-intelex (see xeon6-server/README.md)."
    log.warning("Intel Extension for Scikit-learn not available, using stock scikit-learn (%s). %s",
                ONEDAL["error"], ONEDAL.get("hint", ""), exc_info=True)

import joblib  # noqa: E402
from sklearn.cluster import KMeans  # noqa: E402  (oneDAL-backed after patching)
from sklearn.decomposition import PCA  # noqa: E402
from sklearn.ensemble import RandomForestClassifier  # noqa: E402
from sklearn.linear_model import LinearRegression  # noqa: E402
from sklearn.preprocessing import StandardScaler  # noqa: E402

from . import dtc_kb  # noqa: E402
from .config import settings  # noqa: E402
from .db import Database, now_ms  # noqa: E402

ONEDAL["estimators"] = {
    est.__name__: est.__module__
    for est in (RandomForestClassifier, KMeans, PCA, LinearRegression)
}
# Patched estimators come from sklearnex / daal4py modules instead of sklearn.*
ONEDAL["patched_estimators"] = sum(
    1 for m in ONEDAL["estimators"].values() if m.startswith(("sklearnex", "daal4py", "onedal")))
if ONEDAL["enabled"] and not ONEDAL["patched_estimators"]:
    ONEDAL["error"] = "patch_sklearn() ran, but the estimators are still stock scikit-learn classes"
    log.warning(ONEDAL["error"])

FAILURE_MODES = [
    "healthy",
    "vacuum_leak",        # lean at idle, trims high, MAF low (P0171/P0174)
    "misfire_ignition",   # rough idle, P030x
    "cooling_system",     # overheating or thermostat stuck open
    "charging_system",    # alternator / battery (P0562, P0620)
    "catalyst",           # P0420/P0430, DPF/SCR
    "sensor_fault",       # O2 / MAF / ECT sensor faults, rich running
]
MODE_LABELS = {
    "healthy": "Healthy",
    "vacuum_leak": "Air leak / lean condition",
    "misfire_ignition": "Misfire / ignition",
    "cooling_system": "Cooling system",
    "charging_system": "Charging system / battery",
    "catalyst": "Catalyst / after-treatment",
    "sensor_fault": "Sensor fault / rich running",
}

FEATURES = [
    "coolant_max", "coolant_mean", "ltft_b1", "ltft_b2", "ltft_mean", "stft_mean",
    "trim_idle", "trim_load", "trim_idle_minus_load", "maf_idle",
    "voltage_min_run", "voltage_mean_run", "rpm_idle_std", "load_mean", "iat_mean",
    "n_misfire", "n_lean", "n_rich", "n_cooling", "n_charging", "n_catalyst",
    "n_sensor", "n_network", "n_pending", "mil_on",
]
# Values used when a PID is not supported by the vehicle or not yet seen.
DEFAULTS = {
    "coolant_max": 92.0, "coolant_mean": 88.0, "ltft_b1": 0.0, "ltft_b2": 0.0, "ltft_mean": 0.0,
    "stft_mean": 0.0, "trim_idle": 0.0, "trim_load": 0.0, "trim_idle_minus_load": 0.0,
    "maf_idle": 3.5, "voltage_min_run": 13.8, "voltage_mean_run": 14.1, "rpm_idle_std": 15.0,
    "load_mean": 30.0, "iat_mean": 30.0,
}


# ----------------------------------------------------------------------------------
# Feature engineering
# ----------------------------------------------------------------------------------
def _vals(rows, key, pred=None):
    out = []
    for r in rows:
        v = r.get(key)
        if v is None:
            continue
        if pred is not None and not pred(r):
            continue
        out.append(float(v))
    return out


def _mean(xs, default):
    return float(np.mean(xs)) if xs else default


def build_features(readings: list[dict], dtcs: list[dict]) -> dict:
    """One feature vector from a window of readings plus the active DTC list."""
    running = lambda r: (r.get("rpm") or 0) > 500  # noqa: E731
    idle = lambda r: 500 < (r.get("rpm") or 0) < 1000 and (r.get("speed_kmh") or 0) < 5  # noqa: E731
    load = lambda r: (r.get("rpm") or 0) > 1800  # noqa: E731

    def trim(r):
        vals = [r.get("ltft_b1_pct"), r.get("ltft_b2_pct")]
        vals = [v for v in vals if v is not None]
        return float(np.mean(vals)) if vals else None

    coolant = _vals(readings, "coolant_c", running)
    # Average coolant only after warm-up (10 min run time), otherwise every cold
    # start would look like a thermostat stuck open. The max uses all readings.
    warm = lambda r: (r.get("runtime_s") is None or r["runtime_s"] >= 600) and running(r)  # noqa: E731
    coolant_warm = _vals(readings, "coolant_c", warm)
    ltft1, ltft2 = _vals(readings, "ltft_b1_pct"), _vals(readings, "ltft_b2_pct")
    stft = _vals(readings, "stft_b1_pct") + _vals(readings, "stft_b2_pct")
    idle_trims = [t for t in (trim(r) for r in readings if idle(r)) if t is not None]
    load_trims = [t for t in (trim(r) for r in readings if load(r)) if t is not None]
    volts = _vals(readings, "module_voltage_v", running)
    idle_rpm = _vals(readings, "rpm", idle)

    f = {
        # Overheating can still show before warm-up completes; a cold engine must not look faulty.
        "coolant_max": max(coolant_warm) if coolant_warm else max([c for c in coolant if c > DEFAULTS["coolant_max"]] or [DEFAULTS["coolant_max"]]),
        "coolant_mean": _mean(coolant_warm, DEFAULTS["coolant_mean"]),
        "ltft_b1": _mean(ltft1, 0.0),
        "ltft_b2": _mean(ltft2, _mean(ltft1, 0.0)),  # single-bank engines: mirror bank 1
        "stft_mean": _mean(stft, 0.0),
        "trim_idle": _mean(idle_trims, _mean(ltft1, 0.0)),
        "trim_load": _mean(load_trims, _mean(ltft1, 0.0)),
        "maf_idle": _mean(_vals(readings, "maf_gps", idle), DEFAULTS["maf_idle"]),
        "voltage_min_run": float(np.percentile(volts, 5)) if volts else DEFAULTS["voltage_min_run"],
        "voltage_mean_run": _mean(volts, DEFAULTS["voltage_mean_run"]),
        "rpm_idle_std": float(np.std(idle_rpm)) if len(idle_rpm) > 3 else DEFAULTS["rpm_idle_std"],
        "load_mean": _mean(_vals(readings, "engine_load_pct", running), DEFAULTS["load_mean"]),
        "iat_mean": _mean(_vals(readings, "intake_air_c"), DEFAULTS["iat_mean"]),
    }
    f["ltft_mean"] = (f["ltft_b1"] + f["ltft_b2"]) / 2
    f["trim_idle_minus_load"] = f["trim_idle"] - f["trim_load"]

    counts = {g: 0 for g in ("misfire", "lean", "rich", "cooling", "charging", "catalyst", "sensor", "network")}
    n_pending = 0
    for d in dtcs:
        if d.get("kind") == "pending":
            n_pending += 1
        g = dtc_kb.group_of(d["code"])
        if g:
            counts[g] += 1
    for g, n in counts.items():
        f[f"n_{g}"] = float(n)
    f["n_pending"] = float(n_pending)
    mil = [r.get("mil_on") for r in readings if r.get("mil_on") is not None]
    f["mil_on"] = float(mil[-1]) if mil else 0.0
    return f


def to_matrix(feats: list[dict]) -> np.ndarray:
    return np.array([[float(f.get(k, DEFAULTS.get(k, 0.0))) for k in FEATURES] for f in feats], dtype=np.float64)


# ----------------------------------------------------------------------------------
# Synthetic bootstrap data (encodes textbook failure signatures)
# ----------------------------------------------------------------------------------
def synthetic_dataset(n_per_class: int = 1500, seed: int = 7) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    rows, labels = [], []

    def base(n):
        b = {
            "coolant_max": rng.normal(93, 3, n), "coolant_mean": rng.normal(88, 3, n),
            "ltft_b1": rng.normal(0, 3, n), "ltft_b2": rng.normal(0, 3, n),
            "stft_mean": rng.normal(0, 2, n), "maf_idle": rng.normal(3.5, 0.6, n),
            "voltage_min_run": rng.normal(13.7, 0.25, n), "voltage_mean_run": rng.normal(14.1, 0.2, n),
            "rpm_idle_std": np.abs(rng.normal(15, 6, n)), "load_mean": rng.normal(30, 8, n),
            "iat_mean": rng.normal(30, 8, n),
        }
        b["trim_idle"] = (b["ltft_b1"] + b["ltft_b2"]) / 2 + rng.normal(0, 1.5, n)
        b["trim_load"] = (b["ltft_b1"] + b["ltft_b2"]) / 2 + rng.normal(0, 1.5, n)
        for k in ("n_misfire", "n_lean", "n_rich", "n_cooling", "n_charging", "n_catalyst",
                  "n_sensor", "n_network", "n_pending", "mil_on"):
            b[k] = np.zeros(n)
        b["n_network"] = (rng.random(n) < 0.02).astype(float)  # occasional benign U-code
        return b

    def codes(n, p_code, max_codes=2):
        return np.where(rng.random(n) < p_code, rng.integers(1, max_codes + 1, n), 0).astype(float)

    for mode in FAILURE_MODES:
        n = n_per_class * (2 if mode == "healthy" else 1)
        b = base(n)
        # Roughly 40% of developing faults have NO code yet: the model must learn
        # the sensor signature, which is how we get ahead of the DTC.
        if mode == "vacuum_leak":
            shift = rng.normal(14, 4, n)
            b["ltft_b1"] += shift
            b["ltft_b2"] += shift + rng.normal(0, 2, n)
            b["trim_idle"] = shift + rng.normal(5, 3, n)
            b["trim_load"] = shift * 0.35 + rng.normal(0, 2, n)
            b["maf_idle"] -= np.abs(rng.normal(0.8, 0.3, n))
            b["rpm_idle_std"] += np.abs(rng.normal(15, 8, n))
            b["n_lean"] = codes(n, 0.6)
        elif mode == "misfire_ignition":
            b["rpm_idle_std"] = np.abs(rng.normal(70, 20, n))
            b["stft_mean"] += rng.normal(3, 2, n)
            b["n_misfire"] = codes(n, 0.65, 3)
        elif mode == "cooling_system":
            hot = rng.random(n) < 0.7  # overheating vs thermostat stuck open
            b["coolant_max"] = np.where(hot, rng.normal(112, 5, n), rng.normal(76, 4, n))
            b["coolant_mean"] = np.where(hot, rng.normal(103, 5, n), rng.normal(70, 4, n))
            b["n_cooling"] = codes(n, 0.5, 1)
        elif mode == "charging_system":
            b["voltage_min_run"] = rng.normal(12.3, 0.35, n)
            b["voltage_mean_run"] = rng.normal(12.8, 0.3, n)
            b["n_charging"] = codes(n, 0.45, 1)
        elif mode == "catalyst":
            b["stft_mean"] += rng.normal(1.5, 1.5, n)
            b["n_catalyst"] = codes(n, 0.85, 2)
        elif mode == "sensor_fault":
            sign = np.where(rng.random(n) < 0.5, -1, 1)
            b["ltft_b1"] += sign * np.abs(rng.normal(9, 3, n))
            b["trim_idle"] = b["ltft_b1"] + rng.normal(0, 2, n)
            b["trim_load"] = b["ltft_b1"] + rng.normal(0, 2, n)
            b["maf_idle"] += rng.normal(0.6, 0.8, n)
            b["n_sensor"] = codes(n, 0.7, 2)
            b["n_rich"] = np.where(sign < 0, codes(n, 0.4, 1), 0)
        b["ltft_mean"] = (b["ltft_b1"] + b["ltft_b2"]) / 2
        b["trim_idle_minus_load"] = b["trim_idle"] - b["trim_load"]
        n_codes = sum(b[k] for k in ("n_misfire", "n_lean", "n_rich", "n_cooling", "n_charging",
                                     "n_catalyst", "n_sensor"))
        b["n_pending"] = np.where(n_codes > 0, (rng.random(n) < 0.4).astype(float), 0)
        b["mil_on"] = np.where(n_codes > 0, (rng.random(n) < 0.7).astype(float), 0)
        rows.append(np.column_stack([b[k] for k in FEATURES]))
        labels.extend([mode] * n)
    return np.vstack(rows), np.array(labels)


# ----------------------------------------------------------------------------------
# Model bundle
# ----------------------------------------------------------------------------------
class FleetModels:
    def __init__(self, model_dir: str):
        self.model_dir = model_dir
        self.lock = threading.Lock()
        self.scaler: StandardScaler | None = None
        self.clf: RandomForestClassifier | None = None
        self.kmeans: KMeans | None = None
        self.pca: PCA | None = None
        self.anomaly_scale = 1.0
        self.stats: dict = {"trained_at": None, "train_ms": None, "n_train": None,
                            "source": None, "last_batch": None, "backend": "onedal", "device": "CPU"}
        self.ov = None   # OpenVINOScorer when ML_BACKEND=openvino

    @property
    def path(self) -> str:
        return os.path.join(self.model_dir, "fleet_models.joblib")

    def load_or_train(self) -> None:
        os.makedirs(self.model_dir, exist_ok=True)
        if os.path.exists(self.path):
            try:
                bundle = joblib.load(self.path)
                same_rf = bundle.get("rf_params") == [settings.rf_trees, settings.rf_max_depth]
                if bundle.get("features") == FEATURES and bundle.get("modes") == FAILURE_MODES and same_rf:
                    self._set(bundle)
                    log.info("Loaded ML models from %s", self.path)
                    return
            except Exception as exc:
                log.warning("Could not load saved models (%s); retraining", exc)
        self.train()

    def _set(self, bundle: dict) -> None:
        with self.lock:
            self.scaler, self.clf = bundle["scaler"], bundle["clf"]
            self.kmeans, self.pca = bundle["kmeans"], bundle["pca"]
            self.anomaly_scale = bundle["anomaly_scale"]
            self.stats.update(bundle.get("stats", {}))
        if settings.ml_backend == "openvino":
            self._compile_openvino()

    def _compile_openvino(self) -> None:
        """Compile scaler + forest + KMeans + PCA into one OpenVINO model (NPU first)."""
        try:
            from .ov_ml import OpenVINOScorer
            cache = settings.ov_cache_dir or os.path.join(settings.data_dir, "ov_cache")
            devices = [d.strip().upper() for d in settings.ov_ml_devices.split(",") if d.strip()]
            scorer = OpenVINOScorer(self.scaler, self.clf, self.kmeans, self.pca, self.anomaly_scale,
                                    batch=settings.ov_batch, devices=devices, cache_dir=cache)
            X, _ = synthetic_dataset(n_per_class=60, seed=123)
            parity = scorer.parity(X, self.scaler, self.clf, self.kmeans, self.pca, self.anomaly_scale)
            self.ov = scorer
            self.stats.update(backend="openvino", device=scorer.device)
            self.stats["openvino"] = {"device": scorer.device, "device_name": scorer.device_name,
                                      "graph_variant": scorer.variant,
                                      "compile_ms": scorer.compile_ms, "batch": scorer.batch,
                                      "available": scorer.available, "skipped": scorer.errors,
                                      "forest_as_gemm": {k: scorer.graph[k] for k in ("T", "N", "L", "K")},
                                      "parity_vs_sklearn": parity}
            log.info("Classical ML on OpenVINO %s, parity %s", scorer.device, parity)
        except Exception as exc:
            self.ov = None
            self.stats.update(backend="onedal", device="CPU")
            self.stats["openvino"] = {"error": f"{type(exc).__name__}: {exc}"[:600]}
            log.warning("OpenVINO ML backend unavailable, using oneDAL on CPU: %s", exc)

    def train(self, csv_path: str | None = None) -> dict:
        """Train all four estimators. Uses DATA_DIR/training.csv if it exists.

        CSV format: one column per name in FEATURES plus a `label` column whose
        values are in FAILURE_MODES.
        """
        t0 = time.perf_counter()
        source = "synthetic"
        if csv_path and os.path.exists(csv_path):
            import csv
            with open(csv_path, newline="") as f:
                rows = list(csv.DictReader(f))
            X = np.array([[float(r[k]) for k in FEATURES] for r in rows])
            y = np.array([r["label"] for r in rows])
            source = f"csv:{os.path.basename(csv_path)} ({len(rows)} rows)"
        else:
            X, y = synthetic_dataset()

        scaler = StandardScaler().fit(X)
        Xs = scaler.transform(X)
        clf = RandomForestClassifier(n_estimators=settings.rf_trees, max_depth=settings.rf_max_depth,
                                     n_jobs=-1, random_state=0)
        clf.fit(Xs, y)
        healthy = Xs[y == "healthy"]
        kmeans = KMeans(n_clusters=8, n_init=4, random_state=0).fit(healthy)
        d = np.min(kmeans.transform(healthy), axis=1)
        anomaly_scale = float(np.percentile(d, 95)) or 1.0
        pca = PCA(n_components=2, random_state=0).fit(Xs)
        train_ms = (time.perf_counter() - t0) * 1000

        stats = {"trained_at": now_ms(), "train_ms": round(train_ms, 1), "n_train": int(len(X)),
                 "source": source, "classes": list(clf.classes_)}
        bundle = {"features": FEATURES, "modes": FAILURE_MODES, "rf_params": [settings.rf_trees, settings.rf_max_depth],
                  "scaler": scaler, "clf": clf,
                  "kmeans": kmeans, "pca": pca, "anomaly_scale": anomaly_scale, "stats": stats}
        self._set(bundle)
        joblib.dump(bundle, self.path)
        log.info("Trained ML models on %d samples in %.0f ms (oneDAL=%s)", len(X), train_ms, ONEDAL["enabled"])
        return stats

    def score(self, feats: list[dict], dtc_lists: list[list[dict]]) -> list[dict]:
        """Batch-score many vehicles in one call: this is where oneDAL shines."""
        if not feats:
            return []
        t0 = time.perf_counter()
        with self.lock:
            raw = to_matrix(feats)
            classes = list(self.clf.classes_)
            if self.ov is not None:          # NPU / GPU via OpenVINO
                try:
                    proba, dist, xy = self.ov.run(raw)
                except Exception as exc:
                    log.warning("OpenVINO inference failed (%s); falling back to oneDAL on CPU", exc)
                    self.ov = None
                    self.stats.update(backend="onedal", device="CPU")
            if self.ov is None:              # oneDAL on CPU
                X = self.scaler.transform(raw)
                proba = self.clf.predict_proba(X)
                dist = np.min(self.kmeans.transform(X), axis=1) / self.anomaly_scale
                xy = self.pca.transform(X)
        ms = (time.perf_counter() - t0) * 1000
        self.stats["last_batch"] = {"n": len(feats), "ms": round(ms, 2), "ts": now_ms(),
                                    "backend": self.stats["backend"], "device": self.stats["device"]}

        out = []
        h_idx = classes.index("healthy")
        for i, f in enumerate(feats):
            probs = {c: float(proba[i, j]) for j, c in enumerate(classes)}
            p_fail = 1.0 - probs["healthy"]
            sev = [dtc_kb.describe(d["code"])["severity"] for d in dtc_lists[i]]
            sev_norm = min(sum(sev) / 6.0, 1.0)
            anomaly = float(dist[i])
            risk = 0.65 * p_fail + 0.2 * min(max(anomaly - 1.0, 0) / 2.0, 1.0) + 0.15 * sev_norm
            if f.get("mil_on"):
                risk += 0.05
            if max(sev, default=0) >= 3:
                risk = max(risk, 0.6)
            risk = float(min(max(risk, 0.0), 1.0))
            mode = max((c for c in classes if c != "healthy"), key=lambda c: probs[c])
            if probs["healthy"] >= 0.5 and risk < 0.3:
                mode = "healthy"
            else:
                risk = min(risk, 0.4 + 0.6 * MODE_SEVERITY.get(mode, 1.0))
            out.append({
                "risk": round(risk, 3),
                "health": round(100 * (1 - risk)),
                "level": level_for(risk),
                "failure_mode": mode,
                "mode_probs": {c: round(p, 3) for c, p in sorted(probs.items(), key=lambda kv: -kv[1])},
                "anomaly": round(anomaly, 2),
                "pca": [round(float(xy[i, 0]), 3), round(float(xy[i, 1]), 3)],
                "p_healthy": round(float(proba[i, h_idx]), 3),
            })
        return out


# How serious each failure mode is if left alone (1.0 = can stop the vehicle or damage the engine).
# Caps the risk so, e.g., an ageing catalyst is "warning", not "critical".
MODE_SEVERITY = {"misfire_ignition": 1.0, "cooling_system": 1.0, "charging_system": 0.9,
                 "vacuum_leak": 0.8, "sensor_fault": 0.55, "catalyst": 0.5}


def level_for(risk: float) -> str:
    if risk >= 0.75:
        return "critical"
    if risk >= 0.55:
        return "warning"
    if risk >= 0.3:
        return "watch"
    return "ok"


# ----------------------------------------------------------------------------------
# Remaining useful life (LinearRegression on degradation trends)
# ----------------------------------------------------------------------------------
def _warm(r):
    return (r.get("rpm") or 0) > 500 and (r.get("runtime_s") is None or r["runtime_s"] >= 600)


RUL_TARGETS = [
    # (component, value fn, threshold, direction). Only warm, running engines are used,
    # otherwise every cold start looks like a rising-temperature trend.
    ("Battery / charging", lambda r: r.get("module_voltage_v") if _warm(r) else None, 13.0, -1),
    ("Cooling system", lambda r: r.get("coolant_c") if _warm(r) else None, 110.0, +1),
    ("Fuel trim (air/fuel)", lambda r: None if r.get("ltft_b1_pct") is None or not _warm(r) else
     abs(np.mean([v for v in (r.get("ltft_b1_pct"), r.get("ltft_b2_pct")) if v is not None])), 25.0, +1),
]
RUL_MIN_SPAN_MIN = float(os.getenv("RUL_MIN_SPAN_MIN", "30"))


def estimate_rul(readings: list[dict]) -> tuple[float | None, str | None]:
    """Days until a degradation trend crosses its threshold (None if no credible trend).

    A trend is used only if it spans RUL_MIN_SPAN_MIN minutes and the fitted change
    over the window is at least twice the residual noise.
    """
    best: tuple[float, str] | None = None
    for name, fn, thr, direction in RUL_TARGETS:
        pts = [(r["ts"], fn(r)) for r in readings]
        pts = [(t, float(v)) for t, v in pts if v is not None]
        if len(pts) < 30 or pts[-1][0] - pts[0][0] < RUL_MIN_SPAN_MIN * 60_000:
            continue
        t = np.array([p[0] for p in pts], dtype=np.float64)
        t = (t - t[0]) / 86_400_000.0  # days
        y = np.array([p[1] for p in pts])
        reg = LinearRegression().fit(t.reshape(-1, 1), y)
        slope = float(reg.coef_[0])
        resid = float(np.std(y - reg.predict(t.reshape(-1, 1)))) or 1e-6
        if abs(slope * (t[-1] - t[0])) < 2 * resid:
            continue  # no significant trend
        current = float(reg.predict(np.array([[t[-1]]]))[0])
        if (current - thr) * direction >= 0:
            days = 0.0
        elif slope * direction > 0:
            days = (thr - current) / slope
        else:
            continue
        days = float(min(max(days, 0.0), 365.0))
        if best is None or days < best[0]:
            best = (days, name)
    return (round(best[0], 1), best[1]) if best else (None, None)


# ----------------------------------------------------------------------------------
# Fleet scoring loop body
# ----------------------------------------------------------------------------------
def score_vehicles(db: Database, models: FleetModels, vins: list[str], window_min: int,
                   rul_hours: int = 24) -> list[dict]:
    since = now_ms() - window_min * 60_000
    feats, dtc_lists, keep, ruls = [], [], [], []
    for vin in vins:
        readings = db.readings_since(vin, since)
        if not readings:
            last = db.one("SELECT MAX(ts) AS t FROM readings WHERE vin=?", (vin,))
            if not last or not last["t"]:
                continue
            readings = db.readings_since(vin, last["t"] - window_min * 60_000)  # last session
        dtcs = db.active_dtcs(vin)
        feats.append(build_features(readings, dtcs))
        dtc_lists.append(dtcs)
        keep.append((vin, len(readings)))
        long = db.readings_since(vin, now_ms() - rul_hours * 3_600_000, limit=3000)
        ruls.append(estimate_rul(long if len(long) >= 20 else readings))

    results = models.score(feats, dtc_lists)
    ts = now_ms()
    out = []
    for (vin, n), f, res, (rul, comp) in zip(keep, feats, results, ruls):
        db.execute(
            """INSERT INTO scores (vin, ts, risk, health, level, failure_mode, mode_probs, anomaly,
                                   rul_days, rul_component, pca_x, pca_y, features, n_readings)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(vin) DO UPDATE SET ts=excluded.ts, risk=excluded.risk, health=excluded.health,
                 level=excluded.level, failure_mode=excluded.failure_mode, mode_probs=excluded.mode_probs,
                 anomaly=excluded.anomaly, rul_days=excluded.rul_days, rul_component=excluded.rul_component,
                 pca_x=excluded.pca_x, pca_y=excluded.pca_y, features=excluded.features,
                 n_readings=excluded.n_readings""",
            (vin, ts, res["risk"], res["health"], res["level"], res["failure_mode"],
             json.dumps(res["mode_probs"]), res["anomaly"], rul, comp, res["pca"][0], res["pca"][1],
             json.dumps({k: round(v, 3) for k, v in f.items()}), n))
        db.execute("INSERT INTO score_history (vin, ts, risk, level, failure_mode) VALUES (?,?,?,?,?)",
                   (vin, ts, res["risk"], res["level"], res["failure_mode"]))
        out.append({"vin": vin, **res, "rul_days": rul, "rul_component": comp})
    return out
