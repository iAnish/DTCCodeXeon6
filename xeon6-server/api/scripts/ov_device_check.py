#!/usr/bin/env python3
"""
Which OpenVINO devices can this container use?  Runs a small MatMul on each one.

    docker compose exec api python scripts/ov_device_check.py
"""
import time

import os
import sys

import numpy as np
import openvino as ov

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # /app

from app.ov_ml import _opset

ops = _opset()
core = ov.Core()
print(f"OpenVINO {ov.__version__}")
print("available devices:", core.available_devices or "none")
x = ops.parameter([64, 256], np.float32, name="x")
model = ov.Model([ops.matmul(x, ops.constant(np.random.rand(256, 256).astype(np.float32)), False, False)], [x], "probe")
data = np.random.rand(64, 256).astype(np.float32)
for dev in core.available_devices:
    try:
        name = core.get_property(dev, "FULL_DEVICE_NAME")
        t0 = time.perf_counter()
        compiled = core.compile_model(model, dev)
        t1 = time.perf_counter()
        compiled(data)
        t2 = time.perf_counter()
        print(f"  {dev:<6} OK   {name}  (compile {1000 * (t1 - t0):.0f} ms, first inference {1000 * (t2 - t1):.1f} ms)")
    except Exception as exc:
        print(f"  {dev:<6} FAIL {type(exc).__name__}: {str(exc)[:200]}")
for dev in ("NPU", "GPU"):
    if dev not in core.available_devices:
        print(f"  {dev:<6} not visible – see the troubleshooting table in coreultra-aipc/README.md")
