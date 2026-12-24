"""Non-blocking forwarder of the BlackBird single-line log stream to server 2.

Env-gated: ``BLACKBIRD_ANALYST_URL`` (or ``BLACKBIRD_DASHBOARD_URL``) and
``BLACKBIRD_ANALYST_SECRET``.  Every event becomes one canonical stream line
(unique ``id`` + UTC ``time``, see ``log_stream``).  The line is appended to
the local stream file first, then queued (bounded queue, daemon worker, short
timeout).  A full queue or a failed POST only drops the remote copy; trading
and logging never wait.
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
import urllib.request
from typing import Callable, Optional

MAX_QUEUE = 200
DEFAULT_TIMEOUT = 0.8

_QUEUE: "queue.Queue[dict]" = queue.Queue(maxsize=MAX_QUEUE)
_WORKER: Optional[threading.Thread] = None
_LOCK = threading.Lock()
_SENDER: Optional[Callable[[dict], bool]] = None


def url() -> str:
    raw = (os.environ.get("BLACKBIRD_DASHBOARD_URL") or "").strip()
    if not raw:
        raw = os.environ.get("BLACKBIRD_ANALYST_URL") or ""
    return raw.strip().rstrip("/")


def secret() -> str:
    return os.environ.get("BLACKBIRD_ANALYST_SECRET") or ""


def timeout() -> float:
    try:
        value = float(os.environ.get("BLACKBIRD_ANALYST_TIMEOUT") or DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT
    return max(0.1, min(5.0, value))


def enabled() -> bool:
    return bool(url())


def _event_from_record(rec: dict, line: str) -> dict:
    return {
        "ts": rec["ts"],
        "kind": rec["kind"],
        "data": rec["data"],
        "id": rec["id"],
        "time": rec["time"],
        "source": rec["source"],
        "level": rec["level"],
        "meaning": rec["meaning"],
        "line": line,
    }


def _post(event: dict) -> bool:
    base = url()
    if not base:
        return False
    lines = [event["line"]] if isinstance(event.get("line"), str) and event["line"] else []
    body = json.dumps({"events": [event], "lines": lines},
                      ensure_ascii=False, default=str).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-BlackBird-Secret": secret(),
        "User-Agent": "BlackBird-Core/log-stream",
    }
    req = urllib.request.Request(base + "/api/events", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout()) as resp:
            return 200 <= int(resp.status) < 300
    except Exception:  # noqa: BLE001 - drop on any failure
        return False


def _run() -> None:
    while True:
        event = _QUEUE.get()
        try:
            sender = _SENDER or _post
            sender(event)
        except Exception:  # noqa: BLE001
            pass
        finally:
            _QUEUE.task_done()


def _ensure_worker() -> None:
    global _WORKER
    with _LOCK:
        if _WORKER is None or not _WORKER.is_alive():
            _WORKER = threading.Thread(
                target=_run, name="blackbird-analyst-forward", daemon=True
            )
            _WORKER.start()


def _enqueue(event: dict) -> bool:
    try:
        _ensure_worker()
        try:
            _QUEUE.put_nowait(event)
        except queue.Full:
            return False
        return True
    except Exception:  # noqa: BLE001
        return False


def forward_record(rec: dict) -> bool:
    """Queue one already-built canonical stream record (never raises/blocks)."""
    try:
        if not isinstance(rec, dict):
            return False
        from . import log_stream
        clean = log_stream.parse_line(rec)
        if clean is None:
            return False
        if not enabled():
            return False
        return _enqueue(_event_from_record(clean, log_stream.to_line(clean)))
    except Exception:  # noqa: BLE001
        return False


def forward_event(kind: str, data: Optional[dict] = None, *,
                  ts: Optional[float] = None) -> bool:
    """Build one stream line, keep it locally, then queue the remote copy.

    Never raises or blocks.  Returns False when no second-server URL is set.
    """
    try:
        from . import log_stream
        rec = log_stream.format_record(kind, data if isinstance(data, dict) else {},
                                       source="core", ts=ts)
        line = log_stream.to_line(rec)
        log_stream.append_line(line)
        if not enabled():
            return False
        return _enqueue(_event_from_record(rec, line))
    except Exception:  # noqa: BLE001
        return False


def queue_size() -> int:
    return _QUEUE.qsize()


def pending_count() -> int:
    return int(_QUEUE.unfinished_tasks)


def drain(wait_sec: float = 2.0) -> bool:
    deadline = time.time() + max(0.0, float(wait_sec))
    while _QUEUE.unfinished_tasks > 0 and time.time() < deadline:
        time.sleep(0.01)
    return _QUEUE.unfinished_tasks == 0


def reset_for_tests() -> None:
    global _SENDER
    _SENDER = None
    while True:
        try:
            _QUEUE.get_nowait()
            _QUEUE.task_done()
        except queue.Empty:
            break


__all__ = [
    "enabled", "url", "secret", "timeout", "forward_event", "forward_record",
    "queue_size", "pending_count", "drain", "MAX_QUEUE", "reset_for_tests",
]
