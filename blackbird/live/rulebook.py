"""RuleBook: conservative, cost-aware Paper-only signal proposals.

A proposal is emitted only after data integrity, volatility, trend, and
net-of-cost break-even reward/risk checks pass. This module never places orders.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import median
from typing import List, Optional, Sequence

from ..models import Proposal, Side
from .config import LiveConfig
from .feeds import Candle


@dataclass
class RuleConfig:
    ema_fast: int = 20
    ema_slow: int = 100
    atr_period: int = 14
    atr_mult: float = 1.5
    rr: float = 2.0
    min_edge_mult: float = 1.5
    min_atr_mult: float = 1.2
    max_hold_bars: int = 12
    slope_lookback: int = 3

    @classmethod
    def from_strategy(cls, strategy) -> "RuleConfig":
        allowed = set(cls.__dataclass_fields__)
        params = {k: v for k, v in strategy.params.items() if k in allowed}
        return cls(**params)

    def valid(self) -> bool:
        try:
            numeric = (self.atr_mult, self.rr, self.min_edge_mult, self.min_atr_mult)
            return (
                isinstance(self.ema_fast, int) and isinstance(self.ema_slow, int)
                and isinstance(self.atr_period, int) and isinstance(self.slope_lookback, int)
                and self.ema_fast >= 2 and self.ema_slow > self.ema_fast
                and self.atr_period >= 2 and self.slope_lookback >= 1
                and all(math.isfinite(float(v)) for v in numeric)
                and self.atr_mult > 0 and self.rr > 0
                and self.min_edge_mult > 0 and self.min_atr_mult > 0
            )
        except (TypeError, ValueError):
            return False


def ema(values: Sequence[float], period: int) -> List[float]:
    if not values or period < 1:
        return []
    k = 2.0 / (period + 1.0)
    out = [float(values[0])]
    for value in values[1:]:
        out.append(out[-1] + k * (float(value) - out[-1]))
    return out


def atr(candles: Sequence[Candle], period: int) -> float:
    if len(candles) < 2 or period < 1:
        return 0.0
    trs: List[float] = []
    for i in range(1, len(candles)):
        current, previous = candles[i], candles[i - 1]
        trs.append(max(
            current.high - current.low,
            abs(current.high - previous.close),
            abs(current.low - previous.close),
        ))
    window = trs[-period:]
    return sum(window) / len(window) if window else 0.0


def candle_data_quality_reason(candles: Sequence[Candle], now: float,\n                               max_age_sec: Optional[float] = None) -> Optional[str]:
    """Fail closed on malformed, unordered, gapped, or stale OHLCV input."""
    if len(candles) < 2:
        return "insufficient_candles"
    deltas = []
    previous_ts = None
    for index, candle in enumerate(candles):
        try:
            values = (
                float(candle.ts), float(candle.open), float(candle.high),
                float(candle.low), float(candle.close), float(candle.volume),
            )
        except (TypeError, ValueError, AttributeError):
            return f"invalid_candle:{index}"
        if not all(math.isfinite(value) for value in values):
            return f"non_finite_candle:{index}"
        ts, open_p, high_p, low_p, close_p, volume = values
        if min(open_p, high_p, low_p, close_p) <= 0:
            return f"non_positive_price:{index}"
        if volume < 0:
            return f"negative_volume:{index}"
        if high_p < max(open_p, close_p, low_p):
            return f"invalid_high:{index}"
        if low_p > min(open_p, close_p, high_p):
            return f"invalid_low:{index}"
        if previous_ts is not None:
            delta = ts - previous_ts
            if delta <= 0:
                return f"non_increasing_timestamp:{index}"
            deltas.append(delta)
        previous_ts = ts

    typical_interval = median(deltas[-20:]) if deltas else 0.0
    if typical_interval <= 0:
        return "invalid_interval"
    max_gap = max(typical_interval * 3.0, typical_interval + 30.0)
    if any(delta > max_gap for delta in deltas):
        return "missing_candles_gap"
    if max_age_sec is not None:
        age = float(now) - float(candles[-1].ts)
        if age < -30.0:
            return "future_candle"
        if age > float(max_age_sec):
            return "stale_candles"
    return None


def net_reward_risk(entry: float, stop: float, target: float,
                    side: Side, round_trip_cost: float) -> float:
    """Net reward / risk after charging full round-trip fees and slippage."""
    try:
        if not all(math.isfinite(float(v)) for v in
                   (entry, stop, target, round_trip_cost)):
            return 0.0
        entry, stop, target, cost = map(
            float, (entry, stop, target, round_trip_cost)
        )
    except (TypeError, ValueError):
        return 0.0
    if entry <= 0 or cost < 0:
        return 0.0
    if side == Side.BUY:
        gross_risk, gross_reward = entry - stop, target - entry
    else:
        gross_risk, gross_reward = stop - entry, entry - target
    net_risk = gross_risk + cost
    net_reward = gross_reward - cost
    if gross_risk <= 0 or gross_reward <= 0 or net_reward <= 0:
        return 0.0
    return net_reward / net_risk if net_risk > 0 else 0.0


class RuleBook:
    """Generate a Proposal or None. Execution remains outside this class."""

    scout = "rulebook"

    def __init__(self, cfg: LiveConfig, rules: RuleConfig | None = None) -> None:
        self.cfg = cfg
        self.rules = rules or RuleConfig()

    def cost_price(self, price: float) -> float:
        """Round-trip taker fees plus two-sided slippage buffer, in price units."""
        return price * self.cfg.round_trip_cost

    def edge(self, fast: float, slow: float) -> float:
        return abs(fast - slow)

    def data_quality_reason(self, candles: Sequence[Candle], now: float) -> Optional[str]:
        return candle_data_quality_reason(candles, now)

    def evaluate(self, candles: Sequence[Candle], price: float, symbol: str,
                 equity: float, trades_today: int, last_trade_ts: float,
                 now: float) -> Optional[Proposal]:
        cfg = self.cfg
        rules = self.rules
        if not rules.valid():
            return None
        try:
            if not all(math.isfinite(float(v)) for v in (price, equity, now)):
                return None
            price, equity, now = float(price), float(equity), float(now)
        except (TypeError, ValueError):
            return None
        if equity <= 0 or price <= 0:
            return None
        if trades_today >= cfg.max_trades_day:
            return None
        if last_trade_ts and (now - last_trade_ts) < cfg.cooldown_sec:
            return None
        if len(candles) < rules.ema_slow + rules.slope_lookback:
            return None
        if self.data_quality_reason(candles, now) is not None:
            return None

        closes = [c.close for c in candles]
        fast_series = ema(closes, rules.ema_fast)
        slow_series = ema(closes, rules.ema_slow)
        fast, slow = fast_series[-1], slow_series[-1]
        fast_prev = fast_series[-1 - rules.slope_lookback]
        current_atr = atr(candles, rules.atr_period)
        cost = self.cost_price(price)
        if not all(math.isfinite(v) for v in (fast, slow, fast_prev, current_atr, cost)):
            return None
        if current_atr <= 0 or cost <= 0:
            return None
        if current_atr < rules.min_atr_mult * cost:
            return None

        edge = self.edge(fast, slow)
        if edge < rules.min_edge_mult * cost:
            return None

        if fast > slow and fast > fast_prev and price > slow:
            side = Side.BUY
        elif fast < slow and fast < fast_prev and price < slow:
            side = Side.SELL
        else:
            return None

        stop_distance = rules.atr_mult * current_atr
        if side == Side.BUY:
            stop, target = price - stop_distance, price + rules.rr * stop_distance
        else:
            stop, target = price + stop_distance, price - rules.rr * stop_distance
        if stop <= 0 or target <= 0:
            return None

        net_rr = net_reward_risk(price, stop, target, side, cost)
        # Net reward must exceed net risk after round-trip fees and slippage.
        if net_rr < 1.0:
            return None

        edge_ratio = edge / cost
        confidence = max(0.5, min(0.9, 0.5 + 0.1 * (edge_ratio - rules.min_edge_mult) / 3))
        rationale = (
            f"EMA{rules.ema_fast}/EMA{rules.ema_slow}; edge={edge:.4f} "
            f"({edge_ratio:.2f}x round-trip cost); ATR={current_atr:.4f}; "
            f"gross RR={rules.rr:.2f}; net RR={net_rr:.2f} after fees/slippage; "
            f"risk={cfg.risk_per_trade:.2%} of equity."
        )
        return Proposal(
            scout=self.scout, side=side, symbol=symbol,
            entry=round(price, 8), stop=round(stop, 8),
            target=round(target, 8), rationale=rationale,
            confidence=round(confidence, 4),
        )

    def size(self, proposal: Proposal, equity: float,
             risk_multiplier: float = 1.0) -> float:
        risk_per_unit = abs(proposal.entry - proposal.stop)
        if risk_per_unit <= 0 or proposal.entry <= 0 or equity <= 0:
            return 0.0
        budget = equity * self.cfg.risk_per_trade * max(0.0, risk_multiplier)
        qty = budget / risk_per_unit
        cap = (equity * self.cfg.max_position_fraction) / proposal.entry
        qty = min(qty, cap)
        return round(qty, 6) if qty > 0 else 0.0
