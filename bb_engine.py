"""موتور بلک‌برد — حلقهٔ زندهٔ کاغذی + گزارش واقعی به دروازهٔ بافی."""

from __future__ import annotations

import json
import os
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from blackbird.live.config import LiveConfig  # noqa: E402
from blackbird.cores.supervisor import run_once  # noqa: E402
from blackbird.live.state import Store  # noqa: E402
from blackbird.live.feeds import AutoFeed  # noqa: E402


def _read_env_file() -> dict:
    out = {}
    try:
        raw = (HERE / "angrybird.env").read_text(encoding="utf-8")
    except OSError:
        return out
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


_FILE_ENV = _read_env_file()


def cfg(key: str, default: str = "") -> str:
    return os.environ.get(key) or _FILE_ENV.get(key, default)


INGEST_URL = cfg("INGEST_URL", "http://127.0.0.1:20089/ingest")
INGEST_SECRET = cfg("INGEST_SECRET", "")
CYCLE_SECONDS = max(15, int(cfg("ENGINE_CYCLE_SECONDS", "60")))
STATUS_PATH = Path(cfg("ENGINE_STATUS_PATH", str(HERE / "var" / "engine_status.json")))
_LAST_ONDUTY_LANES: dict = {}


def _log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


def _atr_bp(feed, symbol: str, interval: str):
    try:
        rows = feed.candles(symbol, interval, 60)
    except Exception:
        return None
    if len(rows) < 16:
        return None
    trs = []
    for i in range(1, len(rows)):
        c, p = rows[i], rows[i - 1]
        trs.append(max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close)))
    atr = sum(trs[-14:]) / 14.0
    last = rows[-1].close or 1.0
    return round(atr / last * 10_000, 2)


def _trend_up(feed, symbol: str, interval: str):
    try:
        rows = feed.candles(symbol, interval, 60)
    except Exception:
        return None
    closes = [r.close for r in rows]
    if len(closes) < 30:
        return None

    def ema(vals, n):
        k = 2.0 / (n + 1.0)
        e = vals[0]
        for v in vals[1:]:
            e = v * k + e * (1 - k)
        return e

    if len(closes) >= 50:
        return ema(closes[-50:], 20) >= ema(closes[-50:], 50)
    return closes[-1] >= ema(closes[-30:], 20)


def build_snapshot(cfg_obj: LiveConfig, result, feed) -> dict:
    store = Store(cfg_obj)
    st = store.state
    snap = {
        "source": "engine",
        "ts": time.time(),
        "symbol": cfg_obj.symbol,
        "mode": cfg_obj.mode,
        "interval": cfg_obj.interval,
        "trades_today": int(getattr(st, "trades_today", 0) or 0),
        "max_trades_day": int(cfg_obj.max_trades_day),
        "drawdown_pct": round(st.total_drawdown() * 100, 2),
        "max_drawdown_pct": round(cfg_obj.total_loss_limit * 100, 2),
        "kill_switch": bool(getattr(st, "halted", False)),
        "entry_in_last_cycle": bool(result and result.get("executed")),
        "equity": round(float(st.equity), 2),
        "cycles": int(getattr(st, "cycles", 0) or 0),
        "cooldown_ok": True,
        "age_seconds": 0,
        "stale_seconds": 180,
    }
    try:
        snap["diag"] = {"cwd": os.getcwd(),
                        "config_path": str(cfg_obj.config_path.resolve()),
                        "jev_ms": int(getattr(cfg_obj, "jev_max_latency_ms", -1))}
    except Exception:
        pass
    active = getattr(feed, "active", None)
    if active:
        snap["feed"] = str(active)
    try:
        snap["price"] = round(float(feed.ticker(cfg_obj.symbol)), 2)
    except Exception:
        pass
    up = _trend_up(feed, cfg_obj.symbol, cfg_obj.interval)
    if up is not None:
        snap["trend_agrees"] = bool(up)
    last_ts = float(getattr(st, "last_trade_ts", 0.0) or 0.0)
    if last_ts:
        snap["cooldown_ok"] = (time.time() - last_ts) >= cfg_obj.cooldown_sec

    snap["cost_bp"] = round(2.0 * (cfg_obj.taker_fee + cfg_obj.slip_buffer) * 10_000, 2)

    atr = _atr_bp(feed, cfg_obj.symbol, cfg_obj.interval)
    if atr is not None:
        snap["atr_bp"] = atr

    closed = list(getattr(st, "closed", []) or [])
    if len(closed) >= 5:
        snap["edge_bp"] = round(st.expectancy_r() * cfg_obj.risk_per_trade * 10_000, 2)
        snap["closed_trades"] = len(closed)

    pos = getattr(store, "_open", None)
    if isinstance(pos, dict) and pos:
        snap["has_position"] = True
        for key in ("stop", "stop_price"):
            if pos.get(key) is not None:
                snap["stop_price"] = float(pos[key])
                break
        for key in ("target", "target_price"):
            if pos.get(key) is not None:
                snap["target_price"] = float(pos[key])
                break
    else:
        snap["has_position"] = False

    order = (result or {}).get("order")
    if isinstance(order, dict):
        side = str(order.get("side", "")).lower()
        if up is not None and side:
            snap["trend_agrees"] = (up and side in ("buy", "long")) or ((not up) and side in ("sell", "short"))
        stop = order.get("stop")
        target = order.get("target")
        entry = order.get("entry") or order.get("price")
        if entry and stop and target:
            risk = abs(float(entry) - float(stop))
            if risk > 0:
                snap["rr"] = round(abs(float(target) - float(entry)) / risk, 2)
    return snap


def build_watch_summary(cfg_obj: LiveConfig, feed, snap: dict) -> dict:
    """Compact state for the Gemini on-duty watcher (paper only)."""
    symbols = list(getattr(cfg_obj, "symbols", None) or []) or [cfg_obj.symbol]
    rows = []
    for sym in symbols:
        row = {"symbol": sym}
        try:
            row["price"] = round(float(feed.ticker(sym)), 6)
        except Exception:
            pass
        atr = _atr_bp(feed, sym, cfg_obj.interval)
        if atr is not None:
            row["atr_bp"] = atr
        up = _trend_up(feed, sym, cfg_obj.interval)
        if up is not None:
            row["trend_up"] = bool(up)
        rows.append(row)
    store = Store(cfg_obj)
    st = store.state
    pos = getattr(store, "_open", None)
    open_pos = None
    if isinstance(pos, dict) and pos:
        open_pos = {k: pos.get(k) for k in
                    ("symbol", "side", "entry", "stop", "target", "bars")
                    if pos.get(k) is not None}
    return {
        "mode": getattr(cfg_obj, "mode", "paper"),
        "active_symbol": cfg_obj.symbol,
        "interval": str(getattr(cfg_obj, "interval", "")),
        "equity": round(float(getattr(st, "equity", 0.0) or 0.0), 2),
        "halted": bool(getattr(st, "halted", False)
                       or (snap or {}).get("kill_switch")),
        "open_position": open_pos,
        "trades_today": int(getattr(st, "trades_today", 0) or 0),
        "symbols": rows,
    }


def post(snap: dict) -> dict:
    body = json.dumps(snap, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(INGEST_URL, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    if INGEST_SECRET:
        req.add_header("X-Ingest-Secret", INGEST_SECRET)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def _write_status(record: dict) -> None:
    try:
        STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATUS_PATH.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def cycle(cfg_obj: LiveConfig, feed) -> dict:
    t0 = time.time()
    result = None
    error = ""
    try:
        result = run_once(cfg_obj)
    except Exception:
        error = traceback.format_exc(limit=3)
    try:
        snap = build_snapshot(cfg_obj, result, feed)
    except Exception:
        error = error or traceback.format_exc(limit=3)
        snap = {"source": "engine", "ts": time.time(), "kill_switch": True}
    verdict = {}
    try:
        verdict = post(snap)
    except urllib.error.HTTPError as exc:
        error = f"ingest {exc.code}"
    except Exception as exc:  # noqa: BLE001
        error = f"ingest {type(exc).__name__}: {exc}"
    # Shadow advisor: asks the model once per new bar and only logs the
    # answer. It runs in the background and never touches the trade.
    try:
        from blackbird.live.advisor_shadow import maybe_shadow_call
        maybe_shadow_call(cfg_obj, feed)
    except Exception:
        pass
    # Gemini on-duty watcher: log/counter only, no trading action.
    # In free-rein mode the same model already decides entries, so skip the
    # extra watch calls to save quota and latency.
    gemini_status = {}
    free_status = {}
    try:
        from blackbird.live import gemini_onduty as _go
        from blackbird.live import model_free as _mf
        if _go.enabled() and not _mf.enabled():
            _go.maybe_watch(cfg_obj, build_watch_summary(cfg_obj, feed, snap))
        gemini_status = _go.status_payload(cfg_obj)
        free_status = _mf.status_payload(cfg_obj)
    except Exception:
        gemini_status = {}
    record = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "seconds": round(time.time() - t0, 2),
              "executed": bool(result and result.get("executed")),
              "worst": verdict.get("worst"), "snapshot": snap, "error": error.strip(),
              "rejection_stage": (result or {}).get("rejection_stage", ""),
              "gemini_onduty": gemini_status, "model_free": free_status}
    _write_status(record)
    # Forward errors, risk and every on-duty state change to the log stream
    # (non-blocking, best effort; local line is still written when no server 2).
    try:
        from blackbird.live import analyst_forward as _af
        if error.strip():
            _af.forward_event("engine_error", {"error": error.strip()[-500:]})
        snap_d = snap if isinstance(snap, dict) else {}
        def _pct(val):
            try:
                num = float(val)
            except (TypeError, ValueError):
                return None
            if num != num:
                return None
            return round(num * 100.0, 4) if abs(num) <= 1.0 else round(num, 4)
        _af.forward_event("risk", {
            "equity": snap_d.get("equity"),
            "drawdown_pct": _pct(snap_d.get("drawdown")),
            "daily_loss_pct": _pct(snap_d.get("daily_loss")),
            "halted": snap_d.get("halted"),
            "open_positions": 1 if snap_d.get("open") else 0,
        })
        current = {
            "gemini_onduty": bool(gemini_status.get("enabled")),
            "model_free": bool(free_status.get("enabled")),
        }
        for lane, val in current.items():
            prev = _LAST_ONDUTY_LANES.get(lane)
            if prev is not None and prev != val:
                _af.forward_event("onduty_state", {
                    "lane": lane, "from": prev, "to": val,
                })
            _LAST_ONDUTY_LANES[lane] = val
    except Exception:  # noqa: BLE001
        pass
    _log(f"cycle {record['seconds']}s symbol={cfg_obj.symbol} executed={record['executed']} "
         f"worst={record['worst']} reject={record['rejection_stage'] or '-'} "
         f"err={(error.strip().splitlines()[-1] if error.strip() else '-')[:140]}")
    return record


def main() -> None:
    cfg_obj = LiveConfig.from_env()
    cfg_obj.mode = "paper"
    cfg_obj.ensure_dirs()
    feed = AutoFeed(cfg_obj.feed)
    symbols = list(getattr(cfg_obj, "symbols", None) or []) or [cfg_obj.symbol]
    _log(f"BlackBird engine start: {cfg_obj.mode} symbols={symbols} {cfg_obj.interval}m "
         f"cycle={CYCLE_SECONDS}s ingest={INGEST_URL}")
    once = "--once" in sys.argv
    while True:
        for sym in symbols:
            cfg_obj.symbol = sym
            try:
                cycle(cfg_obj, feed)
            except Exception:  # noqa: BLE001
                _log("cycle crashed: " + traceback.format_exc(limit=4))
        if once:
            return
        time.sleep(CYCLE_SECONDS)


if __name__ == "__main__":
    main()
