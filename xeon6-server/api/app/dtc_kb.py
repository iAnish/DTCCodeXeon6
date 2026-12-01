"""
DTC lookup: generic SAE J2012 definitions for common codes, plus a structural
decoder so that any well-formed code gets at least a system/subsystem description.

Manufacturer-specific codes (second character 1 or 3) vary by OEM: add them to
data/dtc_codes.json or to the knowledge base for retrieval.
"""
from __future__ import annotations

import json
import os
import re

_DATA = os.path.join(os.path.dirname(__file__), "data", "dtc_codes.json")
with open(_DATA, encoding="utf-8") as f:
    CODES: dict[str, dict] = json.load(f)

_SYSTEM = {"P": "Powertrain", "B": "Body", "C": "Chassis", "U": "Network / communication"}
_P_SUBSYSTEM = {
    "0": "Fuel/air metering and auxiliary emission controls",
    "1": "Fuel and air metering",
    "2": "Fuel and air metering (injector circuit)",
    "3": "Ignition system or misfire",
    "4": "Auxiliary emission controls",
    "5": "Vehicle speed, idle control and auxiliary inputs",
    "6": "Computer and output circuits",
    "7": "Transmission",
    "8": "Transmission",
    "9": "Transmission",
    "A": "Hybrid propulsion",
    "B": "Hybrid propulsion",
    "C": "Hybrid propulsion",
}
CODE_RE = re.compile(r"^[PBCU][0-3][0-9A-F]{3}$")

# Categories used by the ML features (see analytics.py).
CATEGORY_GROUPS = {
    "misfire": {"misfire"},
    "lean": {"lean"},
    "rich": {"rich"},
    "cooling": {"cooling"},
    "charging": {"charging", "hv_battery"},
    "catalyst": {"catalyst", "emissions", "dpf"},
    "sensor": {"o2_sensor", "air_metering", "sensor"},
    "network": {"network", "module"},
}


def describe(code: str) -> dict:
    code = (code or "").strip().upper()
    info = CODES.get(code)
    generic = code[1:2] in ("0", "2") if len(code) == 5 else None
    if info:
        return {"code": code, **info, "known": True, "generic": generic,
                "system": _SYSTEM.get(code[0], "Unknown")}
    if not CODE_RE.match(code):
        return {"code": code, "description": "Not a valid OBD-II code", "category": "unknown",
                "severity": 1, "known": False, "generic": None, "system": "Unknown"}
    system = _SYSTEM.get(code[0], "Unknown")
    sub = _P_SUBSYSTEM.get(code[2], "") if code[0] == "P" else ""
    kind = "generic (SAE)" if generic else "manufacturer-specific"
    category = "misfire" if code.startswith("P03") and code[2] == "3" else (
        "network" if code[0] == "U" else "unknown")
    return {"code": code,
            "description": f"{system} {kind} code" + (f" – {sub}" if sub else ""),
            "category": category, "severity": 2 if code[0] in "PU" else 1,
            "known": False, "generic": generic, "system": system}


def group_of(code: str) -> str | None:
    cat = describe(code)["category"]
    for group, cats in CATEGORY_GROUPS.items():
        if cat in cats:
            return group
    return None
