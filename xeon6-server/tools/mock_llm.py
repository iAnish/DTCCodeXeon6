#!/usr/bin/env python3
"""
Tiny OpenAI-compatible mock of the Gemma endpoint, for developing the API and
dashboard on a laptop without the 9B model. Not used in production.

    python mock_llm.py --port 8000
    LLM_BASE_URL=http://localhost:8000/v1 uvicorn app.main:app --port 8080

Also answers streaming requests ("stream": true) token by token, so llm_benchmark.py can be
tried without the model: --ttft-ms and --tpot-ms set the simulated prefill and per-token time.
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

    def _stream(self, req, prompt):
        """OpenAI-style SSE: one token per chunk, then a usage chunk, then [DONE]."""
        n = int(req.get("max_tokens") or 128)
        if not req.get("ignore_eos"):
            n = max(8, int(n * 0.8))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        # simulated prefill grows with the prompt, like a real model
        time.sleep(ARGS.ttft_ms / 1000 * (1 + len(prompt) / 8000))
        for i in range(n):
            if i:
                time.sleep(ARGS.tpot_ms / 1000)
            chunk = {"object": "chat.completion.chunk", "model": "mock-gemma",
                     "choices": [{"index": 0, "delta": {"content": " tok"}, "finish_reason": None}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.flush()
        end = {"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": "length"}]}
        self.wfile.write(f"data: {json.dumps(end)}\n\n".encode())
        if (req.get("stream_options") or {}).get("include_usage"):
            usage = {"object": "chat.completion.chunk", "choices": [],
                     "usage": {"prompt_tokens": len(prompt) // 4, "completion_tokens": n,
                               "total_tokens": len(prompt) // 4 + n}}
            self.wfile.write(f"data: {json.dumps(usage)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        prompt = req["messages"][0]["content"]
        if req.get("stream"):
            return self._stream(req, prompt)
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
    ap.add_argument("--ttft-ms", type=float, default=300, help="simulated time to first token (streaming)")
    ap.add_argument("--tpot-ms", type=float, default=40, help="simulated time per output token (streaming)")
    ARGS = ap.parse_args()
    print(f"mock LLM on :{ARGS.port}")
    ThreadingHTTPServer(("0.0.0.0", ARGS.port), Handler).serve_forever()
