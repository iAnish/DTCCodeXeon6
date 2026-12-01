"""
LLM layer: grounded diagnosis with retrieval (RAG) over the knowledge base.

Evidence given to Gemma 2 9B Instruct:
  * vehicle identity, active/pending DTCs with SAE definitions
  * the latest freeze frame
  * a compact summary of recent sensor behaviour (the oneDAL features)
  * the classical-ML results: failure-mode probabilities, risk, anomaly, RUL
  * the top-k passages retrieved from knowledge/*.md (manuals, TSBs, repair notes)

The model must answer in a fixed JSON schema and cite the evidence it used.
If the model server is unavailable, a rule-based diagnosis is returned and
marked source="rules" so the dashboard never shows a blank panel on stage.
"""
from __future__ import annotations

import glob
import json
import logging
import os
import re
import threading

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

from . import dtc_kb, llm
from .analytics import MODE_LABELS
from .config import settings

log = logging.getLogger("diagnosis")

URGENCY = ["immediate", "within_24h", "within_3_days", "within_2_weeks", "monitor"]

SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "urgency": {"type": "string", "enum": URGENCY},
        "safe_to_drive": {"type": "string", "enum": ["yes", "limited", "no"]},
        "root_causes": {"type": "array", "items": {
            "type": "object",
            "properties": {"cause": {"type": "string"},
                           "likelihood": {"type": "string", "enum": ["high", "medium", "low"]},
                           "evidence": {"type": "string"}},
            "required": ["cause", "likelihood", "evidence"]}},
        "recommended_actions": {"type": "array", "items": {
            "type": "object",
            "properties": {"step": {"type": "string"},
                           "who": {"type": "string", "enum": ["driver", "technician", "dispatcher"]}},
            "required": ["step", "who"]}},
        "parts_likely": {"type": "array", "items": {"type": "string"}},
        "estimated_labor_hours": {"type": "number"},
        "driver_message": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "urgency", "safe_to_drive", "root_causes", "recommended_actions",
                 "driver_message", "citations"],
}


# ----------------------------------------------------------------------------------
# Retrieval over the knowledge base (TF-IDF; swap for embeddings if you prefer)
# ----------------------------------------------------------------------------------
class KnowledgeBase:
    def __init__(self, folder: str):
        self.folder = folder
        self.lock = threading.Lock()
        self.chunks: list[dict] = []
        self.vec = None
        self.matrix = None
        self.reload()

    def reload(self) -> int:
        chunks = []
        for path in sorted(glob.glob(os.path.join(self.folder, "**", "*.md"), recursive=True)
                           + glob.glob(os.path.join(self.folder, "**", "*.txt"), recursive=True)):
            name = os.path.relpath(path, self.folder)
            if os.path.basename(path).lower() == "readme.md":
                continue  # folder instructions, not knowledge
            text = open(path, encoding="utf-8", errors="ignore").read()
            title = name
            # split on markdown headings so each chunk is one topic
            for part in re.split(r"\n(?=#{1,3} )", text):
                part = part.strip()
                if len(part) < 40:
                    continue
                head = part.splitlines()[0].lstrip("# ").strip()
                if part.startswith("# "):
                    title = head
                chunks.append({"id": f"KB:{name}#{head[:60]}", "doc": title, "text": part[:1800]})
        with self.lock:
            self.chunks = chunks
            if chunks:
                self.vec = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, stop_words="english")
                self.matrix = self.vec.fit_transform([c["text"] for c in chunks])
        log.info("Knowledge base: %d chunks from %s", len(chunks), self.folder)
        return len(chunks)

    def search(self, query: str, k: int) -> list[dict]:
        with self.lock:
            if not self.chunks:
                return []
            q = self.vec.transform([query])
            sims = (self.matrix @ q.T).toarray().ravel()
            idx = np.argsort(-sims)[:k]
            return [{**self.chunks[i], "score": round(float(sims[i]), 3)} for i in idx if sims[i] > 0.01]


# ----------------------------------------------------------------------------------
# Evidence + prompt
# ----------------------------------------------------------------------------------
def build_evidence(vehicle: dict, score: dict | None, dtcs: list[dict], freeze: dict | None,
                   kb: KnowledgeBase) -> dict:
    codes = [{**dtc_kb.describe(d["code"]), "kind": d["kind"],
              "first_seen": d.get("first_seen"), "occurrences": d.get("occurrences")} for d in dtcs]
    feats = json.loads(score["features"]) if score and score.get("features") else {}
    probs = json.loads(score["mode_probs"]) if score and score.get("mode_probs") else {}
    mode = score.get("failure_mode") if score else None
    query = " ".join([c["code"] + " " + c["description"] for c in codes]
                     + [MODE_LABELS.get(mode or "", ""), (mode or "").replace("_", " ")])
    if feats:
        if abs(feats.get("trim_idle", 0)) > 10:
            query += " lean fuel trim idle vacuum leak"
        if feats.get("coolant_max", 0) > 105:
            query += " overheating coolant thermostat"
        if feats.get("voltage_mean_run", 14) < 13.2:
            query += " alternator charging battery voltage"
        if feats.get("rpm_idle_std", 0) > 45:
            query += " misfire rough idle ignition coil"
    passages = kb.search(query or "general inspection", settings.rag_top_k)
    return {
        "vehicle": {k: vehicle.get(k) for k in ("vin", "name", "make", "model", "year",
                                                 "vehicle_type", "fuel", "mil_on")},
        "dtcs": codes,
        "freeze_frame": freeze,
        "sensor_summary": feats,
        "ml": {
            "risk": score.get("risk") if score else None,
            "level": score.get("level") if score else None,
            "failure_mode": MODE_LABELS.get(mode, mode),
            "failure_mode_probabilities": {MODE_LABELS.get(k, k): v for k, v in list(probs.items())[:4]},
            "anomaly_score": score.get("anomaly") if score else None,
            "remaining_useful_life_days": score.get("rul_days") if score else None,
            "rul_component": score.get("rul_component") if score else None,
        },
        "retrieved": [{"id": p["id"], "text": p["text"]} for p in passages],
    }


def build_prompt(ev: dict) -> str:
    sens = ev["sensor_summary"]
    sens_lines = "\n".join(f"- {k}: {v}" for k, v in sens.items() if not k.startswith("n_")) or "- none"
    dtc_lines = "\n".join(
        f"- DTC:{d['code']} ({d['kind']}): {d['description']} [severity {d['severity']}/3]"
        for d in ev["dtcs"]) or "- none reported"
    ff = ev["freeze_frame"]
    ff_line = json.dumps(ff, separators=(",", ":")) if ff else "none"
    kb_lines = "\n\n".join(f"[{p['id']}]\n{p['text']}" for p in ev["retrieved"]) or "none"
    ml = ev["ml"]
    return f"""You are an automotive fleet diagnostics assistant. A dispatcher with no technical
training will read your summary and driver message; a technician will read the root causes and steps.

Rules:
- Use ONLY the evidence below. Do not invent codes, readings, part numbers or bulletins.
- Cite evidence ids in "citations": DTC:<code>, ML:<field>, SENSOR:<field>, FF (freeze frame), or the KB:... ids.
- If evidence is weak or conflicting, say so and lower the likelihood.
- Prefer inspections and tests before part replacement.
- Respond with ONE JSON object only, no markdown, with keys: summary (max 2 sentences),
  urgency (immediate|within_24h|within_3_days|within_2_weeks|monitor), safe_to_drive (yes|limited|no),
  root_causes [{{cause, likelihood (high|medium|low), evidence}}] (max 3, most likely first),
  recommended_actions [{{step, who (driver|technician|dispatcher)}}] (max 5),
  parts_likely [string], estimated_labor_hours (number), driver_message (max 25 words), citations [string].

VEHICLE: {json.dumps(ev['vehicle'])}

ACTIVE DIAGNOSTIC TROUBLE CODES:
{dtc_lines}

FREEZE FRAME: {ff_line}

SENSOR SUMMARY (last {settings.feature_window_min} min; trims in %, temps in °C, volts in V):
{sens_lines}

CLASSICAL ML RESULTS (oneDAL):
- ML:risk = {ml['risk']} (level {ml['level']})
- ML:failure_mode = {ml['failure_mode']}
- ML:probabilities = {json.dumps(ml['failure_mode_probabilities'])}
- ML:anomaly_score = {ml['anomaly_score']} (above 1.0 = outside normal fleet behaviour)
- ML:rul_days = {ml['remaining_useful_life_days']} ({ml['rul_component']})

RETRIEVED KNOWLEDGE:
{kb_lines}

JSON:"""


# ----------------------------------------------------------------------------------
# Normalisation and rule-based fallback
# ----------------------------------------------------------------------------------
def normalise(res: dict) -> dict:
    out = {
        "summary": str(res.get("summary") or "").strip(),
        "urgency": res.get("urgency") if res.get("urgency") in URGENCY else "within_2_weeks",
        "safe_to_drive": res.get("safe_to_drive") if res.get("safe_to_drive") in ("yes", "limited", "no") else "limited",
        "root_causes": [], "recommended_actions": [],
        "parts_likely": [str(p) for p in (res.get("parts_likely") or [])][:8],
        "estimated_labor_hours": None,
        "driver_message": str(res.get("driver_message") or "").strip(),
        "citations": [str(c) for c in (res.get("citations") or [])][:12],
    }
    for rc in (res.get("root_causes") or [])[:3]:
        if isinstance(rc, dict) and rc.get("cause"):
            out["root_causes"].append({
                "cause": str(rc["cause"]),
                "likelihood": rc.get("likelihood") if rc.get("likelihood") in ("high", "medium", "low") else "medium",
                "evidence": str(rc.get("evidence") or "")})
    for a in (res.get("recommended_actions") or [])[:5]:
        if isinstance(a, dict) and a.get("step"):
            out["recommended_actions"].append({
                "step": str(a["step"]),
                "who": a.get("who") if a.get("who") in ("driver", "technician", "dispatcher") else "technician"})
        elif isinstance(a, str):
            out["recommended_actions"].append({"step": a, "who": "technician"})
    try:
        out["estimated_labor_hours"] = float(res.get("estimated_labor_hours")) if res.get("estimated_labor_hours") is not None else None
    except (TypeError, ValueError):
        pass
    return out


_RULES = {
    "vacuum_leak": ("Engine is running lean, mostly at idle, which usually means unmetered air is entering after the MAF sensor.",
                    "within_3_days", "limited",
                    [("Vacuum leak: cracked intake hose, PCV hose or intake gasket", "high"),
                     ("Contaminated or failing MAF sensor", "medium"),
                     ("Low fuel pressure / weak pump", "low")],
                    ["Smoke-test intake and PCV hoses", "Clean or test the MAF sensor", "Check fuel pressure if no leak is found"],
                    ["Intake/PCV hose", "MAF sensor cleaner"], 1.0),
    "misfire_ignition": ("One or more cylinders are misfiring, which can damage the catalytic converter if ignored.",
                         "within_24h", "limited",
                         [("Worn spark plug or failing ignition coil", "high"),
                          ("Injector fault on the affected cylinder", "medium"),
                          ("Low compression", "low")],
                         ["Swap the coil to another cylinder and see if the misfire follows", "Inspect spark plugs",
                          "Check injector balance; run a compression test if needed"],
                         ["Spark plugs", "Ignition coil"], 1.5),
    "cooling_system": ("Coolant temperature is outside the normal range, pointing to a cooling-system problem.",
                       "immediate", "no",
                       [("Low coolant or leak", "high"), ("Thermostat stuck", "medium"),
                        ("Radiator fan or water pump fault", "medium")],
                       ["Stop and let the engine cool; check coolant level", "Pressure-test the cooling system",
                        "Test thermostat and fan operation"],
                       ["Coolant", "Thermostat"], 1.5),
    "charging_system": ("Running voltage is low, so the alternator or battery may not be keeping up.",
                        "within_24h", "limited",
                        [("Alternator output low", "high"), ("Battery near end of life", "medium"),
                         ("Loose or corroded battery terminals / ground", "medium")],
                        ["Load-test the battery", "Measure charging voltage at idle and 2000 rpm",
                         "Inspect terminals, ground straps and drive belt"],
                        ["Battery", "Alternator"], 1.0),
    "catalyst": ("Emission after-treatment efficiency is below threshold.",
                 "within_2_weeks", "yes",
                 [("Catalyst ageing", "medium"), ("Upstream misfire or fuelling fault", "medium"),
                  ("Downstream O2 sensor fault", "low")],
                 ["Confirm no misfire or fuel-trim fault first", "Check O2 sensor signals", "Inspect for exhaust leaks"],
                 ["O2 sensor"], 1.0),
    "sensor_fault": ("A sensor reading is out of range, which can upset fuelling and emissions.",
                     "within_3_days", "yes",
                     [("O2 or MAF sensor fault", "high"), ("Wiring or connector issue", "medium")],
                     ["Check sensor live data against specification", "Inspect wiring and connectors"],
                     ["O2 sensor", "MAF sensor"], 1.0),
    "healthy": ("No significant fault pattern detected. Keep monitoring.", "monitor", "yes",
                [("No fault pattern detected", "medium")], ["Continue normal service schedule"], [], 0.0),
}


def rule_based(ev: dict, mode_key: str | None) -> dict:
    key = mode_key if mode_key in _RULES else "healthy"
    if key == "healthy" and ev["dtcs"]:
        key = {"misfire": "misfire_ignition", "lean": "vacuum_leak", "cooling": "cooling_system",
               "charging": "charging_system", "catalyst": "catalyst"}.get(
            dtc_kb.group_of(ev["dtcs"][0]["code"]) or "", "sensor_fault")
    summary, urg, safe, causes, steps, parts, hours = _RULES[key]
    cites = [f"DTC:{d['code']}" for d in ev["dtcs"]] + ["ML:failure_mode"] + [p["id"] for p in ev["retrieved"][:2]]
    return {
        "summary": summary, "urgency": urg, "safe_to_drive": safe,
        "root_causes": [{"cause": c, "likelihood": lk, "evidence": "Rule-based match on ML failure mode and DTCs"}
                        for c, lk in causes],
        "recommended_actions": [{"step": s, "who": "technician"} for s in steps]
        + [{"step": "Schedule the vehicle for inspection", "who": "dispatcher"}],
        "parts_likely": parts, "estimated_labor_hours": hours,
        "driver_message": {"no": "Pull over safely and stop the engine. Do not continue driving.",
                           "limited": "Vehicle is drivable gently; avoid heavy loads and report to the depot."
                           }.get(safe, "No action needed now; keep driving normally."),
        "citations": cites,
    }


def diagnose(ev: dict, mode_key: str | None) -> dict:
    """Run the LLM; fall back to rules on any failure. Returns a result record."""
    prompt = build_prompt(ev)
    try:
        raw, meta = llm.chat_json(prompt, SCHEMA)
        result = normalise(raw)
        if not result["summary"]:
            raise llm.LLMError("empty summary")
        return {"source": "llm", "model": meta.get("model") or settings.llm_model,
                "latency_ms": meta["latency_ms"], "usage": meta.get("usage"), "result": result,
                "prompt_chars": len(prompt)}
    except Exception as exc:
        log.warning("LLM diagnosis failed, using rules: %s", exc)
        return {"source": "rules", "model": "rule-based fallback", "latency_ms": 0,
                "error": f"{type(exc).__name__}: {exc}", "result": rule_based(ev, mode_key),
                "prompt_chars": len(prompt)}
