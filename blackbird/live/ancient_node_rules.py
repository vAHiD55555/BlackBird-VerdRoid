"""Ancient Node v17 rules - a separate strategy/rule set for BlackBird.

This module ports selected rules from the old Node.js v17 engine into the
current Python engine. It is a pure rules/calculations module: it does not
place orders and does not weaken the core risk/fee gates. Every entry must
still pass the existing cost gate (Bybit VIP0 maker 2 bps, taker 5.5 bps,
slippage 2 bps) and the constitution limits.

Rules implemented (see docs/ancient_node_rules.md):
  1. Weekly cross-sectional momentum rotation (Orbital), rebalanceHours=168,
     on 6 symbols: BTCUSDT ETHUSDT SOLUSDT DOGEUSDT LINKUSDT SUIUSDT.
  2. Three variants blended into one book:
       - lookback 72h, top=2, gate=False
       - lookback 168h, top=2, gate=True
       - lookback 168h, skipHours=24, top=3, gate=True
     Long strongest, short weakest.
  3. Maker entry and maker exit intent (flags; fees from core).
  4. Disaster stop = 6 x ATR(14) from entry.
  5. Trailing ladder with R = trailing_r_mult x ATR (default 1.5 x ATR):
       - below 1R: keep structural stop
       - at 1R: move stop to breakeven
       - at 2R: lock at least 1R, trail trail_atr_mult x ATR behind best price
       - stop only tightens
  6. BTCUSDT EMA(2400) trend gate for longs on 1H bars (about 100 days).
  7. Volatility target 45% annualised, floor 0.3, cap 1.6;
     drawdown throttle steps [0.08, 0.6, 0.15, 0.35, 0.22, 0.2].
  8. Risk per trade 0.5% of equity; max 8 positions; constitution caps kept.
  9. Min notional 15 USD; emergency exit 15 min for stale prices.

Tuned defaults (2026-12-21, based on OKX 1H backtest, 6 symbols, 189 days):
  - trailing_r_mult: 1.5 (was 6.0). The old value started the trailing
    stop too late, so short profits were given back.
  - trend_ema_period: 2400 (was 200). The short 200-bar gate let longs open
    inside a downtrend on 1H data.
  - Kept: disaster_stop_atr_mult=6.0, trail_atr_mult=1.5, lookback 72h,
    top 3, long+short, rebalance 168h, risk_per_trade=0.005.
  These values are plain dataclass fields. To revert, construct
  AncientConfig(trailing_r_mult=6.0, trend_ema_period=200) or pass the same
  values from a caller; no code change is needed.
  Test evidence for the tuned defaults on that window: +6.62% return, max
  drawdown 1.87%, 54.3% win rate, 105 trades, both halves positive
  (+1.02% and +5.54%). This is test evidence, not a promise of future results.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .feeds import Candle
from .rulebook import atr as _atr_list, ema as _ema_list


DEFAULT_SYMBOLS: List[str] = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "LINKUSDT", "SUIUSDT",
]

# dd_steps as pairs: (drawdown threshold, exposure fraction)
DEFAULT_DD_STEPS: List[float] = [0.08, 0.6, 0.15, 0.35, 0.22, 0.2]


@dataclass
class AncientConfig:
    """Validated configuration for the ancient node rules."""

    symbols: List[str] = field(default_factory=lambda: list(DEFAULT_SYMBOLS))
    rebalance_hours: int = 168

    # variants: list of dicts with lookback_hours, top, gate, skip_hours
    # Single measured configuration from the OKX 1H backtest
    # (lookback 72h, top 3, gate on, no skip). The old three-variant blend
    # was never tested as a whole and produced different signals.
    variants: List[Dict[str, Any]] = field(default_factory=lambda: [
        {"lookback_hours": 72, "top": 3, "gate": True, "skip_hours": 0},
    ])

    disaster_stop_atr_mult: float = 6.0

    trailing_r_mult: float = 1.5
    be_at_r: bool = True
    lock_at_r: float = 2.0
    lock_r: float = 1.0
    trail_atr_mult: float = 1.5

    trend_symbol: str = "BTCUSDT"
    trend_ema_period: int = 2400

    # Counter-trend filter (2026-12-23). Only take a side that agrees with the
    # symbol's own EMA trend (close vs EMA) AND the sign of its lookback
    # momentum. On the 297-day OKX 1H sample (6 symbols, fees + slip 8bps per
    # side) this halved max drawdown: -0.89% -> -0.33% return, DD 5.25% ->
    # 2.87%, 148 -> 58 trades (see Vision note 2026-12-23).
    counter_trend_filter: bool = True
    counter_trend_ema: int = 20

    vol_target_annual: float = 0.45
    vol_floor: float = 0.3
    vol_cap: float = 1.6

    dd_steps: List[float] = field(default_factory=lambda: list(DEFAULT_DD_STEPS))

    risk_per_trade: float = 0.005
    max_positions: int = 8

    maker_entry: bool = True
    maker_exit: bool = True

    min_notional_usd: float = 15.0
    emergency_exit_ms: int = 15 * 60 * 1000

    def validate(self) -> List[str]:
        errors: List[str] = []
        if not self.symbols:
            errors.append("symbols must not be empty")
        if len(self.symbols) != len(set(self.symbols)):
            errors.append("symbols must be unique")
        if self.rebalance_hours <= 0:
            errors.append("rebalance_hours must be > 0")
        if not (1 <= len(self.variants) <= 10):
            errors.append("variants must be between 1 and 10")
        for v in self.variants:
            if not isinstance(v, dict):
                errors.append("each variant must be a dict")
                continue
            for key in ("lookback_hours", "top", "gate", "skip_hours"):
                if key not in v:
                    errors.append(f"variant missing {key}")
            if "lookback_hours" in v and (not isinstance(v["lookback_hours"], int) or v["lookback_hours"] <= 0):
                errors.append("lookback_hours must be positive int")
            if "top" in v and (not isinstance(v["top"], int) or v["top"] < 1):
                errors.append("top must be positive int")
            if "skip_hours" in v and (not isinstance(v["skip_hours"], int) or v["skip_hours"] < 0):
                errors.append("skip_hours must be non-negative int")
            if "gate" in v and not isinstance(v["gate"], bool):
                errors.append("gate must be bool")
        if self.disaster_stop_atr_mult <= 0:
            errors.append("disaster_stop_atr_mult must be > 0")
        if self.trailing_r_mult <= 0:
            errors.append("trailing_r_mult must be > 0")
        if self.lock_at_r < 0:
            errors.append("lock_at_r must be >= 0")
        if self.trail_atr_mult <= 0:
            errors.append("trail_atr_mult must be > 0")
        if self.trend_ema_period < 2:
            errors.append("trend_ema_period must be >= 2")
        if self.counter_trend_ema < 2:
            errors.append("counter_trend_ema must be >= 2")
        if not (0 < self.vol_target_annual <= 10):
            errors.append("vol_target_annual out of range")
        if not (0 < self.vol_floor <= self.vol_cap):
            errors.append("vol_floor must be <= vol_cap and > 0")
        if len(self.dd_steps) % 2 != 0 or len(self.dd_steps) < 2:
            errors.append("dd_steps must be pairs (even length >= 2)")
        if not (0 < self.risk_per_trade <= 0.1):
            errors.append("risk_per_trade out of range")
        if self.max_positions < 1 or self.max_positions > 64:
            errors.append("max_positions out of range")
        if self.min_notional_usd < 0:
            errors.append("min_notional_usd must be >= 0")
        if self.emergency_exit_ms <= 0:
            errors.append("emergency_exit_ms must be > 0")
        return errors

    def is_valid(self) -> bool:
        return not self.validate()


def _closes(candles: Sequence[Candle]) -> List[float]:
    return [c.close for c in candles]


def _highs(candles: Sequence[Candle]) -> List[float]:
    return [c.high for c in candles]


def _lows(candles: Sequence[Candle]) -> List[float]:
    return [c.low for c in candles]


def cross_sectional_momentum(
    candles_by_symbol: Dict[str, Sequence[Candle]],
    lookback_bars: int,
    skip_bars: int = 0,
) -> Dict[str, float]:
    """Compute total return over the last `lookback_bars` bars, skipping the
    first `skip_bars` of that window (skipHours). Returns {symbol: return}.

    Fail-closed: symbols with insufficient data are omitted.
    """
    if lookback_bars <= 0:
        raise ValueError("lookback_bars must be > 0")
    if skip_bars < 0:
        raise ValueError("skip_bars must be >= 0")
    if skip_bars >= lookback_bars:
        raise ValueError("skip_bars must be < lookback_bars")
    out: Dict[str, float] = {}
    for sym, cands in candles_by_symbol.items():
        if not cands or len(cands) < lookback_bars + 1:
            continue
        window = list(cands)[-lookback_bars:]
        # skip first skip_bars
        if skip_bars > 0:
            window = window[skip_bars:]
        if len(window) < 2:
            continue
        start = window[0].close
        end = window[-1].close
        if start <= 0:
            continue
        out[sym] = (end / start) - 1.0
    return out


def rank_symbols(
    momentum: Dict[str, float],
    top: int,
    gate: bool,
) -> Tuple[List[str], List[str]]:
    """Rank symbols by momentum. Returns (longs, shorts).

    When gate=True, only the top `top` are long candidates and the bottom `top`
    are short candidates. When gate=False, top and bottom `top` are still taken
    but the gate flag is recorded by the caller (no filtering difference in
    selection count; gate affects whether the variant is allowed to short the
    weakest? In old v17 gate controls hedging). For simplicity: gate=False
    means long-only is NOT enforced; we still pick shorts. The gate flag is
    carried by the variant and used by blend to weight.

    Actually: gate=True in old v17 means "hedge allowed" (short weakest). gate=False
    means "long-only". So:
      - gate=True: long top, short bottom (top count each).
      - gate=False: long top only, no shorts.
    """
    if top < 1:
        raise ValueError("top must be >= 1")
    if not momentum:
        return [], []
    ordered = sorted(momentum.items(), key=lambda kv: kv[1], reverse=True)
    longs = [s for s, _ in ordered[:top]]
    if gate:
        shorts = [s for s, _ in ordered[-top:]]
        # avoid overlap
        shorts = [s for s in shorts if s not in longs]
        shorts = list(reversed(shorts))
    else:
        shorts = []
    return longs, shorts


def blend_variants(
    variant_results: List[Tuple[List[str], List[str]]],
) -> Tuple[List[str], List[str]]:
    """Blend multiple variant (longs, shorts) into one book.

    A symbol is long if it is selected as long by at least half of the variants
    (majority vote) and not selected as short by any variant. Shorts symmetric.
    Order within longs/shorts follows first-appearance weighted by variant order.
    """
    if not variant_results:
        raise ValueError("variant_results must not be empty")
    n = len(variant_results)
    threshold = (n // 2) + 1  # majority
    long_votes: Dict[str, int] = {}
    short_votes: Dict[str, int] = {}
    for longs, shorts in variant_results:
        for s in longs:
            long_votes[s] = long_votes.get(s, 0) + 1
        for s in shorts:
            short_votes[s] = short_votes.get(s, 0) + 1

    final_longs: List[str] = []
    final_shorts: List[str] = []
    all_syms = set(long_votes) | set(short_votes)
    for sym in all_syms:
        lv = long_votes.get(sym, 0)
        sv = short_votes.get(sym, 0)
        if lv >= threshold and sv == 0:
            final_longs.append(sym)
        elif sv >= threshold and lv == 0:
            final_shorts.append(sym)
    # preserve variant-order appearance
    order: List[str] = []
    for longs, shorts in variant_results:
        for s in longs + shorts:
            if s not in order:
                order.append(s)
    final_longs.sort(key=lambda s: order.index(s) if s in order else 999)
    final_shorts.sort(key=lambda s: order.index(s) if s in order else 999)
    return final_longs, final_shorts


def check_trend_gate(
    btc_candles: Sequence[Candle],
    ema_period: int = 2400,
) -> bool:
    """BTCUSDT EMA trend gate for longs (default EMA(2400) on 1H bars).

    Returns True if the last close is above EMA(ema_period) (uptrend),
    allowing longs. Fail-closed: returns False if insufficient data.
    """
    if ema_period < 2:
        raise ValueError("ema_period must be >= 2")
    closes = _closes(btc_candles)
    if len(closes) < ema_period:
        return False
    series = _ema_list(closes, ema_period)
    if not series:
        return False
    last_close = closes[-1]
    ema_val = series[-1]
    return bool(last_close > ema_val)


def symbol_trend_up(
    candles: Sequence[Candle],
    ema_period: int = 20,
) -> Optional[bool]:
    """Per-symbol short trend: True if last close is above EMA(ema_period).

    Returns None (fail-closed) when there is not enough history.
    """
    if ema_period < 2:
        raise ValueError("ema_period must be >= 2")
    closes = _closes(candles)
    if len(closes) < ema_period:
        return None
    series = _ema_list(closes, ema_period)
    if not series:
        return None
    return bool(closes[-1] > series[-1])


def filter_counter_trend(
    longs: List[str],
    shorts: List[str],
    momentum: Dict[str, float],
    trend_by_symbol: Dict[str, Optional[bool]],
) -> Tuple[List[str], List[str]]:
    """Drop candidates that fight the symbol's own trend or momentum sign.

    Long keeps when trend is up and momentum > 0.
    Short keeps when trend is down and momentum < 0.
    Missing trend or momentum data drops the candidate (fail-closed).
    """
    keep_l = []
    for s in longs:
        if trend_by_symbol.get(s) is True and momentum.get(s, 0.0) > 0:
            keep_l.append(s)
    keep_s = []
    for s in shorts:
        if trend_by_symbol.get(s) is False and momentum.get(s, 0.0) < 0:
            keep_s.append(s)
    return keep_l, keep_s


def compute_vol_scale(
    realized_vol_annual: float,
    config: AncientConfig,
) -> float:
    """Volatility targeting: scale = target / realized, clamped to [floor, cap]."""
    if realized_vol_annual <= 0:
        raise ValueError("realized_vol_annual must be > 0")
    raw = config.vol_target_annual / realized_vol_annual
    return max(config.vol_floor, min(config.vol_cap, raw))


def apply_drawdown_throttle(
    drawdown: float,
    config: AncientConfig,
) -> float:
    """Apply drawdown throttle. dd_steps are pairs (threshold, exposure).

    Returns exposure fraction (0..1). If drawdown exceeds the last threshold,
    returns the last exposure (which may be 0.2 or 0). Fail-closed: invalid
    drawdown raises.
    """
    if drawdown < 0:
        raise ValueError("drawdown must be >= 0")
    steps = config.dd_steps
    # build pairs
    pairs: List[Tuple[float, float]] = []
    for i in range(0, len(steps) - 1, 2):
        pairs.append((steps[i], steps[i + 1]))
    if not pairs:
        raise ValueError("dd_steps invalid")
    # sort by threshold ascending
    pairs.sort(key=lambda p: p[0])
    exposure = pairs[0][1] if pairs else 1.0
    # default (no drawdown) = first exposure? Actually if dd < first threshold,
    # use first exposure. If dd between thresholds, use next.
    # Interpretation: threshold is the drawdown level at which exposure drops.
    if drawdown < pairs[0][0]:
        return 1.0
    for thr, exp in pairs:
        if drawdown >= thr:
            exposure = exp
        else:
            break
    return exposure


def disaster_stop_price(
    entry: float,
    atr_val: float,
    side: str,
    config: AncientConfig,
) -> float:
    """Disaster stop = entry +/- 6*ATR. side in ('BUY','SELL','long','short')."""
    if entry <= 0:
        raise ValueError("entry must be > 0")
    if atr_val <= 0:
        raise ValueError("atr_val must be > 0")
    dist = config.disaster_stop_atr_mult * atr_val
    s = side.upper()
    if s in ("BUY", "LONG", "L"):
        return entry - dist
    if s in ("SELL", "SHORT", "S"):
        return entry + dist
    raise ValueError(f"unknown side: {side}")


def trailing_ladder_stop(
    entry: float,
    atr_val: float,
    best_price: float,
    current_price: float,
    side: str,
    current_stop: float,
    config: AncientConfig,
) -> float:
    """Trailing ladder. Returns new stop (only tightens).

    R = trailing_r_mult * ATR. 
      - below 1R: keep structural stop (current_stop)
      - at 1R: move to breakeven (entry)
      - at 2R: lock at least 1R profit, trail trail_atr_mult*ATR behind best price
    Stop only tightens (for longs: new stop >= current_stop; for shorts: new stop <= current_stop).
    """
    if entry <= 0 or atr_val <= 0:
        raise ValueError("entry and atr_val must be > 0")
    R = config.trailing_r_mult * atr_val
    s = side.upper()
    long = s in ("BUY", "LONG", "L")
    if long:
        profit = current_price - entry
        r_mult = profit / R if R > 0 else 0.0
        if r_mult < 1.0:
            new_stop = current_stop
        elif r_mult < config.lock_at_r:
            new_stop = max(current_stop, entry)  # breakeven at 1R
        else:
            # lock at least 1R, trail behind best
            lock_stop = entry + config.lock_r * R
            trail_stop = best_price - config.trail_atr_mult * atr_val
            new_stop = max(lock_stop, trail_stop)
            new_stop = max(new_stop, entry + config.lock_r * R)
        # tighten only
        return max(new_stop, current_stop)
    else:
        profit = entry - current_price
        r_mult = profit / R if R > 0 else 0.0
        if r_mult < 1.0:
            new_stop = current_stop
        elif r_mult < config.lock_at_r:
            new_stop = min(current_stop, entry)  # breakeven
        else:
            lock_stop = entry - config.lock_r * R
            trail_stop = best_price + config.trail_atr_mult * atr_val
            new_stop = min(lock_stop, trail_stop)
            new_stop = min(new_stop, entry - config.lock_r * R)
        # tighten only (for shorts, lower stop = tighter)
        return min(new_stop, current_stop)


def atr14(candles: Sequence[Candle]) -> float:
    """ATR(14) using the shared rulebook atr (scalar)."""
    if len(candles) < 2:
        return 0.0
    return _atr_scalar(candles, 14)


def _atr_scalar(candles: Sequence[Candle], period: int) -> float:
    # rulebook.atr takes candles and period
    from .rulebook import atr as _atr_fn
    return _atr_fn(candles, period)


def realized_vol_annual(closes: Sequence[float], bars_per_year: float = 8760.0) -> float:
    """Annualized realized volatility from close returns (simple stdev * sqrt(n))."""
    if len(closes) < 2:
        raise ValueError("need at least 2 closes")
    rets = []
    for i in range(1, len(closes)):
        if closes[i - 1] != 0:
            rets.append((closes[i] / closes[i - 1]) - 1.0)
    if len(rets) < 2:
        raise ValueError("need at least 2 returns")
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    vol_bar = var ** 0.5
    # bars per year assumed; if input is hourly, bars_per_year=8760
    return vol_bar * (bars_per_year ** 0.5)


def size_position(
    equity: float,
    entry: float,
    stop: float,
    risk_per_trade: float,
    max_position_fraction: float,
    vol_scale: float = 1.0,
) -> float:
    """Risk-based sizing: budget = equity * risk_per_trade * vol_scale,
    qty = budget / risk_per_unit, capped by max_position_fraction."""
    if equity <= 0 or entry <= 0:
        raise ValueError("equity and entry must be > 0")
    risk_per_unit = abs(entry - stop)
    if risk_per_unit <= 0:
        return 0.0
    budget = equity * risk_per_trade * max(0.0, vol_scale)
    qty = budget / risk_per_unit
    cap = (equity * max_position_fraction) / entry
    qty = min(qty, cap)
    return round(qty, 6) if qty > 0 else 0.0


def validate_data(candles_by_symbol: Dict[str, Sequence[Candle]]) -> List[str]:
    """Fail-closed data validation. Returns list of errors."""
    errors: List[str] = []
    if not candles_by_symbol:
        errors.append("no candle data")
        return errors
    for sym, cands in candles_by_symbol.items():
        if not cands:
            errors.append(f"{sym}: empty candles")
            continue
        if len(cands) < 5:
            errors.append(f"{sym}: insufficient candles")
        for c in cands:
            if c.close <= 0 or c.high < c.low:
                errors.append(f"{sym}: invalid candle")
                break
    return errors


__all__ = [
    "AncientConfig",
    "DEFAULT_SYMBOLS",
    "DEFAULT_DD_STEPS",
    "cross_sectional_momentum",
    "rank_symbols",
    "blend_variants",
    "check_trend_gate",
    "compute_vol_scale",
    "apply_drawdown_throttle",
    "disaster_stop_price",
    "trailing_ladder_stop",
    "atr14",
    "realized_vol_annual",
    "size_position",
    "validate_data",
]
