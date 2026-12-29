"""Read-only process status for the split feed/dashboard architecture."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Optional

from .process_health import read_json_file

ROOT = Path(__file__).resolve().parents[2]

STATUS_FILES = {
    "dashboard": "dashboard_status.json",
    "feed_prices": "feed_prices_status.json",
    "feed_news": "feed_news_status.json",
}


def var_dir(root: Optional[Path] = None) -> Path:
    if root is not None:
        return Path(root)
    raw = (os.environ.get("BLACKBIRD_VAR_DIR") or "").strip()
    return Path(raw) if raw else (ROOT / "var")


def status_path(kind: str, root: Optional[Path] = None) -> Path:
    env_key = {
        "dashboard": "BLACKBIRD_DASHBOARD_STATUS",
        "feed_prices": "BLACKBIRD_FEED_PRICES_STATUS",
        "feed_news": "BLACKBIRD_FEED_NEWS_STATUS",
    }.get(kind)
    if env_key and os.environ.get(env_key):
        return Path(os.environ[env_key])
    return var_dir(root) / STATUS_FILES[kind]


def _iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts)))
    except (TypeError, ValueError, OverflowError):
        return None


def _ts_of(record: dict) -> Optional[float]:
    for key in ("last_update_ts", "processed_at_ts", "updated_at_ts"):
        val = record.get(key)
        if isinstance(val, (int, float)):
            return float(val)
    raw = record.get("last_update") or record.get("processed_at")
    if raw:
        try:
            from datetime import datetime
            return datetime.fromisoformat(
                str(raw).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def describe_process(kind: str, root: Optional[Path] = None,
                     now: Optional[float] = None,
                     max_age_sec: Optional[float] = None) -> dict:
    now = float(now if now is not None else time.time())
    path = status_path(kind, root)
    rec = read_json_file(path)
    last_ts = _ts_of(rec)
    age = None if last_ts is None else max(0.0, now - last_ts)
    limit = max_age_sec
    if limit is None:
        raw_limit = rec.get("stale_after_sec")
        limit = float(raw_limit) if isinstance(raw_limit, (int, float)) and raw_limit > 0 else 300.0
    exists = path.exists()
    stale = (not exists) or last_ts is None or age is None or age > limit
    ok = bool(rec.get("ok", exists and not stale)) and not stale
    last_update = rec.get("last_update") or _iso(last_ts)
    return {
        "name": kind,
        "service": rec.get("service") or kind,
        "status_file": str(path),
        "status_file_exists": bool(exists),
        "ok": bool(ok),
        "alive": bool(exists and rec.get("ok", True) and not stale),
        "stale": bool(stale),
        "last_update": last_update,
        "last_update_ts": last_ts,
        "age_seconds": None if age is None else round(age, 3),
        "stale_after_sec": limit,
        "source": rec.get("source"),
        "error": rec.get("error") or rec.get("last_error") or "",
        "pid": rec.get("pid"),
        "health_port": rec.get("health_port"),
        "count": rec.get("count"),
    }


def process_statuses(root: Optional[Path] = None,
                     now: Optional[float] = None,
                     dashboard_override: Optional[dict] = None) -> dict:
    """Return one page section with the three process statuses."""
    now = float(now if now is not None else time.time())
    dash = dashboard_override or describe_process("dashboard", root, now=now)
    prices = describe_process("feed_prices", root, now=now)
    news = describe_process("feed_news", root, now=now)
    items = [dash, prices, news]
    return {
        "ok": all(bool(p.get("ok")) for p in items),
        "generated_at": now,
        "count": len(items),
        "items": items,
        "processes": items,
        "dashboard": dash,
        "feed_prices": prices,
        "feed_news": news,
        "note": "split dashboard/feeds: each process writes its own status file",
    }
