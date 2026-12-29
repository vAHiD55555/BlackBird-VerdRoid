"""Three simple, honest rule sets for the one-coin BTCUSDT core.

Signals are evaluated on closed bars and executed at the next bar open.
Every signal defines a hard stop and a target. The target is set so that
R/R after the full round-trip cost is clearly above 1.5.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from .engine import OneCoinConfig


@dataclass
class Bar:
    ts: float
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


Signal = dict[str, Any]


def ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    out = [values[0]]
    e = values[0]
    for v in values[1:]:
        e = v * k + e * (1.0 - k)
        out.append(e)
    return out


def atr(bars: list[Bar], period: int = 14) -> list[float]:
    if not bars:
        return []
    trs = [bars[0].high - bars[0].low]
    for i in range(1, len(bars)):
        c, p = bars[i], bars[i - 1]
        trs.append(max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close)))
    k = 2.0 / (period + 1.0)
    out = [trs[0]]
    a = trs[0]
    for tr in trs[1:]:
        a = tr * k + a * (1.0 - k)
        out.append(a)
    return out


def aggregate(bars: list[Bar], seconds: int) -> list[Bar]:
    """Aggregate lower-timeframe bars into fixed buckets (left labelled)."""
    out: list[Bar] = []
    cur_key = None
    o = h = l = c = vol = 0.0
    ts0 = 0.0
    for b in bars:
        key = int(b.ts // seconds)
        if cur_key is None:
            cur_key, ts0 = key, key * seconds
            o, h, l, c, vol = b.open, b.high, b.low, b.close, b.volume
        elif key == cur_key:
            h = max(h, b.high)
            l = min(l, b.low)
            c = b.close
            vol += b.volume
        else:
            out.append(Bar(ts0, o, h, l, c, vol))
            cur_key, ts0 = key, key * seconds
            o, h, l, c, vol = b.open, b.high, b.low, b.close, b.volume
    if cur_key is not None:
        out.append(Bar(ts0, o, h, l, c, vol))
    return out


def make_levels(side: str, entry: float, stop_ref: float,
                cfg: OneCoinConfig, rr_goal: float = 1.6
                ) -> Optional[tuple[float, float]]:
    """Return (stop, target) meeting the stop cap and net R/R goal."""
    sign = 1.0 if side == "long" else -1.0
    stop_dist = (entry - stop_ref) * sign
    if stop_dist <= 0:
        return None
    max_dist = entry * cfg.max_stop_pct
    stop_dist = min(stop_dist, max_dist * 0.999)
    if stop_dist <= 0:
        return None
    stop = entry - sign * stop_dist
    cost_rate = cfg.cost_bp / 10_000.0
    # net reward / net risk = rr_goal, fees on both legs
    target_dist = rr_goal * stop_dist + (rr_goal + 1.0) * entry * cost_rate
    target = entry + sign * target_dist
    return stop, target


# ---------------------------------------------------------------------------
# Rule set 1: EMA trend pullback, filtered by 1h trend.
# ---------------------------------------------------------------------------
def signals_ema_pullback(bars: list[Bar], htf: list[Bar],
                         cfg: OneCoinConfig, warmup: int = 220
                         ) -> list[Optional[Signal]]:
    closes = [b.close for b in bars]
    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    htf_closes = [b.close for b in htf]
    htf_e50 = ema(htf_closes, 50)
    htf_map = {int(b.ts): (c > e) for b, c, e in zip(htf, htf_closes, htf_e50)}
    htf_is_up = [htf_map.get(int(b.ts // 3600) * 3600, False) for b in bars]
    htf_is_down = [htf_map.get(int(b.ts // 3600) * 3600, True) for b in bars]

    out: list[Optional[Signal]] = [None] * len(bars)
    for i in range(max(warmup, 4), len(bars)):
        b, p = bars[i], bars[i - 1]
        if b.close <= 0 or p.close <= 0:
            continue
        prev_up = p.close < e20[i - 1]
        prev_dn = p.close > e20[i - 1]
        if (htf_is_up[i] and e20[i] > e50[i] and prev_up
                and b.close > e20[i] and b.close > b.open):
            swing_low = min(x.low for x in bars[i - 3:i + 1])
            lv = make_levels("long", b.close, swing_low, cfg)
            if lv:
                out[i] = {"side": "long", "entry": b.close,
                          "stop": lv[0], "target": lv[1]}
        elif (not htf_is_down[i] and e20[i] < e50[i] and prev_dn
              and b.close < e20[i] and b.close < b.open):
            swing_high = max(x.high for x in bars[i - 3:i + 1])
            lv = make_levels("short", b.close, swing_high, cfg)
            if lv:
                out[i] = {"side": "short", "entry": b.close,
                          "stop": lv[0], "target": lv[1]}
    return out


# ---------------------------------------------------------------------------
# Rule set 2: Donchian breakout with ATR stop.
# ---------------------------------------------------------------------------
def signals_breakout_atr(bars: list[Bar], htf: list[Bar],
                         cfg: OneCoinConfig, warmup: int = 220
                         ) -> list[Optional[Signal]]:
    atr14 = atr(bars, 14)
    out: list[Optional[Signal]] = [None] * len(bars)
    for i in range(max(warmup, 21), len(bars)):
        b = bars[i]
        window = bars[i - 20:i]
        prev_high = max(x.high for x in window)
        prev_low = min(x.low for x in window)
        a = atr14[i]
        if a <= 0:
            continue
        if b.close > prev_high:
            lv = make_levels("long", b.close, b.close - 1.5 * a, cfg)
            if lv:
                out[i] = {"side": "long", "entry": b.close,
                          "stop": lv[0], "target": lv[1]}
        elif b.close < prev_low:
            lv = make_levels("short", b.close, b.close + 1.5 * a, cfg)
            if lv:
                out[i] = {"side": "short", "entry": b.close,
                          "stop": lv[0], "target": lv[1]}
    return out


# ---------------------------------------------------------------------------
# Rule set 3: Momentum with a higher-timeframe filter.
# ---------------------------------------------------------------------------
def signals_momentum_htf(bars: list[Bar], htf: list[Bar],
                         cfg: OneCoinConfig, warmup: int = 220
                         ) -> list[Optional[Signal]]:
    closes = [b.close for b in bars]
    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    atr14 = atr(bars, 14)
    htf_closes = [b.close for b in htf]
    htf_e20 = ema(htf_closes, 20)
    htf_e50 = ema(htf_closes, 50)
    trend = [1 if a > b else (-1 if a < b else 0)
             for a, b in zip(htf_e20, htf_e50)]
    trend_map = {int(b.ts): t for b, t in zip(htf, trend)}
    htf_trend = [trend_map.get(int(b.ts // 3600) * 3600, 0) for b in bars]

    out: list[Optional[Signal]] = [None] * len(bars)
    for i in range(max(warmup, 12), len(bars)):
        b = bars[i]
        a = atr14[i]
        if a <= 0:
            continue
        mom = b.close - bars[i - 12].close
        if (htf_trend[i] > 0 and e20[i] > e50[i] and b.close > e20[i] and mom > 0):
            lv = make_levels("long", b.close, b.close - 1.2 * a, cfg)
            if lv:
                out[i] = {"side": "long", "entry": b.close,
                          "stop": lv[0], "target": lv[1]}
        elif (htf_trend[i] < 0 and e20[i] < e50[i] and b.close < e20[i]
              and mom < 0):
            lv = make_levels("short", b.close, b.close + 1.2 * a, cfg)
            if lv:
                out[i] = {"side": "short", "entry": b.close,
                          "stop": lv[0], "target": lv[1]}
    return out


STRATEGIES: dict[str, Callable[..., list[Optional[Signal]]]] = {
    "ema_pullback": signals_ema_pullback,
    "breakout_atr": signals_breakout_atr,
    "momentum_htf": signals_momentum_htf,
}
