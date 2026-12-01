#!/usr/bin/env python3
"""
Is Intel(R) Extension for Scikit-learn (scikit-learn-intelex, oneDAL) really active?

    docker compose exec api python scripts/check_sklearnex.py              # report
    docker compose exec api python scripts/check_sklearnex.py --compare    # + oneDAL vs stock timings
    python scripts/check_sklearnex.py --strict                             # exit 1 if not patched (used by the Dockerfile)

It prints the Python and package versions, patches scikit-learn exactly as the API does, and
shows which module each estimator the API uses now comes from (sklearnex/daal4py = oneDAL).
"""
from __future__ import annotations

import argparse
import importlib.metadata as md
import platform
import sys
import time
import traceback

ap = argparse.ArgumentParser()
ap.add_argument("--strict", action="store_true", help="exit with status 1 unless all estimators run on oneDAL")
ap.add_argument("--compare", action="store_true", help="time training on stock scikit-learn vs oneDAL")
ap.add_argument("--samples", type=int, default=50_000, help="rows for --compare (default 50000)")
args = ap.parse_args()


def ver(pkg: str) -> str:
    try:
        return md.version(pkg)
    except md.PackageNotFoundError:
        return "not installed"


print(f"Python {platform.python_version()} ({sys.executable})")
for pkg in ("scikit-learn-intelex", "daal", "scikit-learn", "numpy", "packaging", "setuptools"):
    print(f"  {pkg:<22} {ver(pkg)}")

# Stock classes, imported BEFORE patching, for --compare
if args.compare:
    import numpy as np
    from sklearn.cluster import KMeans as StockKMeans
    from sklearn.ensemble import RandomForestClassifier as StockRF

try:
    from sklearnex import patch_sklearn

    patch_sklearn()
except Exception as exc:  # noqa: BLE001
    print(f"\n✗ Intel Extension for Scikit-learn could not be enabled: {type(exc).__name__}: {exc}")
    traceback.print_exc()
    if "distutils" in str(exc) or "packaging" in str(exc):
        print("\nFix: Python 3.12+ removed distutils. Install packaging and setuptools:\n"
              "     pip install -U packaging setuptools scikit-learn-intelex\n"
              "     (Docker: docker compose build --no-cache api && docker compose up -d api)")
    sys.exit(1)

from sklearn.cluster import KMeans  # noqa: E402
from sklearn.decomposition import PCA  # noqa: E402
from sklearn.ensemble import RandomForestClassifier  # noqa: E402
from sklearn.linear_model import LinearRegression  # noqa: E402

print("\nEstimators used by the Fleet Insight API after patch_sklearn():")
patched = 0
for est in (RandomForestClassifier, KMeans, PCA, LinearRegression):
    on_onedal = est.__module__.startswith(("sklearnex", "daal4py", "onedal"))
    patched += on_onedal
    print(f"  {'✓' if on_onedal else '✗'} {est.__name__:<24} {est.__module__}")
ok = patched == 4
print(f"\n{'✓' if ok else '✗'} {patched}/4 estimators run on oneDAL (Intel Extension for Scikit-learn)")

if args.compare:
    from sklearn.datasets import make_classification

    X, y = make_classification(n_samples=args.samples, n_features=25, n_informative=12, n_classes=7,
                               random_state=0)
    X = X.astype(np.float32)

    def timed(fn):
        t0 = time.perf_counter()
        fn()
        return time.perf_counter() - t0

    print(f"\nTraining time on {args.samples:,} x 25 (lower is better):")
    for name, stock, fast in (
        ("RandomForestClassifier(150 trees)",
         lambda: StockRF(n_estimators=150, max_depth=14, n_jobs=-1, random_state=0).fit(X, y),
         lambda: RandomForestClassifier(n_estimators=150, max_depth=14, n_jobs=-1, random_state=0).fit(X, y)),
        ("KMeans(k=8)",
         lambda: StockKMeans(n_clusters=8, n_init=3, random_state=0).fit(X),
         lambda: KMeans(n_clusters=8, n_init=3, random_state=0).fit(X)),
    ):
        ts, tf = timed(stock), timed(fast)
        print(f"  {name:<34} stock {ts:7.2f} s | oneDAL {tf:7.2f} s | speed-up x{ts / tf:5.1f}")

if args.strict and not ok:
    sys.exit(1)
