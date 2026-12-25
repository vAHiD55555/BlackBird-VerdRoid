#!/usr/bin/env python3
"""Run the server-2 dashboard + analyst sidecar as its own small process.

One process, one port: receives the single-line log stream from BlackBird Core
(HTTP push) and serves the dashboard, analyst and API itself.

Usage:
    ANALYST_SECRET=... ANALYST_DASHBOARD_PUBLIC=1 python -m services.dashboard_analyst.run
    # or, from the services/dashboard_analyst folder:
    ANALYST_SECRET=... python run.py

Local test without any second server:
    ANALYST_DATA_DIR=/tmp/bb ANALYST_STREAM_FILE=/path/stream.jsonl python -m services.dashboard_analyst.run
    # then open http://127.0.0.1:8099/ (set ANALYST_DASHBOARD_PUBLIC=1)
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE.parent.parent) not in sys.path and (_HERE.parent / "__init__.py").exists():
    sys.path.insert(0, str(_HERE.parent.parent))

try:
    from services.dashboard_analyst.app import AnalystWorker, create_server
    from services.dashboard_analyst.analyst import Store, interval_sec
except ImportError:  # pragma: no cover - run from inside the folder
    from app import AnalystWorker, create_server  # type: ignore
    from analyst import Store, interval_sec  # type: ignore


def replay_stream_file(store: Store, path: str) -> int:
    """One-shot load of a local NDJSON stream file into the store (deduped)."""
    if not path:
        return 0
    target = Path(path).expanduser()
    if not target.is_file():
        return 0
    try:
        lines = [ln for ln in target.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except OSError:
        return 0
    return store.append_stream(lines)


def _tail_loop(store: Store, path: str, stop: threading.Event) -> None:
    """Optional poll of a shared stream file (ANALYST_STREAM_TAIL=1)."""
    while not stop.is_set():
        try:
            replay_stream_file(store, path)
        except Exception:  # noqa: BLE001 - never crash the server
            pass
        stop.wait(2.0)


def main() -> None:
    host = os.environ.get("ANALYST_HOST") or "0.0.0.0"
    try:
        port = int(os.environ.get("ANALYST_PORT") or "8099")
    except ValueError:
        port = 8099
    store = Store(os.environ.get("ANALYST_DATA_DIR") or "var/analyst")
    stream_file = (os.environ.get("ANALYST_STREAM_FILE") or "").strip()
    loaded = replay_stream_file(store, stream_file) if stream_file else 0
    stop_tail = threading.Event()
    if stream_file and (os.environ.get("ANALYST_STREAM_TAIL") or "").strip() == "1":
        threading.Thread(target=_tail_loop, args=(store, stream_file, stop_tail),
                         name="dashboard-stream-tail", daemon=True).start()
    worker = AnalystWorker(store, interval=interval_sec())
    worker.start()
    server = create_server(host, port, data_dir=str(store.dir))
    print(f"dashboard server listening on {host}:{port} data={store.dir} "
          f"stream_replayed={loaded} dashboard_public="
          f"{(os.environ.get('ANALYST_DASHBOARD_PUBLIC') or '') == '1'}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_tail.set()
        worker.stop()
        server.server_close()
        time.sleep(0.1)


if __name__ == "__main__":
    main()
