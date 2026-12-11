"""Dolphin — نگهبان ریسک مستقل با حق وتوی یک‌نفره."""

from __future__ import annotations

from ..models import Proposal


class Dolphin:
    """برخلاف شورا، می‌تواند هر پیشنهادی را به تنهایی وتو کند."""

    def __init__(self, max_confidence_gap: float = 0.4) -> None:
        self.max_confidence_gap = max_confidence_gap

    def review(self, proposal: Proposal) -> tuple[bool, str]:
        """خروجی: (تأیید, دلیل). False یعنی وتو."""
        if proposal.confidence < 0.3:
            return False, "اطمینان بسیار پایین؛ وتو."
        rr = abs(proposal.target - proposal.entry) / max(1e-9, abs(proposal.entry - proposal.stop))
        if rr < 1.0:
            return False, f"ریسک/ریوارد نامتعادل ({rr:.2f})؛ وتو."
        return True, f"تأیید؛ R/R={rr:.2f}."