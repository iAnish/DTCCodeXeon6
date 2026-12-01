"""Detect the Intel platform and the AI instruction sets the stack can use."""
from __future__ import annotations

import os
import platform

AI_FLAGS = ["amx_tile", "amx_bf16", "amx_int8", "amx_fp16", "avx512f", "avx512_bf16",
            "avx512_vnni", "avx512_fp16", "avx_vnni"]


def cpu_info() -> dict:
    model, flags, sockets = "unknown", set(), set()
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as f:
            for line in f:
                if ":" not in line:
                    continue
                key, val = (s.strip() for s in line.split(":", 1))
                if key == "model name" and model == "unknown":
                    model = val
                elif key == "flags" and not flags:
                    flags = set(val.split())
                elif key == "physical id":
                    sockets.add(val)
    except OSError:
        model = platform.processor() or "unknown"
    mem_gb = None
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal"):
                    mem_gb = round(int(line.split()[1]) / 1024 / 1024, 1)
                    break
    except OSError:
        pass
    present = {fl: (fl in flags) for fl in AI_FLAGS}
    amx = present["amx_tile"] and present["amx_bf16"]
    if "Xeon" in model:
        family = "Intel Xeon 6" if amx and ("6" in model.split("Xeon")[-1][:8] or present["amx_fp16"]) else "Intel Xeon"
    elif "Ultra" in model:
        family = "Intel Core Ultra"
    else:
        family = model
    return {
        "model": model, "family": family, "logical_cpus": os.cpu_count(), "sockets": len(sockets) or None,
        "memory_gb": mem_gb, "flags": present, "amx": amx,
        "accelerators": [n for n, ok in (("AMX", amx), ("AVX-512", present["avx512f"]),
                                         ("AVX-VNNI", present["avx_vnni"])) if ok],
    }
