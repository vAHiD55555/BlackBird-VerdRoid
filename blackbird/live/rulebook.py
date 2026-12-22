"""قانون‌نامه (RuleBook) — استراتژی پیش‌فرض، فقط پیرو قوانین، بدون هیچ AI.

اصل سودآوری حداقلی:
  فقط وقتی وارد می‌شویم که «لبهٔ قیمتی» (edge) چند برابر «هزینهٔ رفت‌وبرگشت»
  باشد و ATR به‌قدری بزرگ باشد که حد ضرر، نویز بازار را نخورد.
  در غیر این صورت = صفر معامله = صفر ضرر (بقا مقدم بر سود).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence

from ..models import Proposal, Side
from .config import LiveConfig
from .feeds import Candle
from .instruments import is_forex_symbol, normalize_symbol, split_forex_symbol


@dataclass
class RuleConfig:
    ema_fast: int = 20
    ema_slow: int = 100
    atr_period: int = 14
    atr_mult: float = 1.5      # فاصلهٔ حد ضرر بر حسب ATR
    rr: float = 2.0            # نسبت ریوارد به ریسک
    min_edge_mult: float = 1.5  # edge باید ≥ ۱.۵ برابر هزینه باشد
    min_atr_mult: float = 1.2   # ATR باید ≥ ۱.۲ برابر هزینه باشد
    max_hold_bars: int = 12
    slope_lookback: int = 3

    @classmethod
    def from_strategy(cls, strategy) -> "RuleConfig":
        """ساخت پیکربندی از پارامترهای یک استراتژی بانک (داده، نه کد)."""
        allowed = {f for f in cls.__dataclass_fields__}
        params = {k: v for k, v in strategy.params.items() if k in allowed}
        return cls(**params)


def ema(values: Sequence[float], period: int) -> List[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(out[-1] + k * (float(v) - out[-1]))
    return out


def atr(candles: Sequence[Candle], period: int) -> float:
    if len(candles) < 2:
        return 0.0
    trs: List[float] = []
    for i in range(1, len(candles)):
        c, p = candles[i], candles[i - 1]
        trs.append(max(c.high - c.low,
                       abs(c.high - p.close),
                       abs(c.low - p.close)))
    window = trs[-period:] if len(trs) >= period else trs
    return sum(window) / len(window) if window else 0.0


@dataclass
class Rejection:
    """دلیل ساخت‌یافتهٔ رد پیشنهاد (برای داشبورد و پایش)."""

    code: str
    label_fa: str


REJECTION_LABELS = {
    "zero_equity_or_price": "سرمایه یا قیمت نامعتبر",
    "daily_trade_cap": "سقف معاملات روز (A7)",
    "cooldown": "کول‌داون بین معامله‌ها (A7)",
    "warmup": "تاریخچهٔ ناکافی (وانمایی)",
    "atr_too_small": "نوسان (ATR) کمتر از مضرب هزینه (A2)",
    "edge_too_small": "لبه (edge) کمتر از ۱.۵× هزینه (A1)",
    "wrong_regime": "رژیم/شیب ناهم‌سو با قیمت (A2)",
}


class RuleBook:
    """تولیدکنندهٔ-only پیشنهاد؛ خروجی: Proposal یا None (بدون معامله)."""

    scout = "rulebook"

    def __init__(self, cfg: LiveConfig, rules: RuleConfig | None = None) -> None:
        self.cfg = cfg
        self.rules = rules or RuleConfig()
        self.last_rejection: Optional[Rejection] = None
        # Forex overrides the crypto fee fraction with observed spread + commission.
        self.cost_override: Optional[float] = None

    # ---------- ابزار ----------
    def cost_price(self, price: float) -> float:
        """هزینهٔ رفت‌وبرگشت + بافر لغزش، برحسب قیمت."""
        if self.cost_override is not None:
            return price * float(self.cost_override)
        return price * self.cfg.round_trip_cost

    def edge(self, fast: float, slow: float) -> float:
        return abs(fast - slow)

    # ---------- قاعدهٔ اصلی ----------
    def evaluate(self, candles: Sequence[Candle], price: float, symbol: str,
                 equity: float, trades_today: int, last_trade_ts: float,
                 now: float) -> Optional[Proposal]:
        r = self.cfg
        ru = self.rules
        if equity <= 0 or price <= 0:
            self.last_rejection = Rejection(
                "zero_equity_or_price", REJECTION_LABELS["zero_equity_or_price"])
            return None
        if trades_today >= r.max_trades_day:
            self.last_rejection = Rejection(
                "daily_trade_cap", REJECTION_LABELS["daily_trade_cap"])
            return None
        if last_trade_ts and (now - last_trade_ts) < r.cooldown_sec:
            self.last_rejection = Rejection(
                "cooldown", REJECTION_LABELS["cooldown"])
            return None
        if len(candles) < ru.ema_slow + ru.slope_lookback:
            self.last_rejection = Rejection(
                "warmup", REJECTION_LABELS["warmup"])
            return None

        closes = [c.close for c in candles]
        fast_series = ema(closes, ru.ema_fast)
        slow_series = ema(closes, ru.ema_slow)
        fast, slow = fast_series[-1], slow_series[-1]
        fast_prev = fast_series[-1 - ru.slope_lookback]
        a = atr(candles, ru.atr_period)
        cost = self.cost_price(price)

        # ۱) فیلتر هزینه: ATR باید بزرگ‌تر از مضرب هزینه باشد
        if a < ru.min_atr_mult * cost:
            self.last_rejection = Rejection(
                "atr_too_small", REJECTION_LABELS["atr_too_small"])
            return None
        # ۲) فیلتر لبه: اختلاف EMA باید چند برابر هزینه باشد
        edge = self.edge(fast, slow)
        if edge < ru.min_edge_mult * cost:
            self.last_rejection = Rejection(
                "edge_too_small", REJECTION_LABELS["edge_too_small"])
            return None

        # ۳) جهت: هم‌سو با شیب EMA سریع و موقعیت قیمت
        if fast > slow and fast > fast_prev and price > slow:
            side = Side.BUY
        elif fast < slow and fast < fast_prev and price < slow:
            side = Side.SELL
        else:
            self.last_rejection = Rejection(
                "wrong_regime", REJECTION_LABELS["wrong_regime"])
            return None

        stop_dist = ru.atr_mult * a
        if side == Side.BUY:
            stop = price - stop_dist
            target = price + ru.rr * stop_dist
        else:
            stop = price + stop_dist
            target = price - ru.rr * stop_dist

        edge_ratio = edge / max(1e-9, cost)
        confidence = max(0.5, min(0.9, 0.5 + 0.1 * (edge_ratio - ru.min_edge_mult) / 3))
        rationale = (
            f"قاعده: EMA{ru.ema_fast} {'>' if side == Side.BUY else '<'} EMA{ru.ema_slow} "
            f"با شیب هم‌سو؛ edge={edge:.2f} ({edge_ratio:.1f}× هزینه) "
            f"ATR={a:.2f} (≥{ru.min_atr_mult}× هزینه)؛ R:R={ru.rr}:1؛ "
            f"ریسک هر معامله={r.risk_per_trade:.2%} سرمایه."
        )
        return Proposal(scout=self.scout, side=side, symbol=symbol,
                        entry=round(price, 6), stop=round(stop, 6),
                        target=round(target, 6), rationale=rationale,
                        confidence=round(confidence, 4))

    def evaluate_with_code(self, candles: Sequence[Candle], price: float,
                           symbol: str, equity: float, trades_today: int,
                           last_trade_ts: float, now: float):
        """همان evaluate با خروجی ساخت‌یافته: (Proposal|None, Rejection|None)."""
        prop = self.evaluate(candles, price, symbol, equity,
                             trades_today, last_trade_ts, now)
        return prop, self.last_rejection

    # ---------- اندازهٔ پوزیشن ----------
    def size(self, proposal: Proposal, equity: float,
             risk_multiplier: float = 1.0) -> float:
        risk_per_unit = abs(proposal.entry - proposal.stop)
        if risk_per_unit <= 0:
            return 0.0
        budget = equity * self.cfg.risk_per_trade * max(0.0, risk_multiplier)
        qty = budget / risk_per_unit
        if is_forex_symbol(proposal.symbol):
            # Forex units are base-currency units; cap margin, not notional,
            # with the same max_position_fraction discipline and leverage.
            pair = split_forex_symbol(proposal.symbol) or ("", "")
            base, quote = pair
            notional_per_unit = proposal.entry if quote == "USD" else 1.0
            leverage = max(1.0, float(getattr(self.cfg, "forex_leverage", 50.0)))
            cap = (equity * self.cfg.max_position_fraction * leverage) / max(1e-9, notional_per_unit)
        else:
            cap = (equity * self.cfg.max_position_fraction) / proposal.entry
        qty = min(qty, cap)
        return round(qty, 6) if qty > 0 else 0.0
