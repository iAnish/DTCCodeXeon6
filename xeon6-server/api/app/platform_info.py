"""Detect the Intel platform and the AI instruction sets the stack can use."""
from __future__ import annotations

import os
import platform

AI_FLAGS = ["amx_tile", "amx_bf16", "amx_int8", "amx_fp16", "avx512f", "avx512_bf16",
            "avx512_vnni", "avx512_fp16", "avx_vnni"]


def _windows_cpu_name() -> str:
    """CPU brand string from the registry, e.g. 'Intel(R) Core(TM) Ultra 7 155H'."""
    if os.name != "nt":
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
    except OSError:
        return ""


def _windows_memory_gb():
    if os.name != "nt":
        return None
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return round(st.ullTotalPhys / 1024 ** 3, 1)
    except Exception:  # noqa: BLE001 - informational only
        pass
    return None


def _windows_cpu_flags(model: str) -> set:
    """Windows has no /proc/cpuinfo: use NumPy's runtime CPU dispatch table for the AVX-512 family."""
    flags = set()
    try:
        try:
            from numpy._core._multiarray_umath import __cpu_features__ as feats
        except ImportError:
            from numpy.core._multiarray_umath import __cpu_features__ as feats
        for np_key, flag in (("AVX512F", "avx512f"), ("AVX512BF16", "avx512_bf16"),
                             ("AVX512VNNI", "avx512_vnni"), ("AVX512FP16", "avx512_fp16")):
            if feats.get(np_key):
                flags.add(flag)
    except Exception:  # noqa: BLE001
        pass
    # NumPy does not report AVX-VNNI; every Intel Core Ultra processor implements it.
    if "Ultra" in model:
        flags.add("avx_vnni")
    return flags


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
        model = _windows_cpu_name() or platform.processor() or "unknown"
    mem_gb = None
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal"):
                    mem_gb = round(int(line.split()[1]) / 1024 / 1024, 1)
                    break
    except OSError:
        mem_gb = _windows_memory_gb()
    if not flags and os.name == "nt":
        # Windows has no /proc/cpuinfo. Ask OpenVINO's CPU plugin which ISA it can use instead.
        flags = _windows_cpu_flags(model)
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
