"""Reader for persisted BlackBird engine state.

The dashboard must never invent market/trading numbers when the engine has
written state files.  This module reads those files and reports whether they
are present, parseable and fresh.  It does not start the engine or change any
trading state.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import LiveConfig


def _var_dir(cfg: Optional[LiveConfig] = None,
             var_dir: Optional[Path] = None) -> Path:
    if var_dir is not None:
        return Path(var_dir)
    if cfg is not None:
        return Path(cfg.var_dir)
    cfg = LiveConfig.from_env()
    return Path(cfg.var_dir)


def _read_json(path: Path, errors: List[str], label: str):
    """Return (data, ok, reason).  Never raises."""
    if not path.exists():
        return None, False, "missing"
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        errors.append(f"{label}: cannot read ({exc})")
        return None, False, "unreadable"
    if not raw.strip():
        errors.append(f"{label}: empty")
        return None, False, "empty"
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        errors.append(f"{label}: invalid json ({exc})")
        return None, False, "invalid"
    if not isinstance(data, dict):
        errors.append(f"{label}: not a json object")
        return None, False, "invalid"
    return data, True, "ok"

def read_engine_state(var_dir=None, cfg=None) -> Dict[str, Any]:
    """Read persisted engine state without mutating anything.

    ``available`` is True only when ``engine_status.json`` exists and parses
    as a JSON object.  Missing/empty/invalid files are reported in ``errors``;
    they are never replaced with synthetic or invented values.
    """
    cfg = cfg if cfg is not None else None
    if cfg is None and var_dir is None:
        cfg = LiveConfig.from_env()
    base = _var_dir(cfg, var_dir)

    errors: List[str] = []
    status_path = base / "engine_status.json"
    broker_path = base / "broker_paper.json"
    state_path = base / "live_state.json"
    journal_dir = base / "journal"

    status, status_ok, status_reason = _read_json(status_path, errors, "engine_status.json")
    broker, broker_ok, broker_reason = _read_json(broker_path, errors, "broker_paper.json")
    live_state, live_ok, live_reason = _read_json(state_path, errors, "live_state.json")

    journal_entries: List[Dict[str, Any]] = []
    journal_ok = True
    if journal_dir.exists():
        for path in sorted(journal_dir.glob("*.jsonl")):
            if path.stat().st_size == 0:
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError as exc:
                errors.append(f"{path.name}: cannot read ({exc})")
                journal_ok = False
                continue
            for line_no, line in enumerate(lines, 1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except (json.JSONDecodeError, ValueError) as exc:
                    errors.append(f"{path.name}:{line_no}: invalid json ({exc})")
                    journal_ok = False
                    continue
                if not isinstance(item, dict):
                    errors.append(f"{path.name}:{line_no}: not a json object")
                    journal_ok = False
                    continue
                item = dict(item)
                item.setdefault("core", path.stem)
                journal_entries.append(item)
    else:
        # A missing journal directory is not an error for a fresh engine.
        pass

    snapshot: Dict[str, Any] = {}
    if status_ok and isinstance(status.get("snapshot"), dict):
        snapshot = status["snapshot"]

    ts = snapshot.get("ts")
    now = time.time()
    age_seconds = None
    if isinstance(ts, (int, float)):
        age_seconds = max(0.0, now - float(ts))
    stale_after = snapshot.get("stale_seconds", 180)
    if not isinstance(stale_after, (int, float)) or stale_after <= 0:
        stale_after = 180
    fresh = age_seconds is not None and age_seconds <= float(stale_after)

    return {
        "available": bool(status_ok),
        "var_dir": str(base),
        "status_file_exists": status_path.exists(),
        "broker_file_exists": broker_path.exists(),
        "live_state_file_exists": state_path.exists(),
        "journal_dir_exists": journal_dir.exists(),
        "errors": errors,
        "engine_status": status if status_ok else None,
        "engine_status_reason": status_reason,
        "broker": broker if broker_ok else None,
        "broker_reason": broker_reason,
        "live_state": live_state if live_ok else None,
        "live_state_reason": live_reason,
        "journal_entries": journal_entries,
        "journal_count": len(journal_entries),
        "journal_recent": journal_entries[-40:],
        "journal_ok": bool(journal_ok),
        "fresh": bool(fresh),
        "age_seconds": age_seconds,
        "stale_after_seconds": float(stale_after),
        "mode": str(snapshot.get("mode", getattr(cfg, "mode", "paper"))),
        "feed": snapshot.get("feed"),
        "feed_live": snapshot.get("feed_live"),
        "feed_last_tick_at": snapshot.get("feed_last_tick_at"),
        "feed_last_error": snapshot.get("feed_last_error"),
        "feed_stale": snapshot.get("feed_stale"),
        "feed_sources": snapshot.get("feed_sources"),
        "price": snapshot.get("price"),
        "symbol": snapshot.get("symbol", getattr(cfg, "symbol", "BTCUSDT")),
        "last_cycle_at": status.get("at") if status_ok else None,
        "last_error": ((status.get("error") or "").strip() if status_ok else None) or None,
        "executed": status.get("executed") if status_ok else None,
        "cycle_seconds": status.get("seconds") if status_ok else None,
        "trend_agrees": snapshot.get("trend_agrees"),
        "has_position": snapshot.get("has_position"),
        "stop_price": snapshot.get("stop_price"),
        "target_price": snapshot.get("target_price"),
        "rr": snapshot.get("rr"),
        "equity": snapshot.get("equity"),
        "cycles": snapshot.get("cycles"),
        "drawdown_pct": snapshot.get("drawdown_pct"),
        "max_drawdown_pct": snapshot.get("max_drawdown_pct"),
        "kill_switch": snapshot.get("kill_switch"),
        "trades_today": snapshot.get("trades_today"),
        "max_trades_day": snapshot.get("max_trades_day"),
        "cooldown_ok": snapshot.get("cooldown_ok"),
        "cost_bp": snapshot.get("cost_bp"),
        "atr_bp": snapshot.get("atr_bp"),
        "edge_bp": snapshot.get("edge_bp"),
        "closed_trades": snapshot.get("closed_trades"),
    }
