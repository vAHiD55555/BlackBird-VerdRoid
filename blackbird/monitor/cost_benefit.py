"""فیلتر هزینه و فایده — راستی‌آزمای ایده‌ها قبل از ارجاع به وزارت."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional


@dataclass
class CostBenefitResult:
    idea_id: str
    accepted: bool
    cost_score: float      # 0 تا 1 (کمتر بهتر)
    benefit_score: float   # 0 تا 1 (بیشتر بهتر)
    net_score: float       # benefit - cost
    reason: str
    evaluated_at: float


class CostBenefitFilter:
    """راستی‌آزمای ایده‌های جدید بر اساس هزینه و فایده."""

    def __init__(self, min_net_score: float = 0.2) -> None:
        self.min_net_score = min_net_score
        self.evaluations: list[CostBenefitResult] = []

    def evaluate(self, idea) -> CostBenefitResult:
        """ارزیابی یک ایده (SourceIyea یا dict)."""
        title = getattr(idea, "title", "") or str(idea.get("title", ""))
        relevance = getattr(idea, "relevance_score", 0.5)
        trust = getattr(idea, "trust_score", 0.5)

        # هزینه: پیچیدگی پیاده‌سازی (تخمین بر اساس طول عنوان و نوع منبع)
        complexity = min(1.0, len(title) / 200.0)
        cost_score = 0.5 * complexity + 0.5 * (1.0 - trust)

        # فایده: relevance × trust
        benefit_score = 0.6 * relevance + 0.4 * trust

        net_score = benefit_score - cost_score
        accepted = net_score >= self.min_net_score

        result = CostBenefitResult(
            idea_id=getattr(idea, "id", "") or str(idea.get("id", "")),
            accepted=accepted,
            cost_score=round(cost_score, 3),
            benefit_score=round(benefit_score, 3),
            net_score=round(net_score, 3),
            reason=("تایید شد" if accepted else "رد شد — نوساد فایده خالص"),
            evaluated_at=time.time(),
        )
        self.evaluations.append(result)
        return result

    def snapshot(self) -> dict:
        return {
            "min_net_score": self.min_net_score,
            "total_evaluated": len(self.evaluations),
            "accepted": sum(1 for e in self.evaluations if e.accepted),
            "recent": [e.__dict__ for e in self.evaluations[-10:]],
        }