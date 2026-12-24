#!/usr/bin/env python3
"""Run the dashboard analyst sidecar as its own small process.

Usage:
    ANALYST_SECRET=... python -m services.dashboard_analyst.run
    # or, from the services/dashboard_analyst folder:
    ANALYST_SECRET=... python run.py
"""
from __future__ import annotations

import os
import sys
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


def main() -> None:
    host = os.environ.get("ANALYST_HOST") or "0.0.0.0"
    try:
        port = int(os.environ.get("ANALYST_PORT") or "8099")
    except ValueError:
        port = 8099
    store = Store(os.environ.get("ANALYST_DATA_DIR") or "var/analyst")
    worker = AnalystWorker(store, interval=interval_sec())
    worker.start()
    server = create_server(host, port, data_dir=str(store.dir))
    print(f"dashboard analyst listening on {host}:{port} data={store.dir}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        worker.stop()
        server.server_close()
        time.sleep(0.1)


if __name__ == "__main__":
    main()
