"""
Runtime configuration for the Fleet Insight API.

Every setting comes from an environment variable so the same container image
runs on an Intel Xeon 6 server (vLLM + AMX) or an Intel Core Ultra edge box
(OpenVINO Model Server on the integrated GPU). See ../.env.example.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    # --- identity -----------------------------------------------------------
    # "xeon6" or "coreultra" – reported to the dashboard and the Android app.
    server_profile: str = os.getenv("SERVER_PROFILE", "xeon6")
    server_name: str = os.getenv("SERVER_NAME", "Fleet Insight – Intel Xeon 6")

    # --- storage ------------------------------------------------------------
    data_dir: str = os.getenv(
        "DATA_DIR", os.path.join(os.getenv("LOCALAPPDATA", "."), "FleetInsight") if os.name == "nt" else "/data")
    db_path: str = os.getenv("DB_PATH", "")  # default: <data_dir>/fleet.db
    retention_days: int = _int("RETENTION_DAYS", 30)

    # --- security -----------------------------------------------------------
    # If set, the Android app must send this value in the X-API-Key header.
    ingest_api_key: str = os.getenv("INGEST_API_KEY", "")
    # If set, dashboard/API readers must send it as X-API-Key or ?token=.
    read_api_key: str = os.getenv("READ_API_KEY", "")
    cors_origins: str = os.getenv("CORS_ORIGINS", "*")

    # --- analytics (oneDAL via Intel Extension for Scikit-learn) -------------
    feature_window_min: int = _int("FEATURE_WINDOW_MIN", 30)
    score_interval_s: int = _int("SCORE_INTERVAL_S", 10)
    online_timeout_s: int = _int("ONLINE_TIMEOUT_S", 180)

    # Inference backend for the classical ML:
    #   onedal   – scikit-learn patched by Intel Extension for Scikit-learn (Xeon 6 default)
    #   openvino – the trained pipeline compiled with OpenVINO for the NPU (Core Ultra AI PC),
    #              trying OV_ML_DEVICES in order. Training always runs on the CPU with oneDAL.
    ml_backend: str = os.getenv("ML_BACKEND", "onedal").lower()
    ov_ml_devices: str = os.getenv("OV_ML_DEVICES", "NPU,GPU,CPU")
    ov_batch: int = _int("OV_BATCH", 32)
    ov_cache_dir: str = os.getenv("OV_CACHE_DIR", "")      # default: <data_dir>/ov_cache
    rf_trees: int = _int("RF_TREES", 150)
    rf_max_depth: int = _int("RF_MAX_DEPTH", 14)

    # --- LLM (Gemma 2 9B Instruct behind an OpenAI-compatible endpoint) -------
    # Xeon 6 : vLLM CPU  -> http://vllm:8000/v1
    # Core Ultra: OVMS   -> http://llm:8000/v3
    llm_base_url: str = os.getenv("LLM_BASE_URL", "http://vllm:8000/v1")
    llm_model: str = os.getenv("LLM_MODEL", "gemma-2-9b-it")
    # Where the LLM runs, for display only: "CPU · AMX (vLLM)" on Xeon 6, "GPU (OpenVINO)" on Core Ultra
    llm_device: str = os.getenv("LLM_DEVICE", "CPU · AMX (vLLM)")
    llm_api_key: str = os.getenv("LLM_API_KEY", "not-needed")
    llm_timeout_s: int = _int("LLM_TIMEOUT_S", 240)
    llm_max_tokens: int = _int("LLM_MAX_TOKENS", 700)
    llm_temperature: float = _float("LLM_TEMPERATURE", 0.2)
    llm_concurrency: int = _int("LLM_CONCURRENCY", 2)
    # Use OpenAI-style json_schema structured output (vLLM supports it).
    llm_structured_output: bool = _bool("LLM_STRUCTURED_OUTPUT", True)

    # --- automatic diagnosis -------------------------------------------------
    auto_diagnose: bool = _bool("AUTO_DIAGNOSE", True)
    auto_diagnose_levels: str = os.getenv("AUTO_DIAGNOSE_LEVELS", "warning,critical")
    diagnose_cooldown_min: int = _int("DIAGNOSE_COOLDOWN_MIN", 30)

    # --- knowledge base for retrieval (manuals, TSBs, repair notes) ----------
    # Default: the knowledge/ folder next to the app package (/app/knowledge in the container,
    # xeon6-server\api\knowledge when run natively on Windows).
    knowledge_dir: str = os.getenv(
        "KNOWLEDGE_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "knowledge"))
    rag_top_k: int = _int("RAG_TOP_K", 4)

    def resolved_db_path(self) -> str:
        return self.db_path or os.path.join(self.data_dir, "fleet.db")

    def auto_levels(self) -> set[str]:
        return {x.strip() for x in self.auto_diagnose_levels.split(",") if x.strip()}


settings = Settings()

# Talk metadata – surfaced by /api/v1/system and shown in the dashboard footer.
TALK = {
    "title": "From DTC Codes to Actionable Insights for Enterprise Vehicle Health Management with oneAPI",
    "event": "oneAPI DevSummit 2026, hosted by UXL Foundation",
    "date": "2026-12-01",
    "speaker": "Anish Kumar, Head of AI Practice, Zinier Technologies Pvt Ltd",
    "url": "https://uxlfoundation.org/events/oneapi-devsummit-hosted-by-uxl-foundation-2026/"
           "#session-from-dtc-codes-to-actionable-insights-for-enterprise-vehicle-health-management-with-oneapi",
}
