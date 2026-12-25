"""HTTP server for the server-2 dashboard + analyst sidecar (stdlib only).

Server 2 receives the complete single-line log stream from BlackBird Core,
stores it, runs the analyst and serves the dashboard itself on ONE process /
ONE port.

Routes:
  GET  /                         dashboard page (static HTML, strict CSP)
  GET  /dashboard, /logs         same dashboard page
  GET  /static/<name>            dashboard.css/js + fixed semantic.css/js
  GET  /api/dashboard            full data tree from the stream + analysis
  GET  /api/log/recent?limit=N   newest stream lines (secret protected)
  GET  /api/log/tree             persistent source→kind data tree (secret protected)
  POST /api/log/ingest           ingest stream lines: JSON {"lines":[...]},
                                 JSON array, or raw NDJSON body (secret protected)
  POST /api/events               accept {"events":[...], "lines":[...]} (secret protected)
  POST /api/analyst/run          interpret the next batch now (secret protected)
  GET  /api/analyst/dashboard    latest interpretations + safe layout (secret protected)
  GET  /healthz                  {"status":"ok"}

Secret header: ``X-BlackBird-Secret`` or ``Authorization: Bearer <secret>``.
Protected routes fail closed (401) when ``ANALYST_SECRET`` is empty.
``ANALYST_DASHBOARD_PUBLIC=1`` opens only read-only ``GET /api/dashboard`` for
a private/DMZ panel; ingest/analyst routes always need the secret.
"""
from __future__ import annotations

import hmac
import json
import os
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

from . import analyst
from . import dashboard as dashboard_builder
from .analyst import Store

MAX_BODY_BYTES = 262144
MAX_STREAM_BYTES = 1048576
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; "
       "img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'")

_HERE = Path(__file__).resolve().parent
_SIDE_STATIC = _HERE / "static"
_SHARED_STATIC = _HERE.parents[1] / "dashboard" / "static"

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}


def _secret() -> str:
    return os.environ.get("ANALYST_SECRET") or ""


def _dashboard_public() -> bool:
    return (os.environ.get("ANALYST_DASHBOARD_PUBLIC") or "").strip() == "1"


def _authorized(headers) -> bool:
    expected = _secret()
    if not expected:
        return False
    given = headers.get("X-BlackBird-Secret") or ""
    if not given:
        auth = headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            given = auth[7:].strip()
    if not given:
        return False
    return hmac.compare_digest(str(given), expected)


def _static_file(name: str) -> Optional[Path]:
    """Whitelisted static files only; no path traversal."""
    if not isinstance(name, str) or "/" in name or "\\" in name or ".." in name:
        return None
    allowed = {
        "dashboard.css": _SIDE_STATIC / "dashboard.css",
        "dashboard.js": _SIDE_STATIC / "dashboard.js",
        "semantic.css": _SHARED_STATIC / "semantic.css",
        "semantic.js": _SHARED_STATIC / "semantic.js",
        "logo.svg": _SHARED_STATIC / "logo.svg",
    }
    path = allowed.get(name)
    return path if path is not None and path.is_file() else None


def _parse_ingest(data, raw_text: Optional[str] = None) -> Optional[list]:
    """Return a list of raw line items from JSON or NDJSON, else None."""
    if isinstance(data, dict):
        lines = data.get("lines")
        if isinstance(lines, (list, str, dict)):
            return lines if isinstance(lines, list) else [lines]
        if isinstance(data.get("line"), str):
            return [data["line"]]
        # A single canonical stream record posted as a JSON object.
        if "id" in data and "kind" in data and "ts" in data:
            return [data]
        return None
    if isinstance(data, list):
        return data
    if isinstance(raw_text, str) and raw_text.strip():
        return [ln for ln in raw_text.splitlines() if ln.strip()]
    return None


def make_handler(store: Store, run_batch: Optional[Callable[..., dict]] = None):
    runner = run_batch or analyst.run_batch

    class Handler(BaseHTTPRequestHandler):
        server_version = "BlackBirdDashboard/2.0"

        def log_message(self, fmt, *args):  # noqa: A003 - silence by default
            if os.environ.get("ANALYST_VERBOSE") == "1":
                super().log_message(fmt, *args)

        def _send_bytes(self, body: bytes, ctype: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self._send_bytes(body, "application/json; charset=utf-8", status)

        def _read_raw(self, limit: int = MAX_BODY_BYTES) -> Optional[str]:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                return None
            if length < 0 or length > limit:
                return None
            if length == 0:
                return ""
            try:
                return self.rfile.read(length).decode("utf-8", "replace")
            except OSError:
                return None

        def _read_json(self):
            raw = self._read_raw(MAX_BODY_BYTES)
            if not raw:
                return None
            try:
                return json.loads(raw)
            except ValueError:
                return None

        def _serve_page(self) -> None:
            path = _SIDE_STATIC / "dashboard.html"
            if not path.is_file():
                self._json({"ok": False, "error": "dashboard_page_missing"}, 404)
                return
            self._send_bytes(path.read_bytes(), _CONTENT_TYPES[".html"])

        def do_GET(self):  # noqa: N802
            parsed = urlparse(self.path or "")
            path = parsed.path
            if path in ("/healthz", "/health", "/readyz"):
                self._json({"status": "ok", "time": time.time(),
                            "stream_stored": store.stream_count()})
                return
            if path in ("/", "/dashboard", "/dashboard/", "/logs", "/logs/", "/index.html"):
                self._serve_page()
                return
            if path.startswith("/static/"):
                target = _static_file(path[len("/static/"):])
                if target is None:
                    self._json({"ok": False, "error": "not_found"}, 404)
                    return
                ctype = _CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
                self._send_bytes(target.read_bytes(), ctype)
                return
            if path == "/api/analyst/dashboard":
                if not _authorized(self.headers):
                    self._json({"ok": False, "error": "unauthorized"}, 401)
                    return
                try:
                    limit = int((parse_qs(parsed.query).get("limit") or ["5"])[0])
                except (TypeError, ValueError):
                    limit = 5
                try:
                    payload = analyst.dashboard_payload(store, limit=limit)
                except Exception:  # noqa: BLE001
                    payload = {"ok": False, "available": False, "error": "internal_error",
                               "interpretations": [], "layout": None}
                self._json(payload)
                return
            if path == "/api/dashboard":
                if not (_dashboard_public() or _authorized(self.headers)):
                    self._json({"ok": False, "error": "unauthorized"}, 401)
                    return
                try:
                    limit = int((parse_qs(parsed.query).get("limit") or ["200"])[0])
                except (TypeError, ValueError):
                    limit = 200
                try:
                    payload = dashboard_builder.build_dashboard(store, limit=limit)
                except Exception as exc:  # noqa: BLE001
                    self._json({"ok": False, "available": False, "error": type(exc).__name__}, 500)
                    return
                self._json(payload)
                return
            if path in ("/api/log/recent", "/api/log/tree"):
                if not _authorized(self.headers):
                    self._json({"ok": False, "error": "unauthorized"}, 401)
                    return
                if path == "/api/log/tree":
                    self._json({"ok": True, "tree": store.stream.tree()})
                    return
                try:
                    limit = int((parse_qs(parsed.query).get("limit") or ["200"])[0])
                except (TypeError, ValueError):
                    limit = 200
                rows = store.stream.read_lines(limit=max(1, min(500, limit)))
                self._json({"ok": True, "lines": rows, "count": store.stream_count()})
                return
            self._json({"ok": False, "error": "not_found"}, 404)

        def do_POST(self):  # noqa: N802
            parsed = urlparse(self.path or "")
            path = parsed.path
            if path not in ("/api/events", "/api/log/ingest", "/api/analyst/run"):
                self._json({"ok": False, "error": "not_found"}, 404)
                return
            if not _authorized(self.headers):
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return
            if path == "/api/log/ingest":
                raw = self._read_raw(MAX_STREAM_BYTES)
                if raw is None:
                    self._json({"ok": False, "error": "invalid_body"}, 400)
                    return
                text = raw.strip()
                data = None
                if text.startswith("{") or text.startswith("["):
                    try:
                        data = json.loads(text)
                    except ValueError:
                        data = None
                if not text:
                    items = []
                else:
                    items = _parse_ingest(data, raw_text=raw if data is None else None)
                if items is None:
                    self._json({"ok": False, "error": "invalid_stream"}, 400)
                    return
                try:
                    accepted = store.append_stream(items)
                except Exception as exc:  # noqa: BLE001
                    self._json({"ok": False, "error": type(exc).__name__}, 500)
                    return
                self._json({"ok": True, "accepted": accepted,
                            "stored": store.stream_count(),
                            "tree": store.stream.tree()})
                return
            data = self._read_json()
            if data is None:
                self._json({"ok": False, "error": "invalid_json"}, 400)
                return
            if path == "/api/events":
                raw_events = data.get("events") if isinstance(data, dict) else data
                if raw_events is None and isinstance(data, dict) and "lines" not in data:
                    raw_events = [data]
                accepted = store.append_events(raw_events)
                line_items = data.get("lines") if isinstance(data, dict) else None
                lines_accepted = store.append_stream(line_items) if line_items is not None else 0
                self._json({"ok": True, "accepted": accepted,
                            "lines_accepted": lines_accepted,
                            "stored": store.event_count(),
                            "stream_stored": store.stream_count()})
                return
            try:
                rec = runner(store)
            except Exception as exc:  # noqa: BLE001
                self._json({"ok": False, "error": type(exc).__name__,
                            "detail": traceback.format_exc(limit=2)[-300:]}, 500)
                return
            self._json({"ok": True, "interpretation": rec})

    return Handler


def create_server(host: str = "0.0.0.0", port: int = 8099,
                  data_dir: Optional[str] = None,
                  run_batch: Optional[Callable[..., dict]] = None) -> ThreadingHTTPServer:
    store = Store(data_dir or os.environ.get("ANALYST_DATA_DIR") or "var/analyst")
    handler = make_handler(store, run_batch=run_batch)
    return ThreadingHTTPServer((host, int(port)), handler)


class AnalystWorker(threading.Thread):
    """Periodic batch loop; runs in its own daemon thread."""

    def __init__(self, store: Store, run_batch: Optional[Callable[..., dict]] = None,
                 interval: Optional[float] = None):
        super().__init__(name="dashboard-analyst-worker", daemon=True)
        self.store = store
        self.run_batch = run_batch or analyst.run_batch
        self.interval = interval if interval is not None else analyst.interval_sec()
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def tick(self) -> Optional[dict]:
        try:
            return self.run_batch(self.store)
        except Exception:  # noqa: BLE001
            return None

    def run(self) -> None:
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self.interval)


__all__ = ["create_server", "make_handler", "AnalystWorker", "Store"]
