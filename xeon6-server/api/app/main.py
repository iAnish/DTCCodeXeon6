"""
Fleet Insight API – runs on Intel Xeon 6 (or Intel Core Ultra).

Receives OBD-II data from the Android app, scores the fleet with oneDAL
(Intel® Extension for Scikit-learn), asks Gemma 2 9B Instruct (vLLM CPU with
oneDNN + AMX) for grounded diagnoses, and serves REST + Server-Sent Events to
the dashboard. Endpoint reference: README.md and GET /api/v1.

Built on Starlette (the ASGI toolkit FastAPI is built on) + Pydantic.
"""
from __future__ import annotations

# analytics must be imported first: it calls patch_sklearn() before any
# scikit-learn estimator is imported anywhere else.
from . import analytics  # noqa: I001

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from . import diagnosis, dtc_kb, llm, platform_info
from .config import TALK, settings
from .db import PID_COLUMNS, Database, now_ms
from .events import broker
from .worker import Worker

VERSION = "1.0.0"
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("api")

db = Database(settings.resolved_db_path())
models = analytics.FleetModels(os.path.join(settings.data_dir, "models"))
kb = diagnosis.KnowledgeBase(settings.knowledge_dir)
worker: Worker | None = None
_llm_cache: dict[str, Any] = {"t": 0, "v": None}
_ov_cache: dict[str, Any] = {}


def openvino_info() -> dict:
    """OpenVINO devices visible to the API container (cached: creating a Core is slow)."""
    if "v" not in _ov_cache:
        from .ov_ml import openvino_devices
        _ov_cache["v"] = openvino_devices()
    return _ov_cache["v"]


# ----------------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------------
class J(JSONResponse):
    def render(self, content: Any) -> bytes:
        return json.dumps(content, default=str, separators=(",", ":")).encode()


def err(status: int, msg: str, **extra) -> J:
    return J({"error": msg, **extra}, status_code=status)


def check_read(request: Request) -> J | None:
    if not settings.read_api_key:
        return None
    key = request.headers.get("x-api-key") or request.query_params.get("token")
    return None if key == settings.read_api_key else err(401, "missing or invalid API key")


def check_ingest(request: Request) -> J | None:
    if not settings.ingest_api_key:
        return None
    return None if request.headers.get("x-api-key") == settings.ingest_api_key else err(401, "invalid API key")


def _int(request: Request, name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(request.query_params.get(name, default))))
    except ValueError:
        return default


def decode_score(s: dict | None) -> dict | None:
    if not s:
        return None
    s = dict(s)
    for k in ("mode_probs", "features"):
        if s.get(k):
            s[k] = json.loads(s[k])
    s["failure_mode_label"] = analytics.MODE_LABELS.get(s.get("failure_mode"), s.get("failure_mode"))
    return s


def decode_diag(d: dict | None, with_evidence: bool = False) -> dict | None:
    if not d:
        return None
    d = dict(d)
    d["result"] = json.loads(d["result"]) if d.get("result") else None
    if with_evidence and d.get("evidence"):
        d["evidence"] = json.loads(d["evidence"])
    else:
        d.pop("evidence", None)
    return d


async def run(fn, *a, **kw):
    return await asyncio.to_thread(fn, *a, **kw)


# ----------------------------------------------------------------------------------
# Ingest models (the contract with the Android app)
# ----------------------------------------------------------------------------------
class VehicleIn(BaseModel):
    vin: str = Field(min_length=3, max_length=32)
    name: str | None = None
    make: str | None = None
    model: str | None = None
    year: int | None = None
    vehicle_type: str | None = None   # car | van | truck | bus | cab | ...
    fuel: str | None = None
    protocol: str | None = None       # ELM327 protocol description, e.g. "ISO 15765-4 (CAN 11/500)"

    @field_validator("vin")
    @classmethod
    def clean_vin(cls, v: str) -> str:
        return v.strip().upper()


class FreezeFrameIn(BaseModel):
    dtc: str | None = None
    pids: dict[str, float | None] = {}


class RecordIn(BaseModel):
    id: str | None = None              # client UUID, makes retries idempotent
    ts: int                            # epoch milliseconds, captured on the phone
    pids: dict[str, float | None] = {}
    mil_on: bool | None = None
    dtc_count: int | None = None
    dtcs: dict[str, list[str]] | None = None   # {"stored": [...], "pending": [...], "permanent": [...]}
    freeze_frame: FreezeFrameIn | None = None


class IngestIn(BaseModel):
    device_id: str | None = None
    app_version: str | None = None
    vehicle: VehicleIn
    records: list[RecordIn] = Field(max_length=5000)


# ----------------------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------------------
async def index(request: Request):
    return J({"service": "fleet-insight-api", "version": VERSION, "talk": TALK, "endpoints": [
        "GET  /api/v1/health", "GET  /api/v1/system", "POST /api/v1/ingest",
        "GET  /api/v1/fleet/summary", "GET  /api/v1/fleet/map", "GET  /api/v1/vehicles",
        "GET  /api/v1/vehicles/{vin}", "GET  /api/v1/vehicles/{vin}/readings?minutes=60",
        "GET  /api/v1/vehicles/{vin}/dtcs", "GET  /api/v1/vehicles/{vin}/freeze-frames",
        "GET  /api/v1/vehicles/{vin}/risk-history", "GET  /api/v1/vehicles/{vin}/diagnoses",
        "POST /api/v1/vehicles/{vin}/diagnose", "GET  /api/v1/diagnoses", "GET  /api/v1/diagnoses/{id}",
        "GET  /api/v1/alerts", "GET  /api/v1/work-orders", "POST /api/v1/work-orders",
        "PATCH /api/v1/work-orders/{id}", "GET  /api/v1/dtc/{code}", "GET  /api/v1/pids",
        "POST /api/v1/ml/retrain", "POST /api/v1/knowledge/reload", "GET  /api/v1/stream (SSE)"]})


async def health(request: Request):
    return J({"status": "ok", "time": now_ms(), "profile": settings.server_profile, "version": VERSION})


async def llm_status_cached() -> dict:
    if time.time() - _llm_cache["t"] > 15 or _llm_cache["v"] is None:
        _llm_cache["v"] = await run(llm.status)
        _llm_cache["t"] = time.time()
    return _llm_cache["v"]


async def system(request: Request):
    if (e := check_read(request)):
        return e
    return J({
        "server": {"name": settings.server_name, "profile": settings.server_profile, "version": VERSION},
        "talk": TALK,
        "cpu": platform_info.cpu_info(),
        "onedal": {**analytics.ONEDAL, "model_stats": models.stats},
        "llm": {**(await llm_status_cached()), "device": settings.llm_device},
        "ml_backend": {"backend": models.stats.get("backend"), "device": models.stats.get("device"),
                       "requested": settings.ml_backend, "openvino": models.stats.get("openvino")},
        "openvino": await run(openvino_info) if settings.ml_backend == "openvino" else None,
        "knowledge_chunks": len(kb.chunks),
        "settings": {"feature_window_min": settings.feature_window_min,
                     "score_interval_s": settings.score_interval_s,
                     "auto_diagnose": settings.auto_diagnose,
                     "auto_diagnose_levels": sorted(settings.auto_levels()),
                     "ingest_auth": bool(settings.ingest_api_key)},
        "sse_subscribers": broker.subscribers,
        "queue": worker.queue.qsize() if worker else 0,
    })


async def ingest(request: Request):
    if (e := check_ingest(request)):
        return e
    try:
        payload = IngestIn.model_validate(await request.json())
    except ValidationError as exc:
        return err(422, "invalid payload", details=json.loads(exc.json()))
    except json.JSONDecodeError:
        return err(400, "body must be JSON")

    v = payload.vehicle.model_dump()
    v.update(device_id=payload.device_id, app_version=payload.app_version)
    records = sorted([r.model_dump() for r in payload.records], key=lambda r: r["ts"])
    if not records:
        await run(db.upsert_vehicle, v, now_ms())
        return J({"accepted": 0, "vin": v["vin"]})

    vin = v["vin"]
    await run(db.upsert_vehicle, v, records[-1]["ts"])
    inserted = await run(db.insert_readings, vin, records)
    new_codes = []
    for r in records:
        if r.get("dtcs") is not None:
            new_codes += await run(db.update_dtcs, vin, r["ts"], r["dtcs"])
        if r.get("freeze_frame") and (r["freeze_frame"].get("dtc") or r["freeze_frame"].get("pids")):
            await run(db.insert_freeze_frame, vin, r["ts"], r["freeze_frame"])
    latest = records[-1]
    await run(db.set_mil, vin, latest.get("mil_on"))

    if worker:
        worker.mark_dirty(vin)
    broker.publish("reading", {"vin": vin, "name": v.get("name"), "t": latest["ts"],
                               "pids": latest.get("pids") or {}, "mil_on": latest.get("mil_on"),
                               "count": inserted})
    for c in new_codes:
        broker.publish("dtc", {"vin": vin, "name": v.get("name"), **c, **dtc_kb.describe(c["code"])})

    score = decode_score(await run(db.one, "SELECT * FROM scores WHERE vin=?", (vin,)))
    return J({"accepted": inserted, "duplicates": len(records) - inserted, "vin": vin,
              "server_time": now_ms(), "profile": settings.server_profile,
              "score": score and {k: score[k] for k in ("risk", "health", "level", "failure_mode",
                                                         "failure_mode_label", "rul_days")}})


VEHICLE_LIST_SQL = """
SELECT v.*, s.risk, s.health, s.level, s.failure_mode, s.anomaly, s.rul_days, s.rul_component, s.ts AS scored_at,
       (SELECT COUNT(DISTINCT code) FROM dtcs d WHERE d.vin=v.vin AND d.active=1) AS active_dtcs,
       (SELECT GROUP_CONCAT(DISTINCT code) FROM dtcs d WHERE d.vin=v.vin AND d.active=1) AS dtc_codes,
       (SELECT summary FROM diagnoses g WHERE g.vin=v.vin AND g.status='done' ORDER BY g.ts DESC LIMIT 1) AS last_diagnosis,
       (SELECT urgency FROM diagnoses g WHERE g.vin=v.vin AND g.status='done' ORDER BY g.ts DESC LIMIT 1) AS last_urgency
FROM vehicles v LEFT JOIN scores s ON s.vin = v.vin
"""


def _vehicle_rows() -> list[dict]:
    rows = db.query(VEHICLE_LIST_SQL)
    latest = {r["vin"]: r for r in db.query(
        "SELECT r.* FROM readings r JOIN (SELECT vin, MAX(ts) AS mts FROM readings GROUP BY vin) m "
        "ON r.vin=m.vin AND r.ts=m.mts")}
    cutoff = now_ms() - settings.online_timeout_s * 1000
    for r in rows:
        lr = latest.get(r["vin"]) or {}
        r["online"] = bool(r.get("last_seen") and r["last_seen"] >= cutoff)
        r["live"] = {k: lr.get(k) for k in ("rpm", "speed_kmh", "coolant_c", "module_voltage_v",
                                             "ltft_b1_pct", "fuel_level_pct") if lr.get(k) is not None}
        r["failure_mode_label"] = analytics.MODE_LABELS.get(r.get("failure_mode"), r.get("failure_mode"))
        r["dtc_codes"] = r["dtc_codes"].split(",") if r.get("dtc_codes") else []
        r["level"] = r.get("level") or "unknown"
    return rows


LEVEL_ORDER = {"critical": 0, "warning": 1, "watch": 2, "ok": 3, "unknown": 4}


async def vehicles(request: Request):
    if (e := check_read(request)):
        return e
    rows = await run(_vehicle_rows)
    q = (request.query_params.get("q") or "").strip().lower()
    lvl = request.query_params.get("level")
    vtype = request.query_params.get("type")
    if q:
        rows = [r for r in rows if q in (r["vin"] or "").lower() or q in (r.get("name") or "").lower()
                or any(q in c.lower() for c in r["dtc_codes"])]
    if lvl:
        rows = [r for r in rows if r["level"] in lvl.split(",")]
    if vtype:
        rows = [r for r in rows if (r.get("vehicle_type") or "") in vtype.split(",")]
    rows.sort(key=lambda r: (LEVEL_ORDER.get(r["level"], 9), -(r.get("risk") or 0)))
    return J({"count": len(rows), "vehicles": rows})


async def fleet_summary(request: Request):
    if (e := check_read(request)):
        return e
    rows = await run(_vehicle_rows)
    levels = {k: 0 for k in LEVEL_ORDER}
    types: dict[str, int] = {}
    modes: dict[str, int] = {}
    for r in rows:
        levels[r["level"]] = levels.get(r["level"], 0) + 1
        types[r.get("vehicle_type") or "unknown"] = types.get(r.get("vehicle_type") or "unknown", 0) + 1
        if r.get("failure_mode") and r["failure_mode"] != "healthy" and r["level"] != "ok":
            modes[r["failure_mode_label"]] = modes.get(r["failure_mode_label"], 0) + 1
    top_codes = await run(db.query, "SELECT code, COUNT(DISTINCT vin) AS vehicles FROM dtcs WHERE active=1 "
                                    "GROUP BY code ORDER BY vehicles DESC LIMIT 10")
    for c in top_codes:
        c["description"] = dtc_kb.describe(c["code"])["description"]
    day = now_ms() - 86_400_000
    diag_24h = await run(db.one, "SELECT COUNT(*) AS n, AVG(latency_ms) AS avg_ms, "
                                 "SUM(CASE WHEN source='llm' THEN 1 ELSE 0 END) AS llm "
                                 "FROM diagnoses WHERE status='done' AND ts>=?", (day,))
    readings_24h = await run(db.one, "SELECT COUNT(*) AS n FROM readings WHERE received_at>=?", (day,))
    open_wo = await run(db.one, "SELECT COUNT(*) AS n FROM work_orders WHERE status NOT IN ('done','cancelled')")
    healths = [r["health"] for r in rows if r.get("health") is not None]
    return J({
        "vehicles": len(rows),
        "online": sum(1 for r in rows if r["online"]),
        "levels": levels,
        "types": types,
        "failure_modes": dict(sorted(modes.items(), key=lambda kv: -kv[1])),
        "avg_health": round(sum(healths) / len(healths)) if healths else None,
        "active_dtcs": sum(r["active_dtcs"] or 0 for r in rows),
        "mil_on": sum(1 for r in rows if r.get("mil_on")),
        "top_dtcs": top_codes,
        "diagnoses_24h": diag_24h,
        "readings_24h": readings_24h["n"] if readings_24h else 0,
        "open_work_orders": open_wo["n"] if open_wo else 0,
        "ml_last_batch": models.stats.get("last_batch"),
        "profile": settings.server_profile,
        "server_time": now_ms(),
    })


async def fleet_map(request: Request):
    if (e := check_read(request)):
        return e
    rows = await run(db.query, "SELECT s.vin, v.name, v.vehicle_type, s.pca_x, s.pca_y, s.level, s.risk, "
                               "s.failure_mode FROM scores s JOIN vehicles v ON v.vin=s.vin")
    for r in rows:
        r["failure_mode_label"] = analytics.MODE_LABELS.get(r["failure_mode"], r["failure_mode"])
    return J({"points": rows, "method": "PCA (oneDAL) of the standardised feature vectors"})


async def vehicle_detail(request: Request):
    if (e := check_read(request)):
        return e
    vin = request.path_params["vin"].upper()
    v = await run(db.one, "SELECT * FROM vehicles WHERE vin=?", (vin,))
    if not v:
        return err(404, "unknown vehicle")
    latest = await run(db.one, "SELECT * FROM readings WHERE vin=? ORDER BY ts DESC LIMIT 1", (vin,))
    dtcs = await run(db.query, "SELECT * FROM dtcs WHERE vin=? ORDER BY active DESC, last_seen DESC", (vin,))
    for d in dtcs:
        d.update({k: val for k, val in dtc_kb.describe(d["code"]).items() if k != "code"})
    diag = await run(db.one, "SELECT * FROM diagnoses WHERE vin=? ORDER BY ts DESC LIMIT 1", (vin,))
    ff = await run(db.one, "SELECT * FROM freeze_frames WHERE vin=? ORDER BY ts DESC LIMIT 1", (vin,))
    if ff:
        ff["data"] = json.loads(ff["data"] or "{}")
    v["online"] = bool(v.get("last_seen") and v["last_seen"] >= now_ms() - settings.online_timeout_s * 1000)
    if latest and latest.get("extra"):
        latest["extra"] = json.loads(latest["extra"])
    return J({"vehicle": v, "latest": latest, "score": decode_score(
        await run(db.one, "SELECT * FROM scores WHERE vin=?", (vin,))),
        "dtcs": dtcs, "freeze_frame": ff, "latest_diagnosis": decode_diag(diag),
        "work_orders": await run(db.query, "SELECT * FROM work_orders WHERE vin=? ORDER BY created DESC LIMIT 10", (vin,))})


async def vehicle_readings(request: Request):
    if (e := check_read(request)):
        return e
    vin = request.path_params["vin"].upper()
    minutes = _int(request, "minutes", 60, 1, 60 * 24 * 30)
    limit = _int(request, "limit", 2000, 10, 20000)
    rows = await run(db.query, "SELECT * FROM readings WHERE vin=? AND ts>=? ORDER BY ts DESC LIMIT ?",
                     (vin, now_ms() - minutes * 60_000, limit))
    rows.reverse()
    if len(rows) > 600:  # downsample for charts
        step = len(rows) / 600
        rows = [rows[int(i * step)] for i in range(600)]
    cols = ["ts", "mil_on", *PID_COLUMNS]
    return J({"vin": vin, "minutes": minutes, "columns": cols, "rows": [[r.get(c) for c in cols] for r in rows]})


async def vehicle_dtcs(request: Request):
    if (e := check_read(request)):
        return e
    vin = request.path_params["vin"].upper()
    rows = await run(db.query, "SELECT * FROM dtcs WHERE vin=? ORDER BY active DESC, last_seen DESC", (vin,))
    for d in rows:
        d.update({k: val for k, val in dtc_kb.describe(d["code"]).items() if k != "code"})
    return J({"vin": vin, "dtcs": rows})


async def vehicle_freeze_frames(request: Request):
    if (e := check_read(request)):
        return e
    vin = request.path_params["vin"].upper()
    rows = await run(db.query, "SELECT * FROM freeze_frames WHERE vin=? ORDER BY ts DESC LIMIT 20", (vin,))
    for r in rows:
        r["data"] = json.loads(r["data"] or "{}")
    return J({"vin": vin, "freeze_frames": rows})


async def vehicle_risk_history(request: Request):
    if (e := check_read(request)):
        return e
    vin = request.path_params["vin"].upper()
    minutes = _int(request, "minutes", 24 * 60, 5, 60 * 24 * 30)
    rows = await run(db.query, "SELECT ts, risk, level, failure_mode FROM score_history WHERE vin=? AND ts>=? "
                               "ORDER BY ts", (vin, now_ms() - minutes * 60_000))
    return J({"vin": vin, "history": rows})


async def vehicle_diagnoses(request: Request):
    if (e := check_read(request)):
        return e
    vin = request.path_params["vin"].upper()
    rows = await run(db.query, "SELECT * FROM diagnoses WHERE vin=? ORDER BY ts DESC LIMIT 20", (vin,))
    return J({"vin": vin, "diagnoses": [decode_diag(r) for r in rows]})


async def vehicle_diagnose(request: Request):
    if (e := check_read(request)):
        return e
    vin = request.path_params["vin"].upper()
    if not await run(db.one, "SELECT vin FROM vehicles WHERE vin=?", (vin,)):
        return err(404, "unknown vehicle")
    busy = await run(db.one, "SELECT id FROM diagnoses WHERE vin=? AND status IN ('queued','running')", (vin,))
    if busy:
        return J({"id": busy["id"], "status": "already_running"}, status_code=202)
    await worker.score_now([vin])  # make sure the ML evidence is fresh
    diag_id = worker.enqueue(vin, "manual")
    if request.query_params.get("wait") in ("1", "true"):
        for _ in range(settings.llm_timeout_s * 2):
            row = await run(db.one, "SELECT * FROM diagnoses WHERE id=?", (diag_id,))
            if row["status"] in ("done", "error"):
                return J(decode_diag(row, with_evidence=True))
            await asyncio.sleep(0.5)
    return J({"id": diag_id, "status": "queued"}, status_code=202)


async def diagnoses(request: Request):
    if (e := check_read(request)):
        return e
    limit = _int(request, "limit", 50, 1, 500)
    rows = await run(db.query, "SELECT g.*, v.name FROM diagnoses g LEFT JOIN vehicles v ON v.vin=g.vin "
                               "ORDER BY g.ts DESC LIMIT ?", (limit,))
    return J({"diagnoses": [decode_diag(r) for r in rows]})


async def diagnosis_detail(request: Request):
    if (e := check_read(request)):
        return e
    row = await run(db.one, "SELECT * FROM diagnoses WHERE id=?", (request.path_params["id"],))
    return J(decode_diag(row, with_evidence=True)) if row else err(404, "not found")


async def alerts(request: Request):
    if (e := check_read(request)):
        return e
    rows = [r for r in await run(_vehicle_rows) if r["level"] in ("critical", "warning")]
    rows.sort(key=lambda r: (LEVEL_ORDER[r["level"]], -(r.get("risk") or 0)))
    recent = await run(db.query, "SELECT d.*, v.name FROM dtcs d JOIN vehicles v ON v.vin=d.vin "
                                 "WHERE d.active=1 ORDER BY d.first_seen DESC LIMIT 30")
    for d in recent:
        d.update({k: val for k, val in dtc_kb.describe(d["code"]).items() if k != "code"})
    return J({"vehicles": rows, "recent_dtcs": recent})


class WorkOrderIn(BaseModel):
    vin: str
    diagnosis_id: int | None = None
    title: str | None = None
    priority: str | None = None
    assignee: str | None = None


URGENCY_PRIORITY = {"immediate": "P1", "within_24h": "P1", "within_3_days": "P2",
                    "within_2_weeks": "P3", "monitor": "P4"}


async def work_orders(request: Request):
    if (e := check_read(request)):
        return e
    if request.method == "GET":
        status = request.query_params.get("status")
        sql = "SELECT w.*, v.name FROM work_orders w LEFT JOIN vehicles v ON v.vin=w.vin"
        params: tuple = ()
        if status:
            sql += " WHERE w.status=?"
            params = (status,)
        rows = await run(db.query, sql + " ORDER BY w.created DESC LIMIT 200", params)
        for r in rows:
            r["details"] = json.loads(r["details"]) if r.get("details") else None
        return J({"work_orders": rows})
    try:
        wo = WorkOrderIn.model_validate(await request.json())
    except (ValidationError, json.JSONDecodeError) as exc:
        return err(422, "invalid work order", details=str(exc))
    vin = wo.vin.upper()
    details, title, priority = {}, wo.title, wo.priority
    if wo.diagnosis_id:
        d = decode_diag(await run(db.one, "SELECT * FROM diagnoses WHERE id=?", (wo.diagnosis_id,)))
        if d and d.get("result"):
            res = d["result"]
            details = {"summary": res.get("summary"), "root_causes": res.get("root_causes"),
                       "actions": res.get("recommended_actions"), "parts": res.get("parts_likely"),
                       "labor_hours": res.get("estimated_labor_hours"), "source": d.get("source")}
            title = title or (res.get("root_causes") or [{}])[0].get("cause") or res.get("summary")
            priority = priority or URGENCY_PRIORITY.get(res.get("urgency"), "P3")
    ts = now_ms()
    wid = await run(db.execute, "INSERT INTO work_orders (vin, created, updated, status, priority, title, details, "
                                "diagnosis_id, assignee) VALUES (?,?,?,?,?,?,?,?,?)",
                    (vin, ts, ts, "draft", priority or "P3", title or "Inspection", json.dumps(details),
                     wo.diagnosis_id, wo.assignee))
    broker.publish("work_order", {"id": wid, "vin": vin, "status": "draft", "title": title})
    return J({"id": wid, "status": "draft"}, status_code=201)


async def work_order_update(request: Request):
    if (e := check_read(request)):
        return e
    wid = request.path_params["id"]
    body = await request.json()
    allowed = {k: body[k] for k in ("status", "assignee", "resolution", "priority", "title") if k in body}
    if "status" in allowed and allowed["status"] not in ("draft", "approved", "in_progress", "done", "cancelled"):
        return err(422, "invalid status")
    if not allowed:
        return err(422, "nothing to update")
    sets = ", ".join(f"{k}=?" for k in allowed)
    await run(db.execute, f"UPDATE work_orders SET {sets}, updated=? WHERE id=?", (*allowed.values(), now_ms(), wid))
    broker.publish("work_order", {"id": int(wid), **allowed})
    return J({"id": int(wid), **allowed})


async def dtc_lookup(request: Request):
    return J(dtc_kb.describe(request.path_params["code"]))


async def pids(request: Request):
    return J(PID_COLUMNS)


async def ml_retrain(request: Request):
    if (e := check_read(request)):
        return e
    stats = await run(models.train, os.path.join(settings.data_dir, "training.csv"))
    all_vins = [r["vin"] for r in await run(db.query, "SELECT vin FROM vehicles")]
    await worker.score_now(all_vins)
    return J({"trained": stats, "onedal": analytics.ONEDAL})


async def kb_reload(request: Request):
    if (e := check_read(request)):
        return e
    return J({"chunks": await run(kb.reload)})


async def stream(request: Request):
    if (e := check_read(request)):
        return e
    q = broker.subscribe()

    async def gen():
        try:
            yield f"event: hello\ndata: {json.dumps({'profile': settings.server_profile, 'ts': now_ms()})}\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15)
                    yield msg
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                if await request.is_disconnected():
                    break
        finally:
            broker.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ----------------------------------------------------------------------------------
# App
# ----------------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app):
    global worker
    broker.bind(asyncio.get_running_loop())
    await run(models.load_or_train)
    worker = Worker(db, models, kb)
    worker.start()
    log.info("Fleet Insight API %s ready (profile=%s, oneDAL=%s, LLM=%s)", VERSION,
             settings.server_profile, analytics.ONEDAL["enabled"], settings.llm_base_url)
    yield
    await worker.stop()


P = "/api/v1"
routes = [
    Route("/", index), Route(P, index), Route(f"{P}/health", health), Route(f"{P}/system", system),
    Route(f"{P}/ingest", ingest, methods=["POST"]),
    Route(f"{P}/fleet/summary", fleet_summary), Route(f"{P}/fleet/map", fleet_map),
    Route(f"{P}/vehicles", vehicles), Route(f"{P}/vehicles/{{vin}}", vehicle_detail),
    Route(f"{P}/vehicles/{{vin}}/readings", vehicle_readings),
    Route(f"{P}/vehicles/{{vin}}/dtcs", vehicle_dtcs),
    Route(f"{P}/vehicles/{{vin}}/freeze-frames", vehicle_freeze_frames),
    Route(f"{P}/vehicles/{{vin}}/risk-history", vehicle_risk_history),
    Route(f"{P}/vehicles/{{vin}}/diagnoses", vehicle_diagnoses),
    Route(f"{P}/vehicles/{{vin}}/diagnose", vehicle_diagnose, methods=["POST"]),
    Route(f"{P}/diagnoses", diagnoses), Route(f"{P}/diagnoses/{{id:int}}", diagnosis_detail),
    Route(f"{P}/alerts", alerts),
    Route(f"{P}/work-orders", work_orders, methods=["GET", "POST"]),
    Route(f"{P}/work-orders/{{id:int}}", work_order_update, methods=["PATCH"]),
    Route(f"{P}/dtc/{{code}}", dtc_lookup), Route(f"{P}/pids", pids),
    Route(f"{P}/ml/retrain", ml_retrain, methods=["POST"]),
    Route(f"{P}/knowledge/reload", kb_reload, methods=["POST"]),
    Route(f"{P}/stream", stream),
]

app = Starlette(routes=routes, lifespan=lifespan, middleware=[
    Middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
               allow_methods=["*"], allow_headers=["*"]),
])
