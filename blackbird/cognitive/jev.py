"""JEV — مغز استدلال‌گر. پیشنهاد نمی‌دهد؛ ریسک را تعدیل و داوری می‌کند."""

from __future__ import annotations

from typing import List

from ..models import Proposal, Vote, Verdict


class JEV:
    """روی موتور قاعده‌محور سوار می‌شود. کارش تعدیل riskMultiplier و
    داوری میان نظرات متضاد است — نه تولید پیشنهاد."""

    def __init__(self, base_multiplier: float = 1.0) -> None:
        self.base_multiplier = base_multiplier

    def arbitrate(self, proposal: Proposal, votes: List[Vote]) -> tuple[float, str]:
        """خروجی: (riskMultiplier, rationale)."""
        approvals = sum(1 for v in votes if v.verdict == Verdict.APPROVE)
        rejects = sum(1 for v in votes if v.verdict == Verdict.REJECT)
        total = approvals + rejects
        if total == 0:
            return 0.0, "بدون رأی معتبر؛ ریسک صفر."

        agreement = approvals / total
        # اختلاف زیاد -> ریسک کمتر (اصل تضمین حقیقت).
        multiplier = self.base_multiplier * agreement
        # اگر مدل خوش‌بین است ولی اختلاف بالا، محتاط‌تر شو.
        if proposal.confidence > 0.8 and agreement < 0.6:
            multiplier *= 0.5
            note = "خوش‌بینی بالا با اجماع پایین؛ ریسک نصف شد."
        else:
            note = f"اجماع {agreement:.0%}؛ riskMultiplier={multiplier:.2f}."
        return round(multiplier, 4), note