"""محاسبه‌گر تقریبی مصرف و هزینه — manع از عبور از محدوده رایگان."""

from __future__ import annotations

from dataclasses import dataclass, field
import time


@dataclass
class CostEstimate:
    tokens_in: int
    tokens_out: int
    cost_usd: float
    within_free_tier: bool
    recommended: bool
    reason: str


@dataclass
class UsageRecord:
    model_id: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    ts: float


class CostCalculator:
    """محاسبه تقریبی هزینه هر فراخوانی و پیگیری مجموع مصرف ماهانه."""

    def __init__(self, monthly_free_budget_usd: float = 10.0) -> None:
        self.monthly_free_budget_usd = monthly_free_budget_usd
        self._usage: list[UsageRecord] = []

    def estimate(self, model_cost_per_1k: float, tokens_in: int,
                 tokens_out: int, model_id: str = "") -> CostEstimate:
        cost = (tokens_in + tokens_out) / 1000.0 * model_cost_per_1k
        monthly = self.monthly_spent_usd()
        within_free = (monthly + cost) <= self.monthly_free_budget_usd
        recommended = within_free and cost <= 0.005
        reason = "در محدوده رایگان" if within_free else "فراتر از سقف رایگان ماهانه"
        if not recommended and within_free:
            reason = "هزینه יחסית بالا برای این کار"
        return CostEstimate(
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost,
            within_free_tier=within_free,
            recommended=recommended,
            reason=reason,
        )

    def record(self, model_id: str, tokens_in: int, tokens_out: int,
               cost_usd: float) -> None:
        self._usage.append(UsageRecord(
            model_id=model_id, tokens_in=tokens_in, tokens_out=tokens_out,
            cost_usd=cost_usd, ts=time.time(),
        ))

    def monthly_spent_usd(self) -> float:
        now = time.time()
        month_start = now - (now % (30 * 86400))
        return sum(r.cost_usd for r in self._usage if r.ts >= month_start)

    def snapshot(self) -> dict:
        return {
            "monthly_spent_usd": round(self.monthly_spent_usd(), 6),
            "monthly_budget_usd": self.monthly_free_budget_usd,
            "remaining_usd": round(max(0.0, self.monthly_free_budget_usd - self.monthly_spent_usd()), 6),
            "calls": len(self._usage),
        }