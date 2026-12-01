#!/usr/bin/env python3
"""
Dashboard server without Docker or nginx: serves html/ and proxies /api/*
(including the SSE stream) to the Fleet Insight API. Used for development and for the
native Windows 11 install of the Core Ultra edition (coreultra-aipc/README.md, section 10).

    python dev_server.py --api http://localhost:8080 --port 3000
    python dev_server.py --api http://127.0.0.1:8080 --port 3000 --title "Fleet Insight · Core Ultra"
"""
import argparse
import http.client
import json
import os
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "html")


def make_handler(api: str, read_key: str, title: str = "Fleet Insight"):
    target = urllib.parse.urlparse(api)
    cfg = json.dumps({"apiBase": "/api/v1", "readApiKey": read_key, "title": title})

    class Handler(SimpleHTTPRequestHandler):
        # Windows reads MIME types from the registry, where .js is sometimes text/plain.
        extensions_map = {**SimpleHTTPRequestHandler.extensions_map,
                          ".js": "application/javascript", ".css": "text/css",
                          ".html": "text/html", ".svg": "image/svg+xml", ".json": "application/json"}

        def __init__(self, *a, **kw):
            super().__init__(*a, directory=HTML, **kw)

        def do_GET(self):
            if self.path.startswith("/config.js"):
                body = f"window.FLEET_CONFIG = {cfg};".encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path.startswith("/api/"):
                self.proxy()
            else:
                super().do_GET()

        def do_POST(self):
            self.proxy()

        def do_PATCH(self):
            self.proxy()

        def proxy(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            conn = http.client.HTTPConnection(target.hostname, target.port or 80, timeout=3600)
            headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection")}
            try:
                conn.request(self.command, self.path, body=body, headers=headers)
                resp = conn.getresponse()
            except OSError as exc:
                msg = json.dumps({"error": f"Bad Gateway: the dashboard server could not reach the API at "
                                           f"{api} ({type(exc).__name__}). Is it running?"}).encode()
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
                return
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                    self.send_header(k, v)
            stream = resp.getheader("Content-Type", "").startswith("text/event-stream")
            if not stream:
                data = resp.read()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.end_headers()
            try:
                while True:
                    chunk = resp.read1(4096)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *a):
            pass

    return Handler


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8080")
    ap.add_argument("--port", type=int, default=3000)
    ap.add_argument("--host", default="0.0.0.0", help="bind address (127.0.0.1 = this PC only)")
    ap.add_argument("--read-key", default=os.getenv("READ_API_KEY", ""))
    ap.add_argument("--title", default=os.getenv("DASHBOARD_TITLE", "Fleet Insight"))
    a = ap.parse_args()
    print(f"Dashboard on http://localhost:{a.port}  (API {a.api})", flush=True)
    try:
        ThreadingHTTPServer((a.host, a.port), make_handler(a.api, a.read_key, a.title)).serve_forever()
    except KeyboardInterrupt:
        pass
