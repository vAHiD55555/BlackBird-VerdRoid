"""موتور قاعده‌محور (بدون هیچ هوش مصنوعی)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List

from ..models import Account, Decision, Order, Proposal, Side


@dataclass
class RiskLimits:
    # قانون اساسی بلک‌برد: ریسک هر معامله ۰.۵٪ و سقف هر پوزیشن ۲۰٪ سرمایه
    max_risk_per_trade: float = 0.005
    max_position_fraction: float = 0.20


class CoreEngine:
    """موتور اصلی: دستورات را اجرا و محدودیت‌های سخت سرمایه را رعایت می‌کند.
    بدون AI کار می‌کند — ستون فقرات بقا."""

    def __init__(self, account: Account, limits: RiskLimits | None = None) -> None:
        self.account = account
        self.limits = limits or RiskLimits()

    def size_position(self, proposal: Proposal, risk_multiplier: float) -> float:
        """حجم را بر اساس ریسک هر معامله و فاصله تا stop محاسبه می‌کند."""
        risk_per_unit = abs(proposal.entry - proposal.stop)
        if risk_per_unit <= 0:
            return 0.0
        risk_budget = self.account.equity * self.limits.max_risk_per_trade * risk_multiplier
        qty = risk_budget / risk_per_unit
        max_qty = (self.account.equity * self.limits.max_position_fraction) / proposal.entry
        return round(min(qty, max_qty), 6)

    def build_order(self, decision: Decision) -> Order | None:
        if not decision.approved or decision.proposal is None:
            return None
        if self.account.halted:
            return None
        p = decision.proposal
        qty = self.size_position(p, decision.risk_multiplier)
        if qty <= 0:
            return None
        return Order(symbol=p.symbol, side=p.side, quantity=qty, price=p.entry, maker=True)