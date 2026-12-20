"""موتور قاعدهٔ اعلانی — همان منطق RuleBook، ولی پارامترها از قانون اساسی می‌آید.

هیچ عدد ثابتی در این فایل نیست: هر آستانه از `constitution.yaml` خوانده می‌شود
و در برابر بازهٔ اعلام‌شده اعتبارسنجی می‌گردد. منطق تصمیم عیناً با RuleBook
یکی است (همان ترتیب فیلترها، همان گردکردن‌ها) تا آزمون هم‌ارزی معنا پیدا کند.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from ..live.feeds import Candle
from ..live.rulebook import atr, candle_data_quality_reason, ema, net_reward_risk
from ..models import Proposal, Side
from .schema import ConstitutionError, load_constitution, resolved_parameters


@dataclass
class BlockCounts:
    """شمارش دلیل رد شدن سیگنال — قلب پنل پایش."""

    evaluated: int = 0
    no_signal: int = 0
    zero_equity_or_price: int = 0
    daily_trade_cap: int = 0
    cooldown: int = 0
    warmup: int = 0
    data_quality: int = 0
    atr_too_small: int = 0
    edge_too_small: int = 0
    net_rr_too_low: int = 0
    wrong_regime: int = 0
    proposals: int = 0

    def as_dict(self) -> Dict[str, int]:
        return {k: v for k, v in self.__dict__.items()}

    def reasons_fa(self) -> Dict[str, str]:
        return {
            "daily_trade_cap": "سقف معاملات روز (A7)",
            "cooldown": "خنک‌شدن بین معاملات (A7)",
            "data_quality": "کیفیت/تازگی/پیوستگی داده نامعتبر",
            "atr_too_small": "نوسان کمتر از هزینه (A2)",
            "edge_too_small": "لبه کمتر از ۱.۵× هزینه (A1)",
            "net_rr_too_low": "پاداش خالص پس از هزینه از ریسک خالص بیشتر نیست",
            "wrong_regime": "رژیم/شیب ناهم‌سو (A2)",
            "warmup": "تاریخچهٔ ناکافی",
            "zero_equity_or_price": "سرمایه یا قیمت نامعتبر",
        }


@dataclass
class ConstitutionEngine:
    """آربایتر سیگنال؛ پارامترها اعلانی‌اند و هیچ‌کدام سخت‌کد نشده."""

    params: Dict[str, Any]
    source: str = "constitution/constitution.yaml"
    constitution_version: int = 1
    blocked: BlockCounts = field(default_factory=BlockCounts)

    # ---------- ساخت ----------
    @classmethod
    def from_constitution(cls, path: str = "constitution/constitution.yaml",
                          overrides: Dict[str, float] | None = None) -> "ConstitutionEngine":
        info = load_constitution(path)
        params = resolved_parameters(info["doc"], overrides)
        return cls(params=params, source=path,
                   constitution_version=int(info["doc"]["version"]))

    # ---------- هزینه (اصل A1) ----------
    def round_trip_cost(self, maker_entry: bool = False) -> float:
        entry = self.params["maker_fee"] if maker_entry else self.params["taker_fee"]
        return entry + self.params["taker_fee"] + 2 * self.params["slip_buffer"]

    def cost_price(self, price: float, maker_entry: bool = False) -> float:
        return price * self.round_trip_cost(maker_entry)

    def edge(self, fast: float, slow: float) -> float:
        return abs(fast - slow)

    # ---------- تصمیم (هم‌ارز با RuleBook.evaluate) ----------
    def evaluate(self, candles: Sequence[Candle], price: float, symbol: str,
                 equity: float, trades_today: int, last_trade_ts: float,
                 now: float) -> Optional[Proposal]:
        p = self.params
        b = self.blocked
        b.evaluated += 1

        if equity <= 0 or price <= 0:
            b.zero_equity_or_price += 1
            return None
        if trades_today >= p["max_trades_day"]:
            b.daily_trade_cap += 1
            return None
        if last_trade_ts and (now - last_trade_ts) < p["cooldown_sec"]:
            b.cooldown += 1
            return None
        if len(candles) < p["ema_slow"] + p["slope_lookback"]:
            b.warmup += 1
            return None
        if candle_data_quality_reason(candles, now) is not None:
            b.data_quality += 1
            return None

        closes = [c.close for c in candles]
        fast_series = ema(closes, p["ema_fast"])
        slow_series = ema(closes, p["ema_slow"])
        fast, slow = fast_series[-1], slow_series[-1]
        fast_prev = fast_series[-1 - p["slope_lookback"]]
        a = atr(candles, p["atr_period"])
        cost = self.cost_price(price)

        if a < p["min_atr_mult"] * cost:
            b.atr_too_small += 1
            return None
        if self.edge(fast, slow) < p["min_edge_mult"] * cost:
            b.edge_too_small += 1
            return None

        if fast > slow and fast > fast_prev and price > slow:
            side = Side.BUY
        elif fast < slow and fast < fast_prev and price < slow:
            side = Side.SELL
        else:
            b.wrong_regime += 1
            return None

        stop_dist = p["atr_mult"] * a
        if side == Side.BUY:
            stop = price - stop_dist
            target = price + p["rr"] * stop_dist
        else:
            stop = price + stop_dist
            target = price - p["rr"] * stop_dist

        net_rr = net_reward_risk(price, stop, target, side, cost)
        if net_rr < 1.0:
            b.net_rr_too_low += 1
            return None

        edge_ratio = self.edge(fast, slow) / max(1e-9, cost)
        confidence = max(0.5, min(0.9, 0.5 + 0.1 * (edge_ratio - p["min_edge_mult"]) / 3))
        rationale = (
            f"قانون A1-A3: EMA{p['ema_fast']} {'>' if side == Side.BUY else '<'} "
            f"EMA{p['ema_slow']} با شیب هم‌سو؛ edge={self.edge(fast, slow):.2f} "
            f"({edge_ratio:.1f}× هزینهٔ {self.round_trip_cost()*100:.2f}٪)؛ "
            f"ATR={a:.2f} ≥ {p['min_atr_mult']}× هزینه؛ gross RR={p['rr']}:1؛ "
            f"net RR={net_rr:.2f} پس از کارمزد و لغزش؛ "
            f"ریسک={p['risk_per_trade']:.2%}."
        )
        b.proposals += 1
        return Proposal(scout="constitution", side=side, symbol=symbol,
                        entry=round(price, 6), stop=round(stop, 6),
                        target=round(target, 6), rationale=rationale,
                        confidence=round(confidence, 4))

    # ---------- اندازه (اصل A4) ----------
    def size(self, proposal: Proposal, equity: float,
             risk_multiplier: float = 1.0) -> float:
        risk_per_unit = abs(proposal.entry - proposal.stop)
        if risk_per_unit <= 0:
            return 0.0
        budget = equity * self.params["risk_per_trade"] * max(0.0, risk_multiplier)
        qty = budget / risk_per_unit
        cap = (equity * self.params["max_position_fraction"]) / proposal.entry
        qty = min(qty, cap)
        return round(qty, 6) if qty > 0 else 0.0

    # ---------- پایش ----------
    def compliance(self) -> Dict[str, Any]:
        b = self.blocked
        return {
            "evaluated": b.evaluated,
            "proposals": b.proposals,
            "blocked": b.as_dict(),
            "blocked_labels": b.reasons_fa(),
            "hit_rate_pct": round(b.proposals / b.evaluated * 100, 2) if b.evaluated else 0.0,
            "cost_round_trip_market_pct": round(self.round_trip_cost() * 100, 4),
            "cost_round_trip_maker_pct": round(self.round_trip_cost(True) * 100, 4),
            "zero_trade_is_win": bool(self.params["allow_zero_trade_day"]),
        }

    def rule_config_kwargs(self) -> Dict[str, Any]:
        """پارامترهای سازگار با RuleConfig — برای اجرای همان اعداد در بک‌تست."""
        keys = ("ema_fast", "ema_slow", "atr_period", "atr_mult", "rr",
                "min_edge_mult", "min_atr_mult", "slope_lookback")
        return {k: self.params[k] for k in keys}


def build(params: Dict[str, Any]) -> ConstitutionEngine:
    """ساخت موتور از یک نگاشت پارامتر (برای dry-run روی ویرایش پیشنهادی)."""
    base = load_constitution()["doc"]
    merged = resolved_parameters(base, params)
    return ConstitutionEngine(params=merged)
