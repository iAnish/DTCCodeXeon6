#!/usr/bin/env python3
"""
Development server for the dashboard (no Docker, no nginx): serves html/ and
proxies /api/* (including the SSE stream) to the Fleet Insight API.

    python dev_server.py --api http://localhost:8080 --port 3000
"""
import argparse
import http.client
import os
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "html")


def make_handler(api: str, read_key: str):
    target = urllib.parse.urlparse(api)

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=HTML, **kw)

        def do_GET(self):
            if self.path.startswith("/config.js"):
                body = (f'window.FLEET_CONFIG = {{apiBase: "/api/v1", readApiKey: "{read_key}", '
                        f'title: "Fleet Insight"}};').encode()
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
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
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
    ap.add_argument("--read-key", default="")
    a = ap.parse_args()
    print(f"Dashboard on http://localhost:{a.port}  (API {a.api})")
    ThreadingHTTPServer(("0.0.0.0", a.port), make_handler(a.api, a.read_key)).serve_forever()
