"""Non-blocking forwarder of important BlackBird events to the analyst sidecar.

Env-gated: ``BLACKBIRD_ANALYST_URL`` (base URL) and ``BLACKBIRD_ANALYST_SECRET``.
Events go into a bounded queue and a daemon worker posts them with a short
timeout. A full queue or a failed POST drops the event; trading never waits.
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
    return (os.environ.get("BLACKBIRD_ANALYST_URL") or "").strip().rstrip("/")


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


def _post(event: dict) -> bool:
    base = url()
    if not base:
        return False
    body = json.dumps({"events": [event]}, ensure_ascii=False, default=str).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-BlackBird-Secret": secret(),
        "User-Agent": "BlackBird-Core/analyst-forward",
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


def forward_event(kind: str, data: Optional[dict] = None, *,
                  ts: Optional[float] = None) -> bool:
    """Queue one event for the analyst sidecar. Never raises or blocks."""
    try:
        if not enabled():
            return False
        event = {
            "ts": float(time.time() if ts is None else ts),
            "kind": str(kind or "event")[:64],
            "data": data if isinstance(data, dict) else {},
        }
        _ensure_worker()
        try:
            _QUEUE.put_nowait(event)
        except queue.Full:
            return False
        return True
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
    "enabled", "url", "secret", "timeout", "forward_event",
    "queue_size", "pending_count", "drain", "MAX_QUEUE", "reset_for_tests",
]
