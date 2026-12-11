"""اکوسیستم کامل — تمام ۵ لایه را در یک چرخه حیات هماهنگ می‌کند."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import List, Optional

from .cognitive.angrybird import AngryBird
from .cognitive.jev import JEV
from .cognitive.scouts import DEFAULT_SCOUTS, Scout
from .core.engine import CoreEngine
from .core.execution import ExecutionUnit
from .core.killswitch import KillSwitch
from .evolution.journal import Journal
from .evolution.learner import Learner, Outcome
from .governance.commander import Commander
from .governance.council import Council
from .governance.crisis import CrisisProtocol
from .immune.auditors import Auditor, Lawyer
from .immune.dolphin import Dolphin
from .immune.witness import Witness
from .live.risk_limits import RiskLimits
from .models import Account, AuditReport, Decision, MarketData, Order, Proposal


@dataclass
class CycleResult:
    proposal: Optional[Proposal]
    decision: Decision
    order: Optional[Order]
    journal_ok: bool
    audits: List[AuditReport] = field(default_factory=list)
    vetoes: int = 0
    step: str = "done"


class BlackBird:
    """اکوسیستم کامل — تمام ۵ لایه را در یک چرخه حیات هماهنگ می‌کند."""

    def __init__(self, account: Account) -> None:
        # لایه ۱
        self.account = account
        self.killswitch = KillSwitch(account)
        self.risk_limits = RiskLimits.from_account(account)
        self.engine = CoreEngine(account)
        self.execution = ExecutionUnit()
        # لایه ۲
        self.scouts: List[Scout] = list(DEFAULT_SCOUTS)
        self.jev = JEV()
        self.angrybird = AngryBird()
        # لایه ۳
        self.council = Council()
        self.commander = Commander()
        self.crisis = CrisisProtocol()
        # لایه ۴
        self.dolphin = Dolphin()
        self.witness = Witness()
        self.auditor = Auditor()
        self.lawyer = Lawyer()
        # لایه ۵
        self.learner = Learner()
        self.journal = Journal()

    def run_cycle(self, data: MarketData,
                  price_bybit: float | None = None,
                  price_binance: float | None = None) -> CycleResult:
        j = self.journal
        audits: List[AuditReport] = []
        vetoes = 0

        # آغاز روز مالی + تغذیهٔ KillSwitch با equity جاری (حیاتی برای توقف خودکار)
        self._roll_day()
        self.killswitch.update_equity(self.account.equity)

        # بررسی محدودیت‌های سخت ریسک (Fail-Safe)
        if self.risk_limits.check_daily_loss(self.account.start_of_day_equity, self.account.equity):
            self.killswitch.halt()
            d = Decision(None, False, 0.0, f"توقف روزانه: ضرر ≥ {self.risk_limits.max_daily_loss_pct*100:.0f}٪")
            j.append("daily_loss_halt", {"equity": self.account.equity,
                                          "start_of_day": self.account.start_of_day_equity})
            return CycleResult(None, d, None, j.verify(), step="daily_loss_halt")

        if self.risk_limits.check_drawdown(self.account.peak_equity, self.account.equity):
            self.killswitch.halt()
            d = Decision(None, False, 0.0, f"Kill Switch: دراوداون ≥ {self.risk_limits.kill_switch_drawdown_pct*100:.0f}٪")
            j.append("kill_switch", {"equity": self.account.equity,
                                      "peak": self.account.peak_equity})
            return CycleResult(None, d, None, j.verify(), step="kill_switch")

        # کول‌داون پس از باخت‌های متوالی (حلقهٔ مفقودهٔ نسخهٔ قبل)
        now = time.time()
        if now < self.account.cooldown_until:
            remaining = int(self.account.cooldown_until - now)
            d = Decision(None, False, 0.0, f"کول‌داون پس از {self.account.consecutive_losses} باخت متوالی — {remaining} ثانیه")
            j.append("cooldown", {"remaining_sec": remaining,
                                   "consecutive_losses": self.account.consecutive_losses})
            return CycleResult(None, d, None, j.verify(), step="cooldown")

        # سقف معاملات روز
        if self.account.trades_today >= self.risk_limits.max_trades_per_day:
            d = Decision(None, False, 0.0, f"سقف معاملات روز ({self.risk_limits.max_trades_per_day}) پر شده است")
            j.append("max_trades", {"trades_today": self.account.trades_today})
            return CycleResult(None, d, None, j.verify(), step="max_trades")

        # Fail-safe: قیمت داده‌شده قدیمی است؟
        if data.timestamp > 0 and (now - data.timestamp) * 1000 > self.risk_limits.stale_price_ms:
            d = Decision(None, False, 0.0, "قیمت داده‌شده قدیمی است (stale) — ورود مجاز نیست.")
            j.append("stale", {"symbol": data.symbol, "age_ms": (now - data.timestamp) * 1000})
            return CycleResult(None, d, None, j.verify(), step="stale")

        # ۱) مشاهده
        j.append("observe", {"symbol": data.symbol, "price": data.price,
                             "trend": data.trend})
        if self.account.halted or self.crisis.hibernating:
            d = Decision(None, False, 0.0, "سیستم متوقف است.",
                         hibernation=self.crisis.hibernating)
            j.append("halt", {"reason": d.reason})
            return CycleResult(None, d, None, j.verify(), step="halt")

        # ۲) پیشنهاد — کاشف‌ها
        proposals = [p for s in self.scouts
                     if (p := s.scan(data)) is not None]
        if self.angrybird.voting_right:
            ap = self.angrybird.predict(data)
            if ap:
                proposals.append(ap)
        if not proposals:
            d = Decision(None, False, 0.0, "پیشنهادی یافت نشد.")
            j.append("no_proposal", {"reason": d.reason})
            return CycleResult(None, d, None, j.verify(), step="proposal")

        # انتخاب بهترین پیشنهاد بر اساس بایاس یادگیرنده
        proposal = max(proposals,
                       key=lambda p: self.learner.bias_of(p.scout) * p.confidence)
        j.append("proposal", {"scout": proposal.scout, "side": proposal.side.value,
                              "rationale": proposal.rationale})

        # ۳) مباحثه
        votes = self.council.debate(proposal)
        j.append("council", {"disagreement": Council.disagreement(votes),
                             "votes": [v.verdict.value for v in votes]})

        # ۴) تأیید — Dolphin (وتو) -> JEV -> Commander
        ok, why = self.dolphin.review(proposal)
        if not ok:
            vetoes += 1
            d = Decision(proposal, False, 0.0, f"Dolphin وتو: {why}")
            j.append("veto", {"reason": why})
            return CycleResult(proposal, d, None, j.verify(), vetoes=vetoes,
                               step="veto")

        multiplier, jev_note = self.jev.arbitrate(proposal, votes)
        decision = self.commander.decide(proposal, votes, multiplier,
                                         hibernation=self.crisis.hibernating)
        j.append("decision", {"approved": decision.approved, "reason": decision.reason,
                              "jev": jev_note})
        if not decision.approved:
            return CycleResult(proposal, decision, None, j.verify(),
                               vetoes=vetoes, step="decision")

        # ۵) اجرا
        order = self.engine.build_order(decision)
        if order is None:
            j.append("no_order", {"reason": "حجم/تأیید نامعتبر."})
            return CycleResult(proposal, decision, None, j.verify(),
                               vetoes=vetoes, step="order")

        # محدودیت‌های اندازهٔ سفارش — حداقل نوشنال و سقف هر نماد (قانون اساسی)
        notional = order.quantity * order.price
        if not self.risk_limits.check_position_size(order.quantity, order.price,
                                                    self.account.equity):
            j.append("no_order", {"reason": "نوشنال/سقف نماد نقض شد", "notional": notional})
            d = Decision(proposal, False, 0.0,
                         f"سفارش رد شد: نوشنال {notional:,.0f}$ خارج از حد مجاز")
            return CycleResult(proposal, d, None, j.verify(), vetoes=vetoes, step="order")

        order = self.execution.submit(order)
        self.account.trades_today += 1
        j.append("order", {"symbol": order.symbol, "qty": order.quantity,
                           "slippage": order.slippage, "notional": notional,
                           "trades_today": self.account.trades_today})

        # ۶) تأیید صحت — Witness + Auditor + Lawyer
        if price_bybit is not None and price_binance is not None:
            wr = self.witness.verify(price_bybit, price_binance)
            j.append("witness", {"ok": wr.ok, "detail": wr.detail})
            if not wr.ok:
                audits.append(AuditReport("witness", False, wr.detail, "warning"))
        risk_fraction = self.engine.limits.max_risk_per_trade * multiplier
        reports = [self.auditor.audit(order),
                   self.lawyer.check(order, risk_fraction)]
        audits.extend(reports)
        for r in reports:
            j.append("audit", {"auditor": r.auditor, "ok": r.ok,
                               "severity": r.severity, "detail": r.detail})

        # ۷) یادگیری
        j.append("learn_context", {"scout": proposal.scout,
                                   "confidence": proposal.confidence})

        return CycleResult(proposal, decision, order, j.verify(),
                           audits=audits, vetoes=vetoes, step="order")

    def record_outcome(self, scout: str, correct: bool) -> None:
        """پس از مشخص شدن نتیجه، Learner/AngryBird و زنجیرهٔ باخت را به‌روز می‌کند."""
        self.learner.observe(Outcome(scout=scout, correct=correct))
        if scout == "angry-bird":
            self.angrybird.reward(10.0 if correct else -5.0)
        if correct:
            self.account.consecutive_losses = 0
        else:
            self.account.consecutive_losses += 1
            if self.account.consecutive_losses >= self.risk_limits.max_consecutive_losses:
                self.account.cooldown_until = time.time() + self.risk_limits.cooldown_after_loss_ms / 1000.0
                self.journal.append("cooldown_start", {
                    "consecutive_losses": self.account.consecutive_losses,
                    "seconds": self.risk_limits.cooldown_after_loss_ms / 1000.0,
                })
        self.journal.append("outcome", {"scout": scout, "correct": correct,
                                         "consecutive_losses": self.account.consecutive_losses})

    def snapshot(self, cycle: CycleResult | None = None,
                 data: MarketData | None = None) -> dict:
        """نمای وضعیت فعلی برای داشبورد (read-only)."""
        total = len(self.journal.entries)
        audits = list(cycle.audits) if cycle else []
        counts: dict = {}
        for e in self.journal.entries:
            counts[e.kind] = counts.get(e.kind, 0) + 1
        return {
            "equity": self.account.equity,
            "peak": self.account.peak_equity,
            "daily_loss": (self.account.start_of_day_equity - self.account.equity)
            / max(1e-9, self.account.start_of_day_equity),
            "halted": self.account.halted,
            "hibernating": self.crisis.hibernating,
            "journal_ok": self.journal.verify(),
            "journal_entries": total,
            "counts": counts,
            "biases": self.learner.ranked(),
            "angrybird": {"score": round(self.angrybird.score, 1),
                          "mature": self.angrybird.mature},
            "market": ({"symbol": data.symbol, "price": data.price,
                        "vwap": data.vwap, "trend": data.trend}
                       if data else None),
            "cycle": ({"step": cycle.step,
                       "approved": cycle.decision.approved,
                       "reason": cycle.decision.reason,
                       "proposal": ({"scout": cycle.proposal.scout,
                                     "side": cycle.proposal.side.value,
                                     "entry": cycle.proposal.entry,
                                     "stop": cycle.proposal.stop,
                                     "target": cycle.proposal.target,
                                     "confidence": cycle.proposal.confidence}
                                    if cycle.proposal else None),
                       "order": ({"qty": cycle.order.quantity,
                                  "price": cycle.order.price,
                                  "slippage": cycle.order.slippage}
                                 if cycle.order else None),
                       "vetoes": cycle.vetoes}
                      if cycle else None),
            "audits": [{"auditor": a.auditor, "ok": a.ok,
                        "severity": a.severity, "detail": a.detail}
                       for a in audits],
        }

    def recent_entries(self, n: int = 20) -> List[dict]:
        """آخرین ورودی‌های ژورنال برای نمایش زنده."""
        out = []
        for e in self.journal.entries[-n:]:
            out.append({"index": e.index, "kind": e.kind,
                        "payload": e.payload, "hash": e.hash[:12]})
        return out

    def biases(self) -> List[dict]:
        """وضعیت بلوغ/بایاس هر تحلیلگر — برای نمودار داشبورد."""
        names = [s.name for s in self.scouts] + ["angry-bird"]
        return [{"name": n, "bias": round(self.learner.bias_of(n), 3)}
                for n in names]

    def halt(self, reason: str = "manual") -> None:
        """توقف فوری سیستم (kill switch دستی)."""
        self.killswitch.halt()
        self.journal.append("halt", {"reason": reason, "source": "dashboard"})

    def resume(self) -> bool:
        """بازگشت از حالت متوقف — فقط اگر دراوداون کشنده رفع شده باشد.

        بازگشت، خط پایهٔ روز را بازنشانی می‌کند اما سقف سرمایه (peak) را نه؛
        بنابراین دراوداون ≥ ۱۲٪ بدون بررسی دستی رفع نمی‌شود.
        """
        if self.risk_limits.check_drawdown(self.account.peak_equity, self.account.equity):
            self.journal.append("resume_denied", {
                "reason": "دراوداون هنوز بالای حد کشنده است",
                "equity": self.account.equity, "peak": self.account.peak_equity})
            return False
        self.killswitch.reset_day(self.account.equity)
        self.journal.append("resume", {"source": "dashboard"})
        return True

    def _roll_day(self) -> None:
        """آغاز روز مالی (UTC) — بازنشانی خط پایهٔ ضرر روزانه و شمارندهٔ معاملات."""
        key = time.strftime("%Y-%m-%d", time.gmtime())
        if self.account.day_key != key:
            self.account.day_key = key
            self.account.start_of_day_equity = self.account.equity
            self.account.trades_today = 0
            self.account.cooldown_until = 0.0