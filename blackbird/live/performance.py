"""Live performance summary, equity/drawdown series and AI-vs-system comparison."""
from __future__ import annotations

import time
from typing import Any, Optional

from .performance_data import (
    SIX_SYMBOLS,
    MAX_HEARTBEAT_GAP_SEC,
    SMALL_SAMPLE_TRADES,
    SMALL_SAMPLE_HOURS,
    _num,
    _parse_ts,
    _iso,
    _var_dir,
    _normalize_symbol,
    _side_label,
    _running_seconds,
    record_equity_snapshot,
    _load_snapshots,
    _load_trades,
    _engine_live,
)
from .performance_ai import (
    fetch_ai_router,
    clear_router_cache,
    _duty_intervals_from_payload,
    _router_analysis,
    _merge_intervals,
)
from .model_onduty import build_on_duty


# ---------- intervals ----------
def _overlap_seconds(a: tuple[float, float], intervals: list[tuple[float, float]]) -> float:
    start, end = a
    total = 0.0
    for b_start, b_end in intervals:
        lo = max(start, b_start)
        hi = min(end, b_end)
        if hi > lo:
            total += hi - lo
    return total


def _intersect_intervals(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a_start, a_end in a:
        for b_start, b_end in b:
            lo = max(a_start, b_start)
            hi = min(a_end, b_end)
            if hi > lo:
                out.append((lo, hi))
    return _merge_intervals(out)


def _subtract_intervals(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for start, end in a:
        pieces = [(start, end)]
        for b_start, b_end in b:
            nxt: list[tuple[float, float]] = []
            for p_start, p_end in pieces:
                if b_end <= p_start or b_start >= p_end:
                    nxt.append((p_start, p_end))
                    continue
                if b_start > p_start:
                    nxt.append((p_start, min(b_end, p_end)))
                if b_end < p_end:
                    nxt.append((max(b_start, p_start), p_end))
            pieces = nxt
        out.extend(pieces)
    return _merge_intervals(out)


def _hours(seconds: Optional[float]) -> Optional[float]:
    if seconds is None:
        return None
    return round(max(0.0, seconds) / 3600.0, 4)


# ---------- summary + series ----------
def _symbols_for(cfg: Any, trades: list[dict], live: dict) -> list[str]:
    out = list(SIX_SYMBOLS)
    for s in getattr(cfg, "symbols", None) or []:
        n = _normalize_symbol(s)
        if n and n not in out:
            out.append(n)
    for t in trades:
        n = t.get("symbol")
        if n and n not in out:
            out.append(n)
    if live.get("has_position"):
        n = live.get("open_symbol")
        if n and n not in out:
            out.append(n)
    return out


def _build_series(snaps: list[dict]) -> tuple[list[dict], Optional[float]]:
    out: list[dict] = []
    running_peak = float("-inf")
    max_dd = 0.0
    has_dd = False
    for s in snaps:
        eq = float(s["equity"])
        peak = max(float(s.get("peak_equity") or eq), eq, running_peak if running_peak != float("-inf") else eq)
        running_peak = peak
        dd = ((peak - eq) / peak * 100.0) if peak > 0 else 0.0
        if eq < peak or peak > 0:
            has_dd = True
            max_dd = max(max_dd, dd)
        out.append({
            "ts": float(s["ts"]),
            "time": _iso(s["ts"]),
            "equity": round(eq, 6),
            "peak_equity": round(peak, 6),
            "peak": round(peak, 6),
            "drawdown_pct": round(dd, 4),
        })
    return out, (round(max_dd, 4) if has_dd and out else None)


def _compare(ai: dict, system: dict, closed_count: int, duty_known: bool,
             reason: Optional[str], active_seconds: Optional[float]) -> dict:
    ai_h = ai.get("active_hours")
    sys_h = system.get("active_hours")
    ai_rate = ai.get("pnl_per_active_hour")
    sys_rate = system.get("pnl_per_active_hour")
    sample_small = closed_count < SMALL_SAMPLE_TRADES or (
        (ai_h is not None and ai_h < SMALL_SAMPLE_HOURS)
        or (sys_h is not None and sys_h < SMALL_SAMPLE_HOURS)
        or closed_count < SMALL_SAMPLE_TRADES
    )
    winner = None
    if not duty_known:
        verdict = "مقایسه نامشخص است: " + (reason or "دادهٔ حضور مدل در دسترس نیست.")
    elif ai_rate is None or sys_rate is None:
        verdict = "برای مقایسهٔ سود به ازای هر ساعت فعال، هنوز ساعت فعال کافی برای هر دو طرف ثبت نشده است."
    elif abs(ai_rate - sys_rate) < 1e-12:
        winner = "tie"
        verdict = "دو طرف در سود به ازای هر ساعت فعال برابر بودند."
    elif ai_rate > sys_rate:
        winner = "ai"
        verdict = "سمت دارای مدل هوش مصنوعی سود بیشتری به ازای هر ساعت فعال داشت."
    else:
        winner = "system"
        verdict = "سمت سیستم بدون مدل سود بیشتری به ازای هر ساعت فعال داشت."
    note = None
    if sample_small:
        note = "حجم نمونه کوچک است (کمتر از ۵ معاملهٔ بسته یا کمتر از ۱ ساعت فعال)؛ این نتیجه قطعی نیست."
    return {
        "winner": winner,
        "verdict_fa": verdict,
        "sample_small": bool(sample_small),
        "note_fa": note,
    }


def _ai_vs_system(trades: list[dict], live: dict, cfg: Any, snaps: list[dict],
                  router: Optional[dict] = None, now: Optional[float] = None) -> dict:
    now = time.time() if now is None else float(now)
    if router is None:
        router = fetch_ai_router()
    analysis = _router_analysis(cfg, now, router)
    duty_intervals = analysis["intervals"]
    duty_known = analysis["duty_known"]
    model_hours = _hours(analysis["model_seconds"]) if analysis.get("hours_known") else None
    total_running = _hours(_running_seconds(snaps))

    active: list[tuple[float, float]] = []
    for t in trades:
        a, b = t.get("opened"), t.get("closed")
        if a is not None and b is not None and b > a:
            active.append((float(a), float(b)))
    if live.get("has_position") and live.get("open_opened") is not None:
        start = float(live["open_opened"])
        if now > start:
            active.append((start, now))
    active_merged = _merge_intervals(active)
    active_seconds = sum(b - a for a, b in active_merged) if active_merged else 0.0

    if duty_known:
        ai_intervals = _intersect_intervals(active_merged, duty_intervals)
        sys_intervals = _subtract_intervals(active_merged, duty_intervals)
        ai_seconds = sum(b - a for a, b in ai_intervals) if duty_intervals else 0.0
        sys_seconds = sum(b - a for a, b in sys_intervals) if active_merged else 0.0
        ai_trades = 0
        sys_trades = 0
        ai_pnl = 0.0
        sys_pnl = 0.0
        for t in trades:
            if not t.get("accounting_complete") or t.get("pnl") is None:
                continue
            a, b = t.get("opened"), t.get("closed")
            overlap = 0.0
            if a is not None and b is not None and b > a and duty_intervals:
                overlap = _overlap_seconds((float(a), float(b)), duty_intervals)
            if overlap > 1e-6:
                ai_trades += 1
                ai_pnl += float(t.get("pnl") or 0.0)
            else:
                sys_trades += 1
                sys_pnl += float(t.get("pnl") or 0.0)
        ai_h = _hours(ai_seconds)
        sys_h = _hours(sys_seconds)
        ai = {
            "active_hours": ai_h,
            "trades": ai_trades,
            "realized_pnl": round(ai_pnl, 6) if ai_trades else None,
            "pnl_per_active_hour": round(ai_pnl / ai_seconds * 3600.0, 6) if ai_seconds > 0 and ai_trades else None,
        }
        system = {
            "active_hours": sys_h,
            "trades": sys_trades,
            "realized_pnl": round(sys_pnl, 6) if sys_trades else None,
            "pnl_per_active_hour": round(sys_pnl / sys_seconds * 3600.0, 6) if sys_seconds > 0 and sys_trades else None,
        }
        accounted_count = sum(1 for t in trades
                              if t.get("accounting_complete") and t.get("pnl") is not None)
        verdict = _compare(ai, system, accounted_count, True, None, active_seconds)
        return {
            "available": True,
            "missing_reason": None,
            "total_running_hours": total_running,
            "model_answering_hours": model_hours,
            "active_trading_hours": _hours(active_seconds),
            "ai_assisted": ai,
            "system_only": system,
            "verdict": verdict,
            "router": {"ok": analysis["router_ok"], "errors": analysis["errors"],
                       "duty_records": len(duty_intervals)},
        }

    missing = {
        "active_hours": None,
        "trades": None,
        "realized_pnl": None,
        "pnl_per_active_hour": None,
    }
    verdict = _compare(dict(missing), dict(missing), len(trades), False,
                       analysis["missing_reason"], active_seconds)
    return {
        "available": False,
        "missing_reason": analysis["missing_reason"],
        "total_running_hours": total_running,
        "model_answering_hours": model_hours,
        "active_trading_hours": _hours(active_seconds),
        "ai_assisted": dict(missing),
        "system_only": dict(missing),
        "verdict": verdict,
        "router": {"ok": analysis["router_ok"], "errors": analysis["errors"],
                   "duty_records": 0},
    }


def build_performance(cfg: Any = None, *, now: Optional[float] = None,
                      router: Optional[dict] = None,
                      write_snapshot: bool = True) -> dict:
    """Return summary, equity/drawdown series and AI-vs-system comparison."""
    now = time.time() if now is None else float(now)
    live = _engine_live(cfg, now)
    if write_snapshot:
        if live.get("equity") is not None and live.get("peak_equity") is not None:
            record_equity_snapshot(
                cfg, ts=(live.get("updated") or now),
                equity=live["equity"], peak_equity=live["peak_equity"],
            )
    snaps = _load_snapshots(cfg, live.get("live") or None)
    trades = _load_trades(cfg, live.get("live") or None)
    series, series_max_dd = _build_series(snaps)

    closed_trades = len(trades)
    complete_trades = [t for t in trades
                       if t.get("accounting_complete") and t.get("pnl") is not None]
    complete_count = len(complete_trades)
    incomplete_count = closed_trades - complete_count
    wins = sum(1 for t in complete_trades if t["pnl"] > 0)
    losses = sum(1 for t in complete_trades if t["pnl"] < 0)
    breakeven = complete_count - wins - losses
    win_rate = (wins / complete_count * 100.0) if complete_count else None
    realized_pnl = round(sum(t["pnl"] for t in complete_trades), 6) if complete_count else None

    funding_net = (round(sum(float(t["funding"]) for t in complete_trades), 6)
                   if complete_count else None)

    fees = live.get("fees")
    if fees is None:
        all_fees_known = bool(trades) and all(t.get("fee") is not None for t in trades)
        fees = round(sum(t["fee"] for t in trades), 6) if all_fees_known else None

    equity = live.get("equity")
    peak = live.get("peak_equity")
    if series:
        if equity is None:
            equity = series[-1]["equity"]
        series_peak = max(p["peak"] for p in series)
        peak = max(peak, series_peak) if peak is not None else series_peak
        if equity is not None:
            peak = max(peak, equity)
    drawdown_now = None
    if equity is not None and peak is not None and peak > 0:
        drawdown_now = round(max(0.0, (peak - equity) / peak * 100.0), 4)
    if series_max_dd is not None:
        max_dd = max(series_max_dd, drawdown_now or 0.0)
    else:
        max_dd = drawdown_now if drawdown_now is not None else None

    max_trades_day = int(getattr(cfg, "max_trades_day", 0) or 0) if cfg is not None else 0
    symbols = _symbols_for(cfg, trades, live)
    per_symbol = []
    for sym in symbols:
        items = [t for t in trades if t["symbol"] == sym]
        complete_items = [t for t in items
                          if t.get("accounting_complete") and t.get("pnl") is not None]
        w = sum(1 for t in complete_items if t["pnl"] > 0)
        l = sum(1 for t in complete_items if t["pnl"] < 0)
        is_open = bool(live.get("has_position") and live.get("open_symbol") == sym)
        per_symbol.append({
            "symbol": sym,
            "trades": len(items),
            "accounting_complete_trades": len(complete_items),
            "accounting_incomplete_trades": len(items) - len(complete_items),
            "wins": w,
            "losses": l,
            "win_rate_pct": round(w / len(complete_items) * 100.0, 2) if complete_items else None,
            "realized_pnl": round(sum(t["pnl"] for t in complete_items), 6) if complete_items else None,
            "open": is_open,
            "floating_pnl": live.get("floating_pnl") if is_open else (0.0 if not is_open else None),
        })

    if router is None:
        router = fetch_ai_router()
    ai_vs_sys = _ai_vs_system(trades, live, cfg, snaps, router=router, now=now)
    ai_vs_sys["model_on_duty"] = build_on_duty(
        cfg, now=now, router=router, trades=trades, live=live
    )
    missing = []
    for key, val in (("equity", equity), ("peak_equity", peak),
                     ("floating_pnl", live.get("floating_pnl")),
                     ("fees_paid", fees), ("realized_pnl", realized_pnl),
                     ("funding_net", funding_net)):
        if val is None:
            missing.append(key)
    if not ai_vs_sys.get("available"):
        missing.append("ai_vs_system")

    return {
        "ok": True,
        "generated_at": now,
        "mode": str(getattr(cfg, "mode", "paper") if cfg is not None else "paper"),
        "paper_only": True,
        "currency": "USDT",
        "summary": {
            "closed_trades": closed_trades,
            "accounting_complete_trades": complete_count,
            "accounting_incomplete_trades": incomplete_count,
            "wins": wins,
            "losses": losses,
            "breakeven": breakeven,
            "win_rate_pct": round(win_rate, 2) if win_rate is not None else None,
            "realized_pnl": realized_pnl,
            "fees_paid": round(fees, 6) if fees is not None else None,
            "funding_net": funding_net,
            "floating_pnl": round(live["floating_pnl"], 6) if live.get("floating_pnl") is not None else None,
            "equity": round(equity, 6) if equity is not None else None,
            "peak_equity": round(peak, 6) if peak is not None else None,
            "drawdown_from_peak_pct": drawdown_now,
            "max_drawdown_pct": round(max_dd, 4) if max_dd is not None else None,
            "trades_today": live.get("trades_today", 0),
            "max_trades_day": max_trades_day,
            "open_positions": 1 if live.get("has_position") else 0,
            "open_symbol": live.get("open_symbol") if live.get("has_position") else None,
            "mark_fresh": bool(live.get("mark_fresh")),
        },
        "series": {
            "equity": series,
            "max_drawdown_pct": round(series_max_dd, 4) if series_max_dd is not None else None,
        },
        "symbols": per_symbol,
        "ai_vs_system": ai_vs_sys,
        "missing": missing,
        "provenance": {
            "source": "engine_files",
            "var_dir": str(_var_dir(cfg)),
            "has_live_state": bool(live.get("has_live")),
            "has_broker_file": bool(live.get("has_broker")),
            "equity_snapshots": len(snaps),
            "closed_trades": closed_trades,
            "accounting_complete_trades": complete_count,
            "accounting_incomplete_trades": incomplete_count,
            "notes": "فقط معاملات دارای حسابداری کامل در PnL/نرخ برد وارد می‌شوند؛ دادهٔ ناقص نامشخص می‌ماند.",
        },
    }


def model_on_duty_payload(cfg: Any = None, *, now: Optional[float] = None,
                          router: Optional[dict] = None) -> dict:
    """Return model-on-duty state for GET /api/model/onduty."""
    now = time.time() if now is None else float(now)
    if router is None:
        router = fetch_ai_router()
    return build_on_duty(cfg, now=now, router=router)


def trades_payload(cfg: Any = None, *, limit: int = 200, symbol: Optional[str] = None,
                   side: Optional[str] = None) -> dict:
    """Return the persisted trade list for GET /api/performance/trades."""
    now = time.time()
    live = _engine_live(cfg, now)
    trades = _load_trades(cfg, live.get("live") or None)
    duty_known = False
    duty_intervals: list[tuple[float, float]] = []
    # Trade classification uses the same router duty records as /api/performance.
    router = fetch_ai_router()
    analysis = _router_analysis(cfg, now, router)
    duty_known = bool(analysis["duty_known"])
    duty_intervals = analysis["intervals"] if duty_known else []

    wanted_symbol = _normalize_symbol(symbol) if symbol else None
    wanted_side = _side_label(side) if side else None
    rows = []
    for t in reversed(trades):
        if wanted_symbol and t["symbol"] != wanted_symbol:
            continue
        if wanted_side and t["side"] != wanted_side:
            continue
        row = dict(t)
        if duty_known:
            overlap = 0.0
            if t.get("opened") is not None and t.get("closed") is not None and t["closed"] > t["opened"]:
                overlap = _overlap_seconds((float(t["opened"]), float(t["closed"])), duty_intervals)
            row["ai_assisted"] = bool(overlap > 1e-6)
        else:
            row["ai_assisted"] = None
        rows.append(row)
    total = len(rows)
    lim = max(1, min(1000, int(limit or 200)))
    return {
        "ok": True,
        "generated_at": now,
        "total": total,
        "count": min(total, lim),
        "limit": lim,
        "trades": rows[:lim],
        "ai_duty_available": duty_known,
    }
