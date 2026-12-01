"""
Thin client for an OpenAI-compatible chat endpoint serving Gemma 2 9B Instruct.

* Intel Xeon 6  : vLLM CPU (vllm/vllm-openai-cpu:v0.26.0), BF16 on AMX through
                  oneDNN.  LLM_BASE_URL=http://vllm:8000/v1
* Intel Core Ultra: OpenVINO Model Server with OpenVINO/gemma-2-9b-it-int4-ov on
                  the integrated GPU.  LLM_BASE_URL=http://llm:8000/v3

Gemma 2's chat template has no "system" role, so callers send the instructions
inside the first user message.
"""
from __future__ import annotations

import json
import logging
import re
import time

import requests

from .config import settings

log = logging.getLogger("llm")


class LLMError(RuntimeError):
    pass


def _url(path: str) -> str:
    return settings.llm_base_url.rstrip("/") + path


def _headers() -> dict:
    return {"Authorization": f"Bearer {settings.llm_api_key}", "Content-Type": "application/json"}


def status(timeout: float = 3.0) -> dict:
    """Is the model server up, and which model does it serve?"""
    info = {"base_url": settings.llm_base_url, "model": settings.llm_model, "ready": False}
    try:
        r = requests.get(_url("/models"), headers=_headers(), timeout=timeout)
        r.raise_for_status()
        models = [m.get("id") for m in r.json().get("data", [])]
        info["served_models"] = models
        info["ready"] = settings.llm_model in models or bool(models)
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
        # OpenVINO Model Server: GET /v1/config lists servables and their state
        try:
            root = re.sub(r"/v\d+/?$", "", settings.llm_base_url.rstrip("/"))
            r = requests.get(root + "/v1/config", timeout=timeout)
            if r.ok:
                cfg = r.json()
                states = {name: [v.get("state") for v in m.get("model_version_status", [])]
                          for name, m in cfg.items()}
                info["served_models"] = list(cfg)
                info["ready"] = "AVAILABLE" in states.get(settings.llm_model, [])
                info["server_version"] = "OpenVINO Model Server"
                info.pop("error", None)
        except Exception:
            pass
    # vLLM exposes /version at the server root
    try:
        root = re.sub(r"/v\d+/?$", "", settings.llm_base_url.rstrip("/"))
        r = requests.get(root + "/version", timeout=timeout)
        if r.ok:
            info["server_version"] = r.json().get("version")
    except Exception:
        pass
    return info


def chat_json(prompt: str, schema: dict | None = None) -> tuple[dict, dict]:
    """Send one user prompt and parse a JSON object out of the reply.

    Returns (parsed_json, meta) where meta has latency and token usage.
    """
    body = {
        "model": settings.llm_model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": settings.llm_temperature,
        "max_tokens": settings.llm_max_tokens,
    }
    if schema is not None and settings.llm_structured_output:
        body["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": "diagnosis", "schema": schema}}
    t0 = time.perf_counter()
    r = requests.post(_url("/chat/completions"), headers=_headers(), json=body,
                      timeout=settings.llm_timeout_s)
    if r.status_code == 400 and "response_format" in body:
        # Server without structured-output support: retry with a plain prompt.
        log.info("Structured output rejected (%s); retrying without response_format", r.text[:200])
        body.pop("response_format")
        r = requests.post(_url("/chat/completions"), headers=_headers(), json=body,
                          timeout=settings.llm_timeout_s)
    if not r.ok:
        raise LLMError(f"HTTP {r.status_code}: {r.text[:300]}")
    latency_ms = int((time.perf_counter() - t0) * 1000)
    data = r.json()
    text = data["choices"][0]["message"].get("content") or ""
    meta = {"latency_ms": latency_ms, "usage": data.get("usage"), "model": data.get("model")}
    return parse_json(text), meta


def parse_json(text: str) -> dict:
    """Accept raw JSON, fenced ```json blocks, or JSON embedded in prose."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    start, end = t.find("{"), t.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(t[start:end + 1])
        except json.JSONDecodeError as exc:
            raise LLMError(f"Model reply was not valid JSON: {exc}") from exc
    raise LLMError("Model reply contained no JSON object")
