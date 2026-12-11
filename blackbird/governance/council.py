"""شورای عالی — متشکل از تحلیل‌گران با نقش‌های متضاد.
هدف: یافتن اختلاف، نه اجماع ساده.

بهبود v16: کلاس Board سه‌نفره (port از board.js):
  - افسر ریسک: حجم معامله، سقف اعتماد (confidence floor)، سقف نامن순ی
  - افسر اجرا: کارمزد، عمق، تأخیر JEV، خالص‌گیری پس از هزینه
  - افسر integrité (ناظر): صحت قیمت از منبع دوم (Witness)
وتو واحد مسدود می‌کند؛ امتناع مسدود نمی‌کند.

بهبود v17 (بر اساس پرامپت‌های جدید):
  - وکیل‌مدافع نان‌دارک (NanDark Lawyer): نماینده و preserves منافع شرکت بالادستی NanDark.
    گزارشات وکیل مستقیماً از طریق کانال ویژه تلگرام به کارفرما ارسال می‌شود
    و رونوشت به شورای بلک-buffered ارسال می‌گردد.
  - آستانه اجماع استراتژی: ۷۷٪ (به جای ۷۵٪ قبلی).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import List, Optional

from ..models import Bias, Proposal, Verdict, Vote
from ..immune.witness import Witness


# ============================================================
#  Council فعلی (تحلیل‌گران ۵ نفره) — حفظ شده برای سازگاری
# ============================================================
@dataclass
class Analyst:
    name: str
    bias: Bias

    def vote(self, p: Proposal) -> Vote:
        if self.bias == Bias.AGGRESSIVE:
            verdict = Verdict.APPROVE
            note = "پتانسیل بازده بالا."
        elif self.bias == Bias.CONSERVATIVE:
            verdict = Verdict.APPROVE if p.confidence >= 0.6 else Verdict.REJECT
            note = "نیازمند احتمال موفقیت کافی."
        elif self.bias == Bias.TECHNICAL:
            verdict = Verdict.APPROVE if abs(p.entry - p.target) > 0 else Verdict.REJECT
            note = "بررسی نسبت ریسک/ریوارد تکنیکال."
        elif self.bias == Bias.DEVIL:
            verdict = Verdict.REJECT
            note = "مخالفت ذاتی برای سنجش استحکام."
        else:  # QUANT
            verdict = Verdict.APPROVE if p.confidence >= 0.5 else Verdict.ABSTAIN
            note = "بر مبنای احتمال کمی."
        return Vote(voter=self.name, bias=self.bias, verdict=verdict, note=note)


class Council:
    def __init__(self, analysts: List[Analyst] | None = None) -> None:
        self.analysts = analysts or [
            Analyst("hawk", Bias.AGGRESSIVE),
            Analyst("turtle", Bias.CONSERVATIVE),
            Analyst("chartist", Bias.TECHNICAL),
            Analyst("contrarian", Bias.DEVIL),
            Analyst("quant", Bias.QUANT),
        ]

    def debate(self, proposal: Proposal) -> List[Vote]:
        return [a.vote(proposal) for a in self.analysts]

    @staticmethod
    def disagreement(votes: List[Vote]) -> float:
        if not votes:
            return 0.0
        k = sum(1 for v in votes if v.verdict == Verdict.APPROVE)
        n = len(votes)
        return 1.0 - abs(2 * (k / n) - 1)


# ============================================================
#  Board سه‌نفره (v16) — سه افسر، وتو واحد مسدود می‌کند
# ============================================================
@dataclass
class OfficerVote:
    officer: str
    vote: str          # "approve" | "reject" | "abstain"
    reason: str
    checks: List[dict]


class Board:
    """سه-avsar: ریسک، اجرا، integrité. وتو واحد معامله را مسدود می‌کند."""

    def __init__(self, cfg, risk=None, witness: Optional[Witness] = None,
                 hub=None, jev=None) -> None:
        self.cfg = cfg
        self.risk = risk
        self.witness = witness or Witness()
        self.hub = hub
        self.jev = jev
        self.votes: List[dict] = []
        self.max_votes = 500
        self.stats = {"sessions": 0, "approved": 0, "rejected": 0}

    # ---- officer 1: risk ---------------------------------------------------
    def _risk_officer(self, proposal, sized) -> OfficerVote:
        checks: List[dict] = []
        if self.risk is not None:
            r = self.risk.check({**vars(proposal), "notional": sized.get("notional", 0)})
            if not r.ok:
                return OfficerVote("risk", "reject", f"ریسک: {r.reason}", checks)
        checks.append({"rule": "risk_check", "pass": True})

        floor = getattr(self.cfg, "confidence_floor", 0.55)
        if proposal.confidence < floor:
            return OfficerVote("risk", "reject",
                               f"اعتماد {proposal.confidence:.2f} < سقف {floor:.2f}", checks)
        checks.append({"rule": "confidence_floor", "pass": True})

        min_notional = getattr(self.cfg, "min_notional_usd", 15)
        if sized.get("notional", 0) < min_notional:
            return OfficerVote("risk", "reject",
                               f"نامن순ی ${sized.get('notional', 0):.2f} < سقف ${min_notional}", checks)
        checks.append({"rule": "min_notional", "pass": True})
        return OfficerVote("risk", "approve",
                           f"نامن순ی ${sized.get('notional', 0):.2f} (سقف {getattr(self.cfg, 'max_position_fraction', 0.25)*100:.0f}%)", checks)

    # ---- officer 2: execution ----------------------------------------------
    def _execution_officer(self, proposal) -> OfficerVote:
        checks: List[dict] = []
        feed = self.hub.get(proposal.symbol) if self.hub else None
        book = feed.book() if feed and hasattr(feed, "book") else None
        s = getattr(self.cfg, "strategy", None)
        max_spread = getattr(s, "max_spread_bps", 9) if s else 9
        min_depth = getattr(s, "min_depth_usd", 25000) if s else 25000

        if not book:
            return OfficerVote("execution", "reject", "کتاب سفارش موجود نیست", checks)
        if hasattr(book, "quote_age_ms") and book.quote_age_ms > getattr(self.cfg, "stale_quote_ms", 5000):
            return OfficerVote("execution", "reject",
                               f"سن قیمت {book.quote_age_ms}ms", checks)
        checks.append({"rule": "quote_fresh", "pass": True})

        if hasattr(book, "spread_bps") and book.spread_bps > max_spread:
            return OfficerVote("execution", "reject",
                               f"اسپرد {book.spread_bps:.1f}bps > {max_spread}bps", checks)
        checks.append({"rule": "spread", "pass": True})

        if hasattr(book, "depth_usd") and book.depth_usd > 0 and book.depth_usd < min_depth:
            return OfficerVote("execution", "reject",
                               f"عمق ${book.depth_usd:.0f} < ${min_depth}", checks)
        checks.append({"rule": "depth", "pass": True})

        p99 = self.jev.percentile(99) if self.jev and hasattr(self.jev, "percentile") else 0
        max_latency = getattr(self.cfg, "jev_max_latency_ms", 400)
        if self.jev and p99 > max_latency:
            return OfficerVote("execution", "reject",
                               f"تأخیر JEV p99 {p99}ms > {max_latency}ms", checks)
        checks.append({"rule": "jev_latency", "pass": True})

        cost_bps = (getattr(self.cfg, "maker_fee", 0.0002) * 2 * 100 +
                    getattr(self.cfg, "slip_buffer", 0.0005) * 100 +
                    getattr(book, "spread_bps", 0) * 0.5)
        net = proposal.tp_bps if hasattr(proposal, "tp_bps") else 0
        if net - cost_bps < 4:
            return OfficerVote("execution", "reject",
                               f"خالص‌گیری {net - cost_bps:.1f}bps < 4bps (هزینه {cost_bps:.1f}bps)", checks)
        checks.append({"rule": "net_capture", "pass": True})
        return OfficerVote("execution", "approve",
                           f"اسپرد {getattr(book, 'spread_bps', 0):.1f}bps، عمق ${getattr(book, 'depth_usd', 0):.0f}، خالص {net - cost_bps:.1f}bps", checks)

    # ---- officer 3: integrity (Witness) ------------------------------------
    def _integrity_officer(self, proposal) -> OfficerVote:
        checks: List[dict] = []
        if not getattr(self.cfg, "witness_enabled", True):
            return OfficerVote("integrity", "abstain", "شاهد غیرفعال است", checks)

        feed = self.hub.get(proposal.symbol) if self.hub else None
        local = getattr(feed, "ticker", None) if feed else None
        if not local:
            return OfficerVote("integrity", "reject", "قیمت محلی موجود نیست", checks)

        ref = self.witness.price(proposal.symbol) if hasattr(self.witness, "price") else None
        if not ref:
            checks.append({"rule": "cross_source", "pass": False, "note": "مرجع موجود نیست"})
            return OfficerVote("integrity", "abstain", "مرجع شاهد موجود نیست", checks)

        mid = (local.bid + local.ask) / 2 if hasattr(local, "bid") else local
        ref_price = ref.get("price", ref) if isinstance(ref, dict) else ref
        div_bps = abs(((mid - ref_price) / ref_price) * 10000) if ref_price else 0
        max_div = getattr(self.cfg, "witness_max_divergence_bps", 35)
        if div_bps > max_div:
            return OfficerVote("integrity", "reject",
                               f"اختلاف قیمت {div_bps:.1f}bps vs منبع دوم", checks)
        checks.append({"rule": "cross_source_price", "pass": True,
                       "divergence_bps": round(div_bps, 1)})
        return OfficerVote("integrity", "approve",
                           f"منبع دوم تایید ({div_bps:.1f}bps)", checks)

    # ---- review ------------------------------------------------------------
    def review(self, proposal, sized: dict, learner_bias: float = 0.0) -> dict:
        """اجرای جلسه سه-avsar. خروجی: dict با approved و جزئیات."""
        votes = [
            self._risk_officer(proposal, sized),
            self._execution_officer(proposal),
            self._integrity_officer(proposal),
        ]
        approvals = sum(1 for v in votes if v.vote == "approve")
        vetoes = [v for v in votes if v.vote == "reject"]
        min_approve = getattr(self.cfg, "board_min_approve", 2)
        require_zero_vetoes = getattr(self.cfg, "board_require_zero_vetoes", True)

        approved = (approvals >= min_approve and
                    (not require_zero_vetoes or len(vetoes) == 0) and
                    sized.get("notional", 0) >= getattr(self.cfg, "min_notional_usd", 15))

        veto_reasons = " | ".join(f"{v.officer}:{v.reason}" for v in vetoes)
        decision = {
            "id": f"dec-{int(time.time()*1000)}",
            "approved": approved,
            "approvals": approvals,
            "vetoes": len(vetoes),
            "votes": [{"officer": v.officer, "vote": v.vote,
                       "reason": v.reason, "checks": v.checks} for v in votes],
            "reason": (f"{approvals}/3 تایید" if approved
                       else f"وتو: {veto_reasons}"
                       if vetoes else f"{approvals}/3 تایید (نیاز به {min_approve})"),
        }
        self.stats["sessions"] += 1
        if approved:
            self.stats["approved"] += 1
        else:
            self.stats["rejected"] += 1
        self.votes.append(decision)
        if len(self.votes) > self.max_votes:
            self.votes = self.votes[-self.max_votes:]
        return decision

    def snapshot(self, limit: int = 10) -> dict:
        return {"stats": self.stats, "recent": self.votes[-limit:]}
