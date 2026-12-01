"""
SQLite storage (WAL mode) for vehicles, readings, DTCs, ML scores, LLM diagnoses
and work orders.

SQLite keeps the demo to two containers and one volume. Every query goes
through `Database`, so swapping in PostgreSQL later only touches this file.
Calls are synchronous; the async web layer runs them in a thread pool.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Any, Iterable

# Canonical PID keys sent by the Android app (and the simulator). Each one is a
# real column so the dashboard can chart it and the analytics can aggregate it.
PID_COLUMNS: dict[str, str] = {
    "rpm": "Engine RPM (01 0C)",
    "speed_kmh": "Vehicle speed, km/h (01 0D)",
    "coolant_c": "Engine coolant temperature, °C (01 05)",
    "intake_air_c": "Intake air temperature, °C (01 0F)",
    "maf_gps": "Mass air flow, g/s (01 10)",
    "map_kpa": "Intake manifold pressure, kPa (01 0B)",
    "throttle_pct": "Throttle position, % (01 11)",
    "engine_load_pct": "Calculated engine load, % (01 04)",
    "stft_b1_pct": "Short-term fuel trim bank 1, % (01 06)",
    "ltft_b1_pct": "Long-term fuel trim bank 1, % (01 07)",
    "stft_b2_pct": "Short-term fuel trim bank 2, % (01 08)",
    "ltft_b2_pct": "Long-term fuel trim bank 2, % (01 09)",
    "timing_adv_deg": "Timing advance, ° before TDC (01 0E)",
    "fuel_level_pct": "Fuel level, % (01 2F)",
    "module_voltage_v": "Control module voltage, V (01 42)",
    "runtime_s": "Run time since engine start, s (01 1F)",
    "dist_mil_km": "Distance with MIL on, km (01 21)",
    "dist_since_clear_km": "Distance since codes cleared, km (01 31)",
    "baro_kpa": "Barometric pressure, kPa (01 33)",
    "ambient_c": "Ambient air temperature, °C (01 46)",
    "oil_temp_c": "Engine oil temperature, °C (01 5C)",
}

SCHEMA = f"""
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS vehicles (
    vin TEXT PRIMARY KEY,
    name TEXT,
    make TEXT, model TEXT, year INTEGER,
    vehicle_type TEXT DEFAULT 'car',
    fuel TEXT,
    device_id TEXT,
    app_version TEXT,
    protocol TEXT,
    first_seen INTEGER,
    last_seen INTEGER,
    last_ingest INTEGER,
    mil_on INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT,
    vin TEXT NOT NULL,
    ts INTEGER NOT NULL,
    received_at INTEGER NOT NULL,
    mil_on INTEGER,
    dtc_count INTEGER,
    {", ".join(f"{c} REAL" for c in PID_COLUMNS)},
    extra TEXT,
    UNIQUE (vin, client_id)
);
CREATE INDEX IF NOT EXISTS idx_readings_vin_ts ON readings (vin, ts);

CREATE TABLE IF NOT EXISTS dtcs (
    vin TEXT NOT NULL,
    code TEXT NOT NULL,
    kind TEXT NOT NULL,              -- stored | pending | permanent
    first_seen INTEGER, last_seen INTEGER,
    active INTEGER DEFAULT 1,
    occurrences INTEGER DEFAULT 1,
    PRIMARY KEY (vin, code, kind)
);

CREATE TABLE IF NOT EXISTS freeze_frames (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vin TEXT NOT NULL, ts INTEGER NOT NULL,
    dtc TEXT, data TEXT
);
CREATE INDEX IF NOT EXISTS idx_ff_vin ON freeze_frames (vin, ts);

CREATE TABLE IF NOT EXISTS scores (
    vin TEXT PRIMARY KEY,
    ts INTEGER,
    risk REAL, health REAL, level TEXT,
    failure_mode TEXT, mode_probs TEXT,
    anomaly REAL, rul_days REAL, rul_component TEXT,
    pca_x REAL, pca_y REAL,
    features TEXT, n_readings INTEGER
);

CREATE TABLE IF NOT EXISTS score_history (
    vin TEXT, ts INTEGER, risk REAL, level TEXT, failure_mode TEXT
);
CREATE INDEX IF NOT EXISTS idx_sh_vin ON score_history (vin, ts);

CREATE TABLE IF NOT EXISTS diagnoses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vin TEXT NOT NULL, ts INTEGER NOT NULL,
    status TEXT,                     -- queued | running | done | error
    trigger TEXT,                    -- manual | auto
    source TEXT,                     -- llm | rules
    model TEXT, latency_ms INTEGER,
    urgency TEXT, summary TEXT,
    result TEXT, evidence TEXT, error TEXT,
    dtc_signature TEXT
);
CREATE INDEX IF NOT EXISTS idx_diag_vin ON diagnoses (vin, ts);

CREATE TABLE IF NOT EXISTS work_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vin TEXT NOT NULL, created INTEGER, updated INTEGER,
    status TEXT DEFAULT 'draft',     -- draft | approved | in_progress | done | cancelled
    priority TEXT, title TEXT, details TEXT,
    diagnosis_id INTEGER, assignee TEXT, resolution TEXT
);
"""


def now_ms() -> int:
    return int(time.time() * 1000)


class Database:
    """Thread-safe wrapper: one connection per thread, WAL for concurrent reads."""

    def __init__(self, path: str):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path = path
        self._local = threading.local()
        self._write_lock = threading.Lock()
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return conn

    # --- generic helpers ------------------------------------------------------
    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        cur = self._conn().execute(sql, tuple(params))
        return [dict(r) for r in cur.fetchall()]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        with self._write_lock:
            conn = self._conn()
            cur = conn.execute(sql, tuple(params))
            conn.commit()
            return cur.lastrowid

    # --- ingest ---------------------------------------------------------------
    def upsert_vehicle(self, v: dict, ts: int) -> None:
        with self._write_lock:
            conn = self._conn()
            conn.execute(
                """INSERT INTO vehicles (vin, name, make, model, year, vehicle_type, fuel, device_id,
                                         app_version, protocol, first_seen, last_seen, last_ingest)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(vin) DO UPDATE SET
                     name=COALESCE(excluded.name, vehicles.name),
                     make=COALESCE(excluded.make, vehicles.make),
                     model=COALESCE(excluded.model, vehicles.model),
                     year=COALESCE(excluded.year, vehicles.year),
                     vehicle_type=COALESCE(excluded.vehicle_type, vehicles.vehicle_type),
                     fuel=COALESCE(excluded.fuel, vehicles.fuel),
                     device_id=COALESCE(excluded.device_id, vehicles.device_id),
                     app_version=COALESCE(excluded.app_version, vehicles.app_version),
                     protocol=COALESCE(excluded.protocol, vehicles.protocol),
                     last_seen=MAX(COALESCE(vehicles.last_seen,0), excluded.last_seen),
                     last_ingest=excluded.last_ingest""",
                (v["vin"], v.get("name"), v.get("make"), v.get("model"), v.get("year"),
                 v.get("vehicle_type"), v.get("fuel"), v.get("device_id"), v.get("app_version"),
                 v.get("protocol"), ts, ts, now_ms()),
            )
            conn.commit()

    def insert_readings(self, vin: str, records: list[dict]) -> int:
        """Insert readings; duplicates (same client_id) from app retries are ignored."""
        cols = ["client_id", "vin", "ts", "received_at", "mil_on", "dtc_count", *PID_COLUMNS, "extra"]
        sql = (f"INSERT OR IGNORE INTO readings ({', '.join(cols)}) "
               f"VALUES ({', '.join('?' for _ in cols)})")
        received = now_ms()
        rows = []
        for r in records:
            pids = r.get("pids") or {}
            known = {k: pids.get(k) for k in PID_COLUMNS}
            extra = {k: v for k, v in pids.items() if k not in PID_COLUMNS}
            rows.append((
                r.get("id"), vin, int(r["ts"]), received,
                None if r.get("mil_on") is None else int(bool(r.get("mil_on"))),
                r.get("dtc_count"),
                *[None if known[k] is None else float(known[k]) for k in PID_COLUMNS],
                json.dumps(extra) if extra else None,
            ))
        with self._write_lock:
            conn = self._conn()
            before = conn.total_changes
            conn.executemany(sql, rows)
            conn.commit()
            return conn.total_changes - before

    def update_dtcs(self, vin: str, ts: int, dtcs: dict[str, list[str]]) -> list[dict]:
        """Mark the reported codes active and clear codes no longer reported.

        Returns the codes that are new for this vehicle (for live alerts).
        """
        new_codes = []
        with self._write_lock:
            conn = self._conn()
            for kind in ("stored", "pending", "permanent"):
                if kind not in dtcs:
                    continue  # the app didn't read this mode this time
                codes = {c.strip().upper() for c in dtcs.get(kind) or [] if c}
                existing = {r["code"]: r for r in map(dict, conn.execute(
                    "SELECT code, active FROM dtcs WHERE vin=? AND kind=?", (vin, kind)))}
                for code in codes:
                    if code in existing:
                        conn.execute(
                            """UPDATE dtcs SET last_seen=?, active=1,
                               occurrences=occurrences + (CASE WHEN active=0 THEN 1 ELSE 0 END)
                               WHERE vin=? AND code=? AND kind=?""", (ts, vin, code, kind))
                        if not existing[code]["active"]:
                            new_codes.append({"code": code, "kind": kind})
                    else:
                        conn.execute(
                            "INSERT INTO dtcs (vin, code, kind, first_seen, last_seen) VALUES (?,?,?,?,?)",
                            (vin, code, kind, ts, ts))
                        new_codes.append({"code": code, "kind": kind})
                for code, row in existing.items():
                    if code not in codes and row["active"]:
                        conn.execute("UPDATE dtcs SET active=0 WHERE vin=? AND code=? AND kind=?",
                                     (vin, code, kind))
            conn.commit()
        return new_codes

    def insert_freeze_frame(self, vin: str, ts: int, ff: dict) -> None:
        last = self.one("SELECT dtc, data FROM freeze_frames WHERE vin=? ORDER BY ts DESC LIMIT 1", (vin,))
        data = json.dumps(ff.get("pids") or {}, sort_keys=True)
        if last and last["dtc"] == ff.get("dtc") and last["data"] == data:
            return  # the ECU keeps one freeze frame; only store it when it changes
        self.execute("INSERT INTO freeze_frames (vin, ts, dtc, data) VALUES (?,?,?,?)",
                     (vin, ts, ff.get("dtc"), data))

    def set_mil(self, vin: str, mil_on: bool | None) -> None:
        if mil_on is not None:
            self.execute("UPDATE vehicles SET mil_on=? WHERE vin=?", (int(bool(mil_on)), vin))

    # --- reads used by analytics and the API ------------------------------------
    def readings_since(self, vin: str, since_ms: int, limit: int = 5000) -> list[dict]:
        return self.query(
            "SELECT * FROM readings WHERE vin=? AND ts>=? ORDER BY ts ASC LIMIT ?",
            (vin, since_ms, limit))

    def active_dtcs(self, vin: str) -> list[dict]:
        return self.query("SELECT * FROM dtcs WHERE vin=? AND active=1 ORDER BY kind, code", (vin,))

    def purge_old(self, retention_days: int) -> None:
        cutoff = now_ms() - retention_days * 86_400_000
        self.execute("DELETE FROM readings WHERE ts < ?", (cutoff,))
        self.execute("DELETE FROM score_history WHERE ts < ?", (cutoff,))
