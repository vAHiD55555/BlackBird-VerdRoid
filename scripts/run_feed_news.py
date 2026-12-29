#!/usr/bin/env python3
"""Standalone news feed process: read RSS/Atom, dedupe, write small JSONL.

Runs alone without the dashboard or price feed. No API keys are needed.
Outputs:
  var/news_feed.jsonl         (deduped small JSONL, newest first)
  var/feed_news_status.json   (small status file)
  GET /healthz on BLACKBIRD_FEED_NEWS_HEALTH_PORT (default 20093)
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from blackbird.live.news_feed import (  # noqa: E402
    NewsFeedReader, default_feeds, iso_utc,
)
from blackbird.live.process_health import (  # noqa: E402
    read_json_file, start_health_server, write_json_atomic,
)

DEFAULT_CYCLE_SECONDS = 300


def _log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [feed-news] {msg}", flush=True)


def _var_base() -> Path:
    raw = (os.environ.get("BLACKBIRD_VAR_DIR") or "").strip()
    return Path(raw) if raw else (ROOT / "var")


def state_file() -> Path:
    raw = (os.environ.get("BLACKBIRD_NEWS_FEED_JSONL") or "").strip()
    return Path(raw) if raw else (_var_base() / "news_feed.jsonl")


def status_file() -> Path:
    raw = (os.environ.get("BLACKBIRD_FEED_NEWS_STATUS") or "").strip()
    return Path(raw) if raw else (_var_base() / "feed_news_status.json")


def health_port() -> int:
    raw = (os.environ.get("BLACKBIRD_FEED_NEWS_HEALTH_PORT")
           or os.environ.get("BLACKBIRD_FEED_NEWS_PORT") or "20093")
    try:
        return int(raw)
    except ValueError:
        return 20093


def run_cycle(reader: NewsFeedReader, now: float | None = None) -> dict:
    now = float(now if now is not None else time.time())
    result = reader.refresh()
    errors = result.get("errors") or []
    ok = bool(result.get("ok"))
    return {
        "service": "feed-news",
        "process": "feed-news",
        "ok": ok,
        "stale": not ok,
        "stale_after_sec": max(600, int(os.environ.get("BLACKBIRD_FEED_NEWS_STALE_SEC", "900") or 900)),
        "paper_only": True,
        "last_update": iso_utc(now),
        "last_update_ts": now,
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "pid": os.getpid(),
        "health_port": health_port(),
        "feeds": list(reader.feeds),
        "sources": result.get("sources") or [],
        "count": int(result.get("total") or 0),
        "new_items": int(result.get("new_items") or 0),
        "items_path": str(reader.state_path),
        "errors": errors,
        "error": "; ".join(f"{e.get('url')}: {e.get('error')}" for e in errors)[:800],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BlackBird standalone news feed")
    parser.add_argument("--once", action="store_true", help="run one cycle and exit")
    args = parser.parse_args(argv)

    try:
        cycle_sec = int(os.environ.get("BLACKBIRD_FEED_NEWS_CYCLE_SECONDS")
                        or os.environ.get("FEED_NEWS_CYCLE_SECONDS")
                        or str(DEFAULT_CYCLE_SECONDS))
    except ValueError:
        cycle_sec = DEFAULT_CYCLE_SECONDS
    cycle_sec = max(10, cycle_sec)

    s_path = status_file()
    start_health_server(health_port(), "feed-news",
                        status_fn=lambda: read_json_file(str(s_path)))
    reader = NewsFeedReader(feeds=default_feeds(), state_path=state_file())
    _log(f"start: feeds={len(reader.feeds)} jsonl={reader.state_path} "
         f"cycle={cycle_sec}s health_port={health_port()}")
    while True:
        now = time.time()
        try:
            record = run_cycle(reader, now=now)
        except Exception:  # never crash the standalone feed
            tb = traceback.format_exc(limit=4)
            record = {
                "service": "feed-news", "process": "feed-news", "ok": False,
                "stale": True, "last_update": iso_utc(now),
                "last_update_ts": now, "pid": os.getpid(),
                "health_port": health_port(), "count": 0,
                "error": tb.strip().splitlines()[-1][:300],
            }
        try:
            write_json_atomic(str(s_path), record)
        except OSError as exc:
            _log(f"cannot write status {s_path}: {exc}")
        _log(f"cycle done: ok={record.get('ok')} count={record.get('count')} "
             f"new={record.get('new_items')} errors={len(record.get('errors') or [])}")
        if args.once:
            return 0 if record.get("ok") else 1
        time.sleep(cycle_sec)


if __name__ == "__main__":
    raise SystemExit(main())
