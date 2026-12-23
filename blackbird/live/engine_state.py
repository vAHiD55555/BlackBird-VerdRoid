"""Reader for persisted BlackBird engine state.

The dashboard must never invent market/trading numbers when the engine has
written state files.  This module reads those files and reports whether they
are present, parseable and fresh.  It does not start the engine or change any
trading state.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import LiveConfig

# The dashboard polls several endpoints in parallel and every poll reads the
# engine state.  Journal files grow all day, so we never load them whole:
# only the last lines are parsed and the line count is taken from a cached
# scan of the file.  Results are cached until a file changes (size+mtime).
JOURNAL_TAIL_LINES = 400
_JOURNAL_CACHE: Dict[str, Tuple[int, int, int, List[Dict[str, Any]], bool, List[str]]] = {}
_JOURNAL_CACHE_LOCK = threading.Lock()
_JOURNAL_CACHE_MAX = 40
_STATE_CACHE: Dict[str, Tuple[Any, Dict[str, Any]]] = {}
_STATE_CACHE_LOCK = threading.Lock()
_STATE_CACHE_MAX = 8


def _journal_signature(path: Path):
    st = path.stat()
    return st.st_size, st.st_mtime_ns


def _read_journal_tail(path: Path, max_lines: int = JOURNAL_TAIL_LINES):
    """Return (line_count, tail_entries, ok, errors) for one jsonl journal."""
    key = str(path)
    try:
        size, mtime_ns = _journal_signature(path)
    except OSError as exc:
        return 0, [], False, [f"{path.name}: cannot read ({exc})"]
    with _JOURNAL_CACHE_LOCK:
        hit = _JOURNAL_CACHE.get(key)
    if hit is not None and hit[0] == size and hit[1] == mtime_ns:
        return hit[2], hit[3], hit[4], hit[5]

    count = 0
    tail_bytes = b""
    try:
        with path.open("rb") as fh:
            chunk = fh.read(1 << 20)
            while chunk:
                count += chunk.count(b"\n")
                chunk = fh.read(1 << 20)
        if size > 0:
            with path.open("rb") as fh:
                fh.seek(size - 1)
                if fh.read(1) != b"\n":
                    count += 1
        block = 65536
        while True:
            start = max(0, size - block)
            with path.open("rb") as fh:
                fh.seek(start)
                data = fh.read(size - start)
            lines = data.splitlines()
            if start > 0:
                lines = lines[1:]
            if len(lines) >= max_lines or start == 0:
                tail_bytes = b"\n".join(lines[-max_lines:])
                break
            block *= 2
    except OSError as exc:
        return 0, [], False, [f"{path.name}: cannot read ({exc})"]

    entries: List[Dict[str, Any]] = []
    errors: List[str] = []
    ok = True
    first_line_no = max(1, count - max_lines + 1)
    for offset, line in enumerate(tail_bytes.splitlines()):
        if not line.strip():
            continue
        try:
            item = json.loads(line.decode("utf-8"))
        except (json.JSONDecodeError, ValueError, UnicodeDecodeError) as exc:
            errors.append(f"{path.name}:{first_line_no + offset}: invalid json ({exc})")
            ok = False
            continue
        if not isinstance(item, dict):
            errors.append(f"{path.name}:{first_line_no + offset}: not a json object")
            ok = False
            continue
        item = dict(item)
        item.setdefault("core", path.stem)
        entries.append(item)

    with _JOURNAL_CACHE_LOCK:
        if len(_JOURNAL_CACHE) >= _JOURNAL_CACHE_MAX and key not in _JOURNAL_CACHE:
            _JOURNAL_CACHE.pop(next(iter(_JOURNAL_CACHE)), None)
        _JOURNAL_CACHE[key] = (size, mtime_ns, count, entries, ok, errors)
    return count, entries, ok, errors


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

    Results are cached until one of the watched files changes, so parallel
    dashboard polls do not re-parse the same state again and again.
    """
    cfg = cfg if cfg is not None else None
    if cfg is None and var_dir is None:
        cfg = LiveConfig.from_env()
    base = _var_dir(cfg, var_dir)
    key = str(base)
    sig = _state_signature(base)
    with _STATE_CACHE_LOCK:
        hit = _STATE_CACHE.get(key)
    if hit is not None and hit[0] == sig:
        return hit[1]
    result = _read_engine_state(base, cfg)
    with _STATE_CACHE_LOCK:
        if len(_STATE_CACHE) >= _STATE_CACHE_MAX and key not in _STATE_CACHE:
            _STATE_CACHE.pop(next(iter(_STATE_CACHE)), None)
        _STATE_CACHE[key] = (sig, result)
    return result


def _state_signature(base: Path):
    parts: List[Any] = []
    for name in ("engine_status.json", "broker_paper.json", "live_state.json"):
        try:
            parts.append(_journal_signature(base / name))
        except OSError:
            parts.append(None)
    journal_parts: List[Any] = []
    journal_dir = base / "journal"
    try:
        for path in sorted(journal_dir.glob("*.jsonl")):
            try:
                journal_parts.append((path.name, _journal_signature(path)))
            except OSError:
                journal_parts.append((path.name, None))
    except OSError:
        pass
    return (tuple(parts), tuple(journal_parts))


def _read_engine_state(base: Path, cfg: Optional[LiveConfig]) -> Dict[str, Any]:

    errors: List[str] = []
    status_path = base / "engine_status.json"
    broker_path = base / "broker_paper.json"
    state_path = base / "live_state.json"
    journal_dir = base / "journal"

    status, status_ok, status_reason = _read_json(status_path, errors, "engine_status.json")
    broker, broker_ok, broker_reason = _read_json(broker_path, errors, "broker_paper.json")
    live_state, live_ok, live_reason = _read_json(state_path, errors, "live_state.json")

    journal_entries: List[Dict[str, Any]] = []
    journal_count = 0
    journal_ok = True
    if journal_dir.exists():
        for path in sorted(journal_dir.glob("*.jsonl")):
            try:
                if path.stat().st_size == 0:
                    continue
            except OSError as exc:
                errors.append(f"{path.name}: cannot read ({exc})")
                journal_ok = False
                continue
            count, entries, ok, jerrors = _read_journal_tail(path)
            journal_count += count
            journal_entries.extend(entries)
            if jerrors:
                errors.extend(jerrors)
            if not ok:
                journal_ok = False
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
        "journal_count": journal_count,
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
