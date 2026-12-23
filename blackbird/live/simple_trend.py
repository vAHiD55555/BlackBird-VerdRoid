"""Simple weekly trend-following core (paper only, opt-in via BLACKBIRD_SIMPLE_TREND).

One rule only:
  * every hour, measure each of the 6 symbols' return over LOOKBACK_HOURS (30 days)
  * take the single symbol with the strongest absolute momentum
  * buy if momentum is positive, sell if it is negative
  * stop = 3 x ATR(14), target = 2R, time exit after HOLD_HOURS (one week)
  * one position at a time; size is set by the constitution (risk 0.5%)

Why these numbers: on 297 days of OKX 1H candles (6 symbols, 11 bps per side
fees+slippage, train = first 70%, test = last 30%) lookback 720h / hold 168h
gave train +10.8% (DD 2.5%, 47 trades) and test +4.4% (DD 1.5%, 20 trades)
at 0.5% risk. Trailing stops and long-only both lost money in that test.
"""
from __future__ import annotations

import os
from typing import Optional

from .rulebook import atr

LOOKBACK_HOURS = 720   # 30 days of 1H bars
HOLD_HOURS = 168       # one week
STOP_ATR_MULT = 3.0
TARGET_R = 2.0
MIN_ABS_MOMENTUM = 0.01  # at least 1% move over the lookback


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def enabled() -> bool:
    return _env("BLACKBIRD_SIMPLE_TREND").strip().lower() in (
        "1", "true", "yes", "y", "on")


def lookback_bars(cfg) -> int:
    try:
        interval = int(getattr(cfg, "interval", 60) or 60)
    except Exception:
        interval = 60
    per_hour = max(1, 60 // max(1, interval))
    return LOOKBACK_HOURS * per_hour


def hold_bars(cfg) -> int:
    try:
        interval = int(getattr(cfg, "interval", 60) or 60)
    except Exception:
        interval = 60
    per_hour = max(1, 60 // max(1, interval))
    return HOLD_HOURS * per_hour


def choose(cfg, feed) -> Optional[dict]:
    """Return the chosen trade dict for this hour, or None."""
    symbols = list(getattr(cfg, "symbols", None) or [cfg.symbol])
    look = lookback_bars(cfg)
    needed = look + 20
    series = {}
    for sym in symbols:
        try:
            cs = feed.candles(sym, cfg.interval, cfg.klines) or []
        except Exception:
            cs = []
        if len(cs) < needed:
            return None  # fail-closed: not enough history on a symbol
        series[sym] = cs
    best = None
    for sym, cs in series.items():
        c_now = cs[-1].close
        c_then = cs[-1 - look].close
        if c_now <= 0 or c_then <= 0:
            continue
        mom = c_now / c_then - 1.0
        if abs(mom) < MIN_ABS_MOMENTUM:
            continue
        if best is None or abs(mom) > abs(best["mom"]):
            best = {"symbol": sym, "mom": mom, "price": c_now, "candles": cs}
    if best is None:
        return None
    a = atr(best["candles"], 14)
    px = best["price"]
    if a <= 0 or px <= 0:
        return None
    if best["mom"] > 0:
        side = "BUY"
        stop = px - STOP_ATR_MULT * a
        target = px + TARGET_R * (px - stop)
    else:
        side = "SELL"
        stop = px + STOP_ATR_MULT * a
        target = px - TARGET_R * (stop - px)
    return {"symbol": best["symbol"], "side": side, "entry": px,
            "stop": stop, "target": target, "mom": best["mom"]}


def propose(cfg, feed):
    """Return (Proposal or None, rejection reason)."""
    from ..models import Proposal, Side
    pick = choose(cfg, feed)
    if pick is None:
        return None, "simple_no_trend"
    side = Side.BUY if pick["side"] == "BUY" else Side.SELL
    reason = (f"Simple weekly trend: {pick['symbol']} 30d move "
              f"{pick['mom'] * 100:+.1f}%, 3xATR stop, 2R target, 1 week hold")
    prop = Proposal(
        scout="simple-trend", side=side, symbol=pick["symbol"],
        entry=round(pick["entry"], 6), stop=round(pick["stop"], 6),
        target=round(pick["target"], 6), rationale=reason,
        confidence=0.6)
    return prop, ""
