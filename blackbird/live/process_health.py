"""Small /healthz server shared by the standalone feed processes.

Each feed process runs its own HTTP health listener on its own port. The
handler only reads the process status file/closure and never fetches market
or news data.
"""

from __future__ import annotations

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable


def iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def write_json_atomic(path, record: dict) -> None:
    path = str(path)
    tmp = path + ".tmp"
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(record, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def read_json_file(path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def health_payload(service: str, status_fn: Callable[[], dict] | None = None) -> dict:
    st = {}
    if status_fn is not None:
        try:
            st = status_fn() or {}
        except Exception as exc:  # health must still answer
            st = {"error": f"{type(exc).__name__}: {exc}"}
    stale = bool(st.get("stale")) or not bool(st.get("ok", True))
    return {
        "status": "ok" if not stale else "degraded",
        "service": service,
        "process": service,
        "at": iso_now(),
        "pid": os.getpid(),
        "last_update": st.get("last_update"),
        "last_update_ts": st.get("last_update_ts"),
        "stale": stale,
        "ok": bool(st.get("ok", True)),
        "error": st.get("error") or st.get("last_error") or "",
        "source": st.get("source"),
    }


def start_health_server(port: int, service: str,
                        status_fn: Callable[[], dict] | None = None,
                        host: str = "0.0.0.0") -> ThreadingHTTPServer | None:
    """Start a daemon HTTP server with GET /healthz and /status."""
    try:
        port = int(port)
    except (TypeError, ValueError):
        return None
    if port <= 0:
        return None

    class Handler(BaseHTTPRequestHandler):
        server_version = "BlackBirdFeed/1.0"

        def log_message(self, fmt, *args):  # quiet by default
            if os.environ.get("BLACKBIRD_QUIET", "1") != "1":
                super().log_message(fmt, *args)

        def do_GET(self):  # noqa: N802
            path = (self.path or "").split("?", 1)[0]
            if path not in ("/healthz", "/health", "/status"):
                body = json.dumps({"ok": False, "error": "not found"}).encode("utf-8")
                self.send_response(404)
            else:
                body = json.dumps(health_payload(service, status_fn),
                                  ensure_ascii=False, default=str).encode("utf-8")
                self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

    try:
        httpd = ThreadingHTTPServer((host, port), Handler)
    except OSError as exc:
        print(f"[{service}] health server failed on {host}:{port}: {exc}", flush=True)
        return None
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True,
                              name=f"{service}-health")
    thread.start()
    return httpd
