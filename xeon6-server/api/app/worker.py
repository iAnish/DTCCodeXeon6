"""
Background work:
  * scoring loop  – every SCORE_INTERVAL_S, batch-scores every vehicle with new
                    data in ONE oneDAL call (RandomForest + KMeans + PCA).
  * diagnosis queue – LLM jobs (manual from the dashboard, or automatic when a
                    vehicle reaches warning/critical), LLM_CONCURRENCY at a time.
  * housekeeping  – deletes readings older than RETENTION_DAYS.
"""
from __future__ import annotations

import asyncio
import json
import logging

from . import analytics, diagnosis
from .config import settings
from .db import Database, now_ms
from .events import broker

log = logging.getLogger("worker")


class Worker:
    def __init__(self, db: Database, models: analytics.FleetModels, kb: diagnosis.KnowledgeBase):
        self.db, self.models, self.kb = db, models, kb
        self.queue: asyncio.Queue[int] = asyncio.Queue()
        self.last_scored: dict[str, int] = {}
        self.tasks: list[asyncio.Task] = []
        self.dirty: set[str] = set()

    def start(self) -> None:
        loop = asyncio.get_running_loop()
        self.tasks.append(loop.create_task(self._score_loop()))
        self.tasks.append(loop.create_task(self._housekeeping()))
        for _ in range(max(1, settings.llm_concurrency)):
            self.tasks.append(loop.create_task(self._diag_worker()))
        # Re-queue jobs that were pending when the server stopped.
        for row in self.db.query("SELECT id FROM diagnoses WHERE status IN ('queued','running')"):
            self.queue.put_nowait(row["id"])

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()

    def mark_dirty(self, vin: str) -> None:
        self.dirty.add(vin)

    # --- scoring -----------------------------------------------------------------
    async def _score_loop(self) -> None:
        # Score everything once at startup so the dashboard is populated.
        self.dirty.update(r["vin"] for r in self.db.query("SELECT vin FROM vehicles"))
        while True:
            try:
                await self.score_now()
            except Exception:
                log.exception("scoring failed")
            await asyncio.sleep(settings.score_interval_s)

    async def score_now(self, vins: list[str] | None = None) -> list[dict]:
        targets = vins or sorted(self.dirty)
        self.dirty.difference_update(targets)
        if not targets:
            return []
        results = await asyncio.to_thread(
            analytics.score_vehicles, self.db, self.models, targets, settings.feature_window_min)
        if results:
            batch = self.models.stats.get("last_batch")
            broker.publish("scores", {"vehicles": [
                {k: r[k] for k in ("vin", "risk", "health", "level", "failure_mode", "anomaly", "rul_days")}
                for r in results], "batch": batch})
            if settings.auto_diagnose:
                for r in results:
                    if r["level"] in settings.auto_levels():
                        self.maybe_auto_diagnose(r["vin"])
        return results

    # --- diagnoses ---------------------------------------------------------------
    def dtc_signature(self, vin: str) -> str:
        return ",".join(sorted(f"{d['code']}:{d['kind']}" for d in self.db.active_dtcs(vin)))

    def maybe_auto_diagnose(self, vin: str) -> None:
        busy = self.db.one("SELECT id FROM diagnoses WHERE vin=? AND status IN ('queued','running')", (vin,))
        if busy:
            return
        last = self.db.one("SELECT ts, dtc_signature FROM diagnoses WHERE vin=? AND status='done' "
                           "ORDER BY ts DESC LIMIT 1", (vin,))
        sig = self.dtc_signature(vin)
        cooled = not last or now_ms() - last["ts"] > settings.diagnose_cooldown_min * 60_000
        changed = bool(last) and last["dtc_signature"] != sig
        if cooled or changed:
            self.enqueue(vin, "auto")

    def enqueue(self, vin: str, trigger: str) -> int:
        diag_id = self.db.execute(
            "INSERT INTO diagnoses (vin, ts, status, trigger, dtc_signature) VALUES (?,?,?,?,?)",
            (vin, now_ms(), "queued", trigger, self.dtc_signature(vin)))
        self.queue.put_nowait(diag_id)
        broker.publish("diagnosis", {"vin": vin, "id": diag_id, "status": "queued", "trigger": trigger})
        return diag_id

    async def _diag_worker(self) -> None:
        while True:
            diag_id = await self.queue.get()
            try:
                await self._run(diag_id)
            except Exception as exc:
                log.exception("diagnosis %s failed", diag_id)
                self.db.execute("UPDATE diagnoses SET status='error', error=? WHERE id=?", (str(exc), diag_id))
            finally:
                self.queue.task_done()

    async def _run(self, diag_id: int) -> None:
        row = self.db.one("SELECT * FROM diagnoses WHERE id=?", (diag_id,))
        if not row or row["status"] == "done":
            return
        vin = row["vin"]
        self.db.execute("UPDATE diagnoses SET status='running' WHERE id=?", (diag_id,))
        broker.publish("diagnosis", {"vin": vin, "id": diag_id, "status": "running"})

        vehicle = self.db.one("SELECT * FROM vehicles WHERE vin=?", (vin,)) or {"vin": vin}
        score = self.db.one("SELECT * FROM scores WHERE vin=?", (vin,))
        dtcs = self.db.active_dtcs(vin)
        ff_row = self.db.one("SELECT dtc, data FROM freeze_frames WHERE vin=? ORDER BY ts DESC LIMIT 1", (vin,))
        ff = {"dtc": ff_row["dtc"], **json.loads(ff_row["data"] or "{}")} if ff_row else None
        ev = diagnosis.build_evidence(vehicle, score, dtcs, ff, self.kb)
        out = await asyncio.to_thread(diagnosis.diagnose, ev, score.get("failure_mode") if score else None)
        res = out["result"]
        self.db.execute(
            """UPDATE diagnoses SET status='done', source=?, model=?, latency_ms=?, urgency=?, summary=?,
               result=?, evidence=?, error=? WHERE id=?""",
            (out["source"], out["model"], out["latency_ms"], res["urgency"], res["summary"],
             json.dumps({**res, "usage": out.get("usage"), "prompt_chars": out.get("prompt_chars")}),
             json.dumps(ev), out.get("error"), diag_id))
        broker.publish("diagnosis", {"vin": vin, "id": diag_id, "status": "done", "source": out["source"],
                                     "urgency": res["urgency"], "summary": res["summary"],
                                     "latency_ms": out["latency_ms"]})

    # --- housekeeping ------------------------------------------------------------
    async def _housekeeping(self) -> None:
        while True:
            await asyncio.sleep(3600)
            try:
                await asyncio.to_thread(self.db.purge_old, settings.retention_days)
            except Exception:
                log.exception("purge failed")
