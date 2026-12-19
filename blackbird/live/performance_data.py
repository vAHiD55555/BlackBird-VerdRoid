"""Performance data store: snapshots, closed trades and engine account files."""
from __future__ import annotations

import json
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

SIX_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "LINKUSDT", "SUIUSDT")
DEFAULT_AI_ROUTER_URL = "https://blackbird-ai-router.blackbird2535.workers.dev"
MAX_HEARTBEAT_GAP_SEC = 300.0
SMALL_SAMPLE_TRADES = 5
SMALL_SAMPLE_HOURS = 1.0
ROUTER_CACHE_TTL = 15.0
SNAPSHOT_MIN_INTERVAL_SEC = 15.0

_APPEND_LOCK = threading.RLock()
_ROUTER_CACHE: dict[str, Any] = {"key": None, "at": 0.0, "value": None}


# ---------- basic helpers ----------
def _num(value: Any) -> Optional[float]:
    try:
        if isinstance(value, bool):
            return None
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return f


def _parse_ts(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        if not math.isfinite(f):
            return None
        return f / 1000.0 if f > 1e12 else f
    text = str(value).strip()
    if not text:
        return None
    try:
        f = float(text)
        if math.isfinite(f):
            return f / 1000.0 if f > 1e12 else f
    except ValueError:
        pass
    try:
        from datetime import datetime, timezone
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, TypeError):
        return None


def _iso(ts: Any) -> Optional[str]:
    val = _parse_ts(ts)
    if val is None:
        return None
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(val))
    except (OSError, OverflowError, ValueError):
        return None


def _var_dir(cfg: Any = None) -> Path:
    if cfg is not None and getattr(cfg, "var_dir", None):
        return Path(cfg.var_dir)
    return Path(os.environ.get("BLACKBIRD_VAR_DIR") or "var")


def _read_json(path: Path) -> Optional[dict]:
    try:
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError, ValueError, UnicodeDecodeError):
        return None


def _read_jsonl(path: Path) -> list[dict]:
    out: list[dict] = []
    try:
        if not path.exists():
            return out
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if isinstance(item, dict):
                    out.append(item)
    except OSError:
        pass
    return out


def _read_last_jsonl(path: Path) -> Optional[dict]:
    """Read only the last non-empty JSONL line (cheap heartbeat check)."""
    try:
        if not path.exists():
            return None
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            chunk = min(size, 4096)
            fh.seek(size - chunk)
            raw = fh.read(chunk).decode("utf-8", "ignore")
        for line in reversed(raw.splitlines()):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                return None
            return item if isinstance(item, dict) else None
    except OSError:
        return None
    return None


def _append_jsonl(path: Path, item: dict) -> bool:
    try:
        with _APPEND_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")
        return True
    except OSError:
        return False


def _normalize_symbol(value: Any, fallback: str = "BTCUSDT") -> str:
    text = str(value or "").strip().upper().replace("/", "").replace("-", "").replace("_", "")
    return text or str(fallback or "BTCUSDT").strip().upper()


# ---------- equity snapshots ----------
def record_equity_snapshot(cfg: Any = None, *, ts: Any = None,
                           equity: Any = None, peak_equity: Any = None,
                           force: bool = False) -> Optional[dict]:
    """Append one equity snapshot to ``equity_snapshots.jsonl``.

    Safe no-op on bad data.  Repeated calls with the same equity/peak within
    60 seconds are skipped so engine poll cycles do not flood the file.
    """
    var = _var_dir(cfg)
    live = None
    if equity is None or peak_equity is None:
        live = _read_json(var / "live_state.json") or {}
    eq = _num(equity if equity is not None else (live or {}).get("equity"))
    peak = _num(peak_equity if peak_equity is not None else (live or {}).get("peak_equity"))
    if eq is None or peak is None:
        return None
    pk = max(peak, eq)
    ts_val = _parse_ts(ts)
    if ts_val is None:
        ts_val = _parse_ts((live or {}).get("updated")) or time.time()
    path = var / "equity_snapshots.jsonl"
    last = _read_last_jsonl(path)
    if last and not force:
        last_ts = _parse_ts(last.get("ts"))
        last_eq = _num(last.get("equity"))
        last_pk = _num(last.get("peak_equity"))
        if last_ts is not None and last_eq is not None and last_pk is not None:
            delta = ts_val - last_ts
            if 0 <= delta < SNAPSHOT_MIN_INTERVAL_SEC:
                return None
            if (abs(last_eq - eq) < 1e-9 and abs(last_pk - pk) < 1e-9
                    and abs(delta) < 60.0):
                return None
    item = {"ts": float(ts_val), "equity": float(eq), "peak_equity": float(pk)}
    return item if _append_jsonl(path, item) else None


def _load_snapshots(cfg: Any = None, live_state: Optional[dict] = None) -> list[dict]:
    var = _var_dir(cfg)
    path = var / "equity_snapshots.jsonl"
    snaps = []
    for rec in _read_jsonl(path):
        ts = _parse_ts(rec.get("ts"))
        eq = _num(rec.get("equity"))
        if ts is None or eq is None:
            continue
        pk = _num(rec.get("peak_equity"))
        snaps.append({"ts": ts, "equity": eq, "peak_equity": max(pk if pk is not None else eq, eq)})
    if not snaps:
        live = live_state if live_state is not None else (_read_json(var / "live_state.json") or {})
        ts = _parse_ts(live.get("updated")) or time.time()
        eq = _num(live.get("equity"))
        peak = _num(live.get("peak_equity"))
        if eq is not None and peak is not None:
            rec = record_equity_snapshot(cfg, ts=ts, equity=eq, peak_equity=peak, force=True)
            if rec:
                snaps.append(rec)
    snaps.sort(key=lambda s: (s["ts"], s["equity"]))
    # collapse exact duplicate points
    out: list[dict] = []
    for s in snaps:
        if out and abs(out[-1]["ts"] - s["ts"]) < 1e-9 and abs(out[-1]["equity"] - s["equity"]) < 1e-9:
            out[-1] = s
        else:
            out.append(s)
    return out


def _running_seconds(snaps: list[dict]) -> Optional[float]:
    """Sum engine heartbeat gaps, skipping downtime/restart gaps."""
    times = sorted({float(s["ts"]) for s in snaps})
    if not times:
        return None
    total = 0.0
    for prev, cur in zip(times, times[1:]):
        delta = cur - prev
        if 0 < delta <= MAX_HEARTBEAT_GAP_SEC:
            total += delta
    return total


# ---------- trades ----------
def _trade_key(rec: dict) -> tuple:
    tid = str(rec.get("id") or "").strip()
    if tid:
        return ("id", tid)
    return (
        "raw",
        _normalize_symbol(rec.get("symbol")),
        str(rec.get("side") or "").upper(),
        str(_num(rec.get("opened")) or ""),
        str(_num(rec.get("closed")) or ""),
        str(_num(rec.get("entry")) or ""),
        str(_num(rec.get("exit")) or ""),
    )


def _side_label(raw: Any) -> str:
    s = str(raw or "").strip().upper()
    if s in ("BUY", "LONG"):
        return "LONG"
    if s in ("SELL", "SHORT"):
        return "SHORT"
    return s or "LONG"


def _normalize_trade(rec: dict) -> Optional[dict]:
    if not isinstance(rec, dict):
        return None
    opened = _parse_ts(rec.get("opened") if rec.get("opened") is not None else rec.get("opened_at"))
    closed = _parse_ts(rec.get("closed") if rec.get("closed") is not None else rec.get("closed_at"))
    entry = _num(rec.get("entry"))
    exit_px = _num(rec.get("exit"))
    qty = _num(rec.get("qty") if rec.get("qty") is not None else rec.get("size"))
    reported_pnl = _num(rec.get("pnl") if rec.get("pnl") is not None else rec.get("pnl_usd"))
    reported_funding = _num(rec.get("funding"))
    if entry is None or exit_px is None or qty is None:
        return None
    accounting_complete = (rec.get("accounting_complete") is True
                            and reported_pnl is not None and reported_funding is not None)
    pnl = reported_pnl if accounting_complete else None
    symbol = _normalize_symbol(rec.get("symbol"))
    side = _side_label(rec.get("side"))
    stop = _num(rec.get("stop"))
    target = _num(rec.get("target"))
    fee = _num(rec.get("fee")) if accounting_complete else None
    r_mult = _num(rec.get("r_multiple")) if accounting_complete else None
    notional = abs(entry * qty)
    pnl_pct = (pnl / notional * 100.0) if pnl is not None and notional > 0 else None
    opened_ts = opened if opened is not None else closed
    closed_ts = closed if closed is not None else opened_ts
    return {
        "id": str(rec.get("id") or ""),
        "symbol": symbol,
        "side": side,
        "raw_side": str(rec.get("side") or "").upper(),
        "qty": float(abs(qty)),
        "size": float(abs(qty)),
        "entry": float(entry),
        "exit": float(exit_px),
        "stop": float(stop) if stop is not None else None,
        "target": float(target) if target is not None and target > 0 else None,
        "opened": float(opened_ts) if opened_ts is not None else None,
        "closed": float(closed_ts) if closed_ts is not None else None,
        "opened_at": _iso(opened_ts),
        "closed_at": _iso(closed_ts),
        "time": _iso(closed_ts),
        "r_multiple": float(r_mult) if r_mult is not None else None,
        "pnl": float(pnl) if pnl is not None else None,
        "pnl_usd": float(pnl) if pnl is not None else None,
        "reported_pnl": float(reported_pnl) if reported_pnl is not None else None,
        "funding": float(reported_funding) if reported_funding is not None else None,
        "pnl_pct": float(pnl_pct) if pnl_pct is not None else None,
        "fee": float(fee) if fee is not None else None,
        "accounting_complete": accounting_complete,
        "reason": str(rec.get("reason") or "").strip() or "close",
    }


def _load_trades(cfg: Any = None, live_state: Optional[dict] = None) -> list[dict]:
    var = _var_dir(cfg)
    path = var / "trades.jsonl"
    raw: list[dict] = []
    for rec in _read_jsonl(path):
        raw.append(rec)
    live = live_state if live_state is not None else (_read_json(var / "live_state.json") or {})
    closed = live.get("closed") if isinstance(live.get("closed"), list) else []
    seen = set()
    additions: list[dict] = []
    for rec in closed:
        if not isinstance(rec, dict):
            continue
        key = _trade_key(rec)
        if key in seen:
            continue
        seen.add(key)
        additions.append(rec)
    existing_keys = {_trade_key(rec) for rec in raw}
    seeded = [rec for rec in additions if _trade_key(rec) not in existing_keys]
    if seeded:
        for rec in seeded:
            _append_jsonl(path, rec)
    # de-duplicate normalized trades by id/key and sort oldest -> newest
    dedup: dict[tuple, dict] = {}
    for rec in raw + seeded:
        t = _normalize_trade(rec)
        if t is None:
            continue
        dedup[_trade_key(rec)] = t
    out = sorted(dedup.values(), key=lambda t: (t.get("closed") or 0.0, t.get("opened") or 0.0))
    return out


# ---------- live engine account ----------
def _engine_live(cfg: Any = None, now: Optional[float] = None) -> dict:
    var = _var_dir(cfg)
    live = _read_json(var / "live_state.json") or {}
    broker = _read_json(var / "broker_paper.json") or {}
    engine = _read_json(var / "engine_status.json") or {}
    snap = engine.get("snapshot") if isinstance(engine.get("snapshot"), dict) else {}
    now = time.time() if now is None else float(now)

    open_meta = live.get("open") if isinstance(live.get("open"), dict) else {}
    qty = _num(broker.get("qty"))
    has_broker = bool(broker)
    has_position = (qty is not None and abs(qty) > 1e-12) or bool(open_meta)
    open_symbol = _normalize_symbol(
        open_meta.get("symbol") or snap.get("symbol") or getattr(cfg, "symbol", "BTCUSDT")
    )
    mark = _num(snap.get("price"))
    if mark is None:
        mark = _num(engine.get("price"))
    snap_ts = _parse_ts(snap.get("ts"))
    stale_after = _num(snap.get("stale_seconds")) or 180.0
    fresh = False
    if mark is not None and mark > 0 and snap_ts is not None:
        fresh = (now - snap_ts) <= stale_after
        if snap.get("feed_stale"):
            fresh = False
    snap_symbol = _normalize_symbol(snap.get("symbol") or open_symbol)
    if snap_symbol != open_symbol:
        fresh = False
    mark = mark if fresh else None

    entry = _num(open_meta.get("entry"))
    if entry is None:
        entry = _num(broker.get("entry"))
    floating: Optional[float] = None
    if not has_position:
        floating = 0.0
    elif mark is not None and qty is not None and entry is not None and entry > 0:
        floating = (mark - entry) * qty
    elif mark is not None and qty is None and entry is not None and entry > 0:
        # live_state open metadata without broker qty
        oq = _num(open_meta.get("qty"))
        if oq is not None:
            signed = oq if _side_label(open_meta.get("side")) == "LONG" else -abs(oq)
            floating = (mark - entry) * signed

    equity = _num(live.get("equity"))
    if equity is None and has_broker:
        if not has_position:
            equity = _num(broker.get("cash"))
        elif mark is not None and qty is not None:
            cash = _num(broker.get("cash"))
            if cash is not None:
                equity = cash + qty * mark
    peak = _num(live.get("peak_equity"))
    if peak is None:
        peak = equity
    if equity is not None and peak is not None:
        peak = max(peak, equity)
    trades_today = int(live.get("trades_today") or 0)
    fees = _num(broker.get("fees")) if has_broker else None
    realized = _num(broker.get("realized_pnl")) if has_broker else None
    open_opened = _parse_ts(open_meta.get("opened") or broker.get("opened"))
    open_target = _num(open_meta.get("target"))
    open_stop = _num(open_meta.get("stop"))
    return {
        "live": live,
        "broker": broker,
        "engine": engine,
        "has_live": bool(live),
        "has_broker": has_broker,
        "has_position": has_position,
        "open_symbol": open_symbol,
        "open_opened": open_opened,
        "open_meta": open_meta,
        "entry": entry,
        "stop": open_stop,
        "target": open_target if open_target and open_target > 0 else None,
        "qty": qty,
        "mark": mark,
        "mark_fresh": bool(fresh),
        "floating_pnl": floating,
        "realized_pnl": realized,
        "fees": fees,
        "equity": equity,
        "peak_equity": peak,
        "start_of_day_equity": _num(live.get("start_of_day_equity")),
        "day": live.get("day"),
        "trades_today": trades_today,
        "halted": bool(live.get("halted")),
        "updated": _parse_ts(live.get("updated")),
    }
