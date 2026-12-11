"""فرمانده (Commander) — رأی شورا را به دستور عملیاتی تبدیل می‌کند.
نه تحلیل‌گر است نه معامله‌گر؛ فقط انطباق با منشور را تضمین می‌کند."""

from __future__ import annotations

from typing import List

from ..models import Decision, Proposal, Verdict, Vote
from .council import Council


class Commander:
    def __init__(self, approval_ratio: float = 0.5) -> None:
        self.approval_ratio = approval_ratio

    def decide(self, proposal: Proposal, votes: List[Vote],
               risk_multiplier: float, hibernation: bool = False) -> Decision:
        if hibernation:
            return Decision(proposal=None, approved=False, risk_multiplier=0.0,
                            reason="حالت خزان/زمستان فعال است.", hibernation=True)
        approvals = sum(1 for v in votes if v.verdict == Verdict.APPROVE)
        ratio = approvals / len(votes) if votes else 0.0
        approved = ratio >= self.approval_ratio and risk_multiplier > 0.0
        reason = (f"نسبت تأیید {ratio:.0%}، riskMultiplier={risk_multiplier:.2f}.")
        return Decision(proposal=proposal, approved=approved,
                        risk_multiplier=risk_multiplier, reason=reason)