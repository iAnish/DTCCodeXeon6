"""
Classical-ML inference on the Intel® Core™ Ultra NPU through OpenVINO™.

Training stays on the CPU with oneDAL (Intel® Extension for Scikit-learn): the
NPU is an inference engine. After training, the whole scoring pipeline is
compiled into ONE OpenVINO model that runs on the NPU:

    features ─▶ StandardScaler ─▶ RandomForest (as GEMMs) ─▶ P(failure mode)
                              ├─▶ KMeans distance          ─▶ anomaly score
                              └─▶ PCA projection           ─▶ fleet-map x, y

Decision trees have no NPU kernel, so each tree is rewritten as dense matrix
operations (the "GEMM strategy" that Microsoft Hummingbird popularised):

    cond  = (x_s · A) <= thresholds        A: one-hot feature selector per internal node
    leaf  = (cond · C) == D                C: +1 left-ancestor / -1 right-ancestor per leaf,
                                           D: number of left ancestors per leaf
    proba = mean_t(leaf · E)               E: class distribution stored in each leaf

Only MatMul, LessEqual, Equal, ReduceMean, ReduceMin, Sqrt and element-wise ops
are used, all available on NPU, GPU and CPU. Shapes are static (NPU requirement):
batches are padded to OV_BATCH rows.

Device selection tries OV_ML_DEVICES in order (default NPU, GPU, CPU) and
records which one compiled. A parity check against scikit-learn runs right after
compilation and is reported at /api/v1/system.
"""
from __future__ import annotations

import logging
import os
import time

import numpy as np

log = logging.getLogger("ov_ml")


# ----------------------------------------------------------------------------------
# Forest -> dense tensors
# ----------------------------------------------------------------------------------
def forest_to_gemm(rf, n_features: int) -> dict:
    """Convert a fitted RandomForestClassifier into the A, thr, C, D, E tensors."""
    trees = [est.tree_ for est in rf.estimators_]
    n_cls = len(rf.classes_)
    internals = [np.where(t.children_left != -1)[0] for t in trees]
    leaves = [np.where(t.children_left == -1)[0] for t in trees]
    T = len(trees)
    N = max(1, max(len(i) for i in internals))
    L = max(len(lv) for lv in leaves)

    A = np.zeros((n_features, T * N), np.float32)
    thr64 = np.zeros((T * N,), np.float64)
    C = np.zeros((T, N, L), np.float32)
    D = np.full((T, 1, L), -1.0, np.float32)          # padded leaves can never match
    E = np.zeros((T, L, n_cls), np.float32)

    for t, tree in enumerate(trees):
        n_idx = {node: k for k, node in enumerate(internals[t])}
        l_idx = {node: k for k, node in enumerate(leaves[t])}
        for node, k in n_idx.items():
            A[tree.feature[node], t * N + k] = 1.0
            thr64[t * N + k] = tree.threshold[node]
        # depth-first walk carrying the ancestors (+1 = went left, -1 = went right)
        stack = [(0, [])]
        while stack:
            node, path = stack.pop()
            if tree.children_left[node] == -1:
                k = l_idx[node]
                for anc, direction in path:
                    C[t, anc, k] = direction
                D[t, 0, k] = sum(1 for _, d in path if d > 0)
                v = tree.value[node, 0, :].astype(np.float64)
                E[t, k, :] = (v / v.sum()) if v.sum() > 0 else 0
                continue
            a = n_idx[node]
            stack.append((tree.children_left[node], path + [(a, +1.0)]))
            stack.append((tree.children_right[node], path + [(a, -1.0)]))
    # scikit-learn compares float32 inputs with float64 thresholds. Rounding each threshold DOWN to
    # the nearest float32 gives identical decisions for every float32 input.
    thr = thr64.astype(np.float32)
    up = thr.astype(np.float64) > thr64
    thr[up] = np.nextafter(thr[up], np.float32(-np.inf))
    return {"A": A, "thr": thr, "C": C, "D": D, "E": E, "T": T, "N": N, "L": L, "K": n_cls}


def gemm_reference(g: dict, xs: np.ndarray) -> np.ndarray:
    """NumPy version of the forest graph (used to validate the conversion)."""
    B = xs.shape[0]
    cond = ((xs @ g["A"]) <= g["thr"]).astype(np.float32).reshape(B, g["T"], g["N"]).transpose(1, 0, 2)
    leaf = (np.matmul(cond, g["C"]) == g["D"]).astype(np.float32)
    return np.matmul(leaf, g["E"]).mean(axis=0)


# ----------------------------------------------------------------------------------
# OpenVINO model
# ----------------------------------------------------------------------------------
def _opset():
    """Newest OpenVINO opset module available (layout changed across releases)."""
    import importlib
    for v in range(16, 7, -1):
        for mod in (f"openvino.opset{v}", f"openvino.runtime.opset{v}"):
            try:
                return importlib.import_module(mod)
            except ImportError:
                continue
    raise ImportError("no OpenVINO opset module found")


class OpenVINOScorer:
    """Compiled scoring pipeline on NPU (or the first device in OV_ML_DEVICES that works).

    Two graph variants are tried per device:
      * "logical"    – LessEqual / Equal / Convert (exact)
      * "arithmetic" – Clamp / Abs / Relu only, for compilers without boolean ops
                       (same decisions except within 1e-4 of a split threshold)
    """

    VARIANTS = ("logical", "arithmetic")

    def __init__(self, scaler, rf, kmeans, pca, anomaly_scale: float, batch: int = 32,
                 devices: list[str] | None = None, cache_dir: str | None = None):
        import openvino as ov

        self.ov = ov
        self.ops = _opset()
        self.batch = batch
        self.n_features = int(scaler.mean_.shape[0])
        self.classes = list(rf.classes_)
        self.graph = forest_to_gemm(rf, self.n_features)
        self._parts = (scaler, kmeans, pca, anomaly_scale)

        core = ov.Core()
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)
            core.set_property({"CACHE_DIR": cache_dir})   # NPU compilation is cached across restarts
        self.available = list(core.available_devices)

        self.device = self.variant = self.compile_ms = None
        self.errors: dict[str, str] = {}
        for dev in devices or ["NPU", "GPU", "CPU"]:
            if not any(a == dev or a.startswith(dev + ".") for a in self.available):
                self.errors[dev] = "not available in this container"
                continue
            for variant in self.VARIANTS:
                try:
                    model = self.build_model(variant)
                    t0 = time.perf_counter()
                    self.compiled = core.compile_model(model, dev, {"PERFORMANCE_HINT": "LATENCY"})
                    self.compile_ms = round((time.perf_counter() - t0) * 1000, 1)
                    self.device, self.variant, self.model = dev, variant, model
                    break
                except Exception as exc:  # unsupported op / driver problem: next variant or device
                    self.errors[f"{dev}/{variant}"] = f"{type(exc).__name__}: {str(exc)[:300]}"
                    log.warning("OpenVINO could not compile the %s ML graph for %s: %s", variant, dev, exc)
            if self.device:
                break
        if self.device is None:
            raise RuntimeError(f"no OpenVINO device could run the ML model: {self.errors}")
        try:
            self.device_name = core.get_property(self.device, "FULL_DEVICE_NAME")
        except Exception:
            self.device_name = self.device
        self.request = self.compiled.create_infer_request()
        log.info("Classical ML compiled for %s (%s, %s graph) in %.0f ms",
                 self.device, self.device_name, self.variant, self.compile_ms)

    def build_model(self, variant: str = "logical"):
        """Build the OpenVINO graph: scaler -> forest (GEMM) + KMeans distance + PCA."""
        ov, ops, g = self.ov, self.ops, self.graph
        scaler, kmeans, pca, anomaly_scale = self._parts
        f32, B = np.float32, self.batch

        def const(a, dtype=f32):
            return ops.constant(np.asarray(a, dtype=dtype))

        x = ops.parameter([B, self.n_features], f32, name="features")
        xs = ops.multiply(ops.subtract(x, const(scaler.mean_)), const(1.0 / scaler.scale_))

        # --- random forest as GEMMs
        h = ops.matmul(xs, const(g["A"]), False, False)                        # [B, T*N]
        if variant == "logical":
            cond = ops.convert(ops.less_equal(h, const(g["thr"])), "f32")
        else:  # 1 when h <= thr, 0 when h > thr + 1e-4
            cond = ops.clamp(ops.add(ops.multiply(ops.subtract(const(g["thr"]), h), const(1e4)), const(1.0)), 0.0, 1.0)
        cond = ops.reshape(cond, const([B, g["T"], g["N"]], np.int64), False)
        cond = ops.transpose(cond, const([1, 0, 2], np.int64))                # [T, B, N]
        s = ops.matmul(cond, const(g["C"]), False, False)                      # [T, B, L]
        if variant == "logical":
            leaf = ops.convert(ops.equal(s, const(g["D"])), "f32")
        else:  # s and D are small integers: 1 - |s - D| is 1 on the reached leaf, <= 0 elsewhere
            leaf = ops.relu(ops.subtract(const(1.0), ops.abs(ops.subtract(s, const(g["D"])))))
        p = ops.matmul(leaf, const(g["E"]), False, False)                      # [T, B, K]
        proba = ops.reduce_mean(p, const([0], np.int64), False)                # [B, K]

        # --- KMeans: distance to the nearest healthy centroid
        centers = kmeans.cluster_centers_.astype(f32)
        xx = ops.reduce_sum(ops.multiply(xs, xs), const([1], np.int64), True)  # [B, 1]
        xc = ops.matmul(xs, const(centers.T), False, False)                     # [B, k]
        d2 = ops.add(ops.subtract(xx, ops.multiply(xc, const(2.0))), const((centers ** 2).sum(1)[None, :]))
        dmin = ops.reduce_min(d2, const([1], np.int64), False)
        anomaly = ops.multiply(ops.sqrt(ops.maximum(dmin, const(0.0))), const(1.0 / anomaly_scale))

        # --- PCA projection for the fleet map
        xy = ops.matmul(ops.subtract(xs, const(pca.mean_)), const(pca.components_.T), False, False)

        for node, name in ((proba, "failure_mode_proba"), (anomaly, "anomaly"), (xy, "pca_xy")):
            node.output(0).get_tensor().set_names({name})
        return ov.Model([proba, anomaly, xy], [x], "fleet_classical_ml")

    def run(self, X: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """X: raw (unscaled) features [n, F]. Returns proba [n, K], anomaly [n], xy [n, 2]."""
        n = X.shape[0]
        outs = ([], [], [])
        for start in range(0, n, self.batch):
            chunk = X[start:start + self.batch].astype(np.float32)
            pad = np.zeros((self.batch, self.n_features), np.float32)
            pad[:len(chunk)] = chunk
            res = self.request.infer({0: pad})
            for k in range(3):
                outs[k].append(np.asarray(res[self.compiled.output(k)])[:len(chunk)])
        return tuple(np.concatenate(o) for o in outs)

    def parity(self, X: np.ndarray, scaler, rf, kmeans, pca, anomaly_scale: float) -> dict:
        """Compare against scikit-learn on the same inputs (reported to the dashboard)."""
        proba, anom, xy = self.run(X)
        Xs = scaler.transform(X)
        ref = rf.predict_proba(Xs)
        ref_an = np.min(kmeans.transform(Xs), axis=1) / anomaly_scale
        ref_xy = pca.transform(Xs)
        return {
            "samples": int(len(X)),
            "class_agreement": round(float(np.mean(proba.argmax(1) == ref.argmax(1))), 4),
            "max_proba_diff": round(float(np.abs(proba - ref).max()), 4),
            "max_anomaly_diff": round(float(np.abs(anom - ref_an).max()), 4),
            "max_pca_diff": round(float(np.abs(xy - ref_xy).max()), 4),
        }


def openvino_devices() -> dict:
    """Devices OpenVINO can see in this container (for /api/v1/system)."""
    try:
        import openvino as ov
        core = ov.Core()
        out = {"version": ov.__version__, "devices": {}}
        for d in core.available_devices:
            try:
                out["devices"][d] = core.get_property(d, "FULL_DEVICE_NAME")
            except Exception:
                out["devices"][d] = d
        return out
    except Exception as exc:
        return {"version": None, "devices": {}, "error": f"{type(exc).__name__}: {exc}"}
