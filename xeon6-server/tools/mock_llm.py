#!/usr/bin/env python3
"""
Tiny OpenAI-compatible mock of the Gemma endpoint, for developing the API and
dashboard on a laptop without the 9B model. Not used in production.

    python mock_llm.py --port 8000
    LLM_BASE_URL=http://localhost:8000/v1 uvicorn app.main:app --port 8080
"""
import argparse
import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.endswith("/models"):
            return self._send(200, {"data": [{"id": "gemma-2-9b-it", "object": "model"}]})
        if self.path.endswith("/version"):
            return self._send(200, {"version": "mock"})
        if self.path.endswith("/health"):
            return self._send(200, {})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        prompt = req["messages"][0]["content"]
        codes = sorted(set(re.findall(r"DTC:([PBCU][0-9A-F]{4})", prompt)))
        time.sleep(1.0)
        result = {
            "summary": f"Mock diagnosis for {', '.join(codes) or 'no codes'}: evidence points to the ML failure mode.",
            "urgency": "within_3_days", "safe_to_drive": "limited",
            "root_causes": [{"cause": "Mock root cause", "likelihood": "high", "evidence": "ML:failure_mode"}],
            "recommended_actions": [{"step": "Inspect the vehicle", "who": "technician"}],
            "parts_likely": [], "estimated_labor_hours": 1.0,
            "driver_message": "Drive gently and return to the depot.",
            "citations": [f"DTC:{c}" for c in codes] + ["ML:failure_mode"],
        }
        self._send(200, {"model": "mock-gemma", "usage": {"prompt_tokens": len(prompt) // 4, "completion_tokens": 120},
                         "choices": [{"message": {"role": "assistant", "content": json.dumps(result)}}]})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    port = ap.parse_args().port
    print(f"mock LLM on :{port}")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
