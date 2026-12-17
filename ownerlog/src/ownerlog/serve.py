"""V1: serve the owner export files to the web/ dev server (plan §5.2).

    ownerlog serve [--port 8766]

- Binds 127.0.0.1 only. The web/ dev server proxies /owner-data/* to it (same origin for the
  browser; no CORS header is sent, so no other site can read it from the browser).
- GET only, JSON only, from <data>/exports/ only. No raw record is served.
- /owner-data/index.json lists the map generations and windows with their as-of time.
"""
from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PREFIX = "/owner-data/"
SAFE = re.compile(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*\.json$")


def index(exports: Path) -> dict:
    gens = []
    for g in sorted(p for p in exports.glob("*") if p.is_dir() and not p.name.startswith(".")):
        windows = []
        for w in ("24h", "7d", "30d", "all"):
            s = g / w / "summary.json"
            if s.exists():
                sm = json.loads(s.read_text())
                windows.append({"window": w, "asof": sm["asof"], "records": sm["records"]})
        gens.append({"generation": g.name, "windows": windows})
    return {"format": "ownerlog-index", "version": 1, "generations": gens}


def resolve(exports: Path, url_path: str) -> Path | None:
    """The export file for a request path, or None (bad, outside, missing, not JSON)."""
    if not url_path.startswith(PREFIX):
        return None
    rel = url_path[len(PREFIX):]
    if not SAFE.match(rel) or any(part in ("..", ".") or part.startswith(".") for part in rel.split("/")):
        return None
    f = (exports / rel).resolve()
    root = exports.resolve()
    if root not in f.parents or not f.is_file():
        return None
    return f


def make_handler(exports: Path):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ownerlog"
        sys_version = ""

        def log_message(self, fmt, *args):     # no request paths (request ids) in the terminal
            pass

        def _send(self, code: int, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == PREFIX + "index.json":
                return self._send(200, json.dumps(index(exports)).encode())
            f = resolve(exports, path)
            if f is None:
                return self._send(404, b'{"error":"not_found"}')
            return self._send(200, f.read_bytes())

        def _refuse(self):
            self._send(405, b'{"error":"method_not_allowed"}')

        do_POST = do_PUT = do_DELETE = do_PATCH = _refuse

    return Handler


def serve(data: Path, port: int) -> None:
    exports = data / "exports"
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(exports))
    print(f"serving the owner exports on http://127.0.0.1:{port}{PREFIX} (loopback only); Ctrl-C stops")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
