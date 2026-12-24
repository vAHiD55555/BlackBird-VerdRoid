"""Small HTTP server for the dashboard analyst sidecar (stdlib only).

Routes:
  POST /api/events             receive one event or {"events":[...]} (secret protected)
  POST /api/analyst/run        interpret the next batch now (secret protected)
  GET  /api/analyst/dashboard  latest interpretations + safe layout hint (secret protected)
  GET  /healthz                {"status":"ok"}

Secret header: ``X-BlackBird-Secret`` or ``Authorization: Bearer <secret>``.
If ``ANALYST_SECRET`` is empty, protected routes fail closed (401).
"""
from __future__ import annotations

import hmac
import json
import os
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

from . import analyst
from .analyst import Store

MAX_BODY_BYTES = 262144


def _secret() -> str:
    return os.environ.get("ANALYST_SECRET") or ""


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


def make_handler(store: Store, run_batch: Optional[Callable[..., dict]] = None):
    runner = run_batch or analyst.run_batch

    class Handler(BaseHTTPRequestHandler):
        server_version = "BlackBirdAnalyst/1.0"

        def log_message(self, fmt, *args):  # noqa: A003 - silence by default
            if os.environ.get("ANALYST_VERBOSE") == "1":
                super().log_message(fmt, *args)

        def _json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                return None
            if length <= 0 or length > MAX_BODY_BYTES:
                return None
            try:
                raw = self.rfile.read(length).decode("utf-8", "replace")
                data = json.loads(raw)
            except (ValueError, OSError):
                return None
            return data

        def do_GET(self):  # noqa: N802
            parsed = urlparse(self.path or "")
            path = parsed.path
            if path in ("/healthz", "/health", "/readyz"):
                self._json({"status": "ok", "time": time.time()})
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
            self._json({"ok": False, "error": "not_found"}, 404)

        def do_POST(self):  # noqa: N802
            parsed = urlparse(self.path or "")
            path = parsed.path
            if path not in ("/api/events", "/api/analyst/run"):
                self._json({"ok": False, "error": "not_found"}, 404)
                return
            if not _authorized(self.headers):
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return
            data = self._read_json()
            if data is None:
                self._json({"ok": False, "error": "invalid_json"}, 400)
                return
            if path == "/api/events":
                raw_events = data.get("events") if isinstance(data, dict) else data
                if raw_events is None and isinstance(data, dict):
                    raw_events = [data]
                accepted = store.append_events(raw_events)
                self._json({"ok": True, "accepted": accepted, "stored": store.event_count()})
                return
            try:
                rec = runner(store)
            except Exception as exc:  # noqa: BLE001
                self._json({"ok": False, "error": type(exc).__name__, "detail": traceback.format_exc(limit=2)[-300:]}, 500)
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
