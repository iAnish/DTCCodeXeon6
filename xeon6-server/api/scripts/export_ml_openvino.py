#!/usr/bin/env python3
"""
Export the classical-ML pipeline (StandardScaler + RandomForest + KMeans + PCA) to
OpenVINO IR, check it against scikit-learn on every device, and benchmark it.

The API does this conversion in memory at start-up. This script writes the IR to
disk so you can inspect it (Netron), benchmark it with OpenVINO's benchmark_app,
or ship it to another machine.

    docker compose exec api python scripts/export_ml_openvino.py            # uses /data/models
    docker compose exec api python scripts/export_ml_openvino.py --variant arithmetic
Output: /data/openvino/fleet_classical_ml.xml + .bin
"""
import argparse
import os
import sys
import time

import numpy as np
import openvino as ov

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # /app

from app import analytics
from app.config import settings
from app.ov_ml import OpenVINOScorer

ap = argparse.ArgumentParser()
ap.add_argument("--out", default=os.path.join(settings.data_dir, "openvino"))
ap.add_argument("--variant", choices=["logical", "arithmetic"], default="logical")
ap.add_argument("--batch", type=int, default=settings.ov_batch)
ap.add_argument("--iterations", type=int, default=200)
args = ap.parse_args()

models = analytics.FleetModels(os.path.join(settings.data_dir, "models"))
models.load_or_train()                       # trains on the CPU (oneDAL) if no saved models
parts = (models.scaler, models.clf, models.kmeans, models.pca, models.anomaly_scale)

core = ov.Core()
X, _ = analytics.synthetic_dataset(n_per_class=100, seed=321)
print(f"Forest: {models.clf.n_estimators} trees, max_depth {models.clf.max_depth}; {X.shape[1]} features")
for dev in core.available_devices:
    try:
        sc = OpenVINOScorer(*parts, batch=args.batch, devices=[dev])
        par = sc.parity(X, *parts)
        xb = X[:args.batch].astype(np.float32)
        t0 = time.perf_counter()
        for _ in range(args.iterations):
            sc.run(xb)
        ms = (time.perf_counter() - t0) * 1000 / args.iterations
        print(f"{dev:<5} {sc.variant:<10} compile {sc.compile_ms:>7.0f} ms | batch of {args.batch}: {ms:6.2f} ms "
              f"| agreement {par['class_agreement']:.2%}, max proba diff {par['max_proba_diff']}")
    except Exception as exc:
        print(f"{dev:<5} FAIL {str(exc)[:200]}")

scorer = OpenVINOScorer(*parts, batch=args.batch, devices=["CPU"])
model = scorer.build_model(args.variant)
os.makedirs(args.out, exist_ok=True)
xml = os.path.join(args.out, "fleet_classical_ml.xml")
ov.save_model(model, xml, compress_to_fp16=False)
g = scorer.graph
print(f"\nSaved {xml} (+ .bin): forest as GEMM T={g['T']} N={g['N']} L={g['L']} classes={g['K']}")
print("Inputs : features [batch, 25] float32 (raw, unscaled; feature order = app.analytics.FEATURES)")
print("Outputs: failure_mode_proba [batch, 7], anomaly [batch], pca_xy [batch, 2]")
print(f"Benchmark: benchmark_app -m {xml} -d NPU -hint latency")
