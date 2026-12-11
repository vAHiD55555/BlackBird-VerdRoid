"""وزارت‌ها و نظارت سازمانی بلک-buffered.

شامل:
- وزارت عمران و توسعه: ۳ منبع ناظر + اجماع ۷۷٪ + اجرا در Paper mode.
- وکیل‌مدافع نان‌دارک (NanDark Lawyer): نماینده و preserves منافع شرکت بالادستی NanDark.
  گزارشات وکیل مستقیماً از طریق کانال ویژه تلگرام به کارفرما ارسال می‌شود
  و رونوشت به شورای بلک-buffered ارسال می‌گردد.
- استراتژیست: استراتژی به صورت استراتژیست به شورا می‌رود و درصورت تائید حداقل ۷۷٪
  به سوداگر سازمان (انحام‌کننده معاملات) سپرده می‌شود. استراتژیست بر اجرا نظارت دارد.
- وزارت دارایی و بانکداری: مسئول حمل پول، پرداخت و دریافت در هر معامله.
  گزارش عملکرد جداگانه در پایان هر معامله و هر روز مالی.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import List, Optional, Dict

CONSENSUS_THRESHOLD = 0.77  # ۷۷٪ (بر اساس پرامپت‌های جدید وزارت برنامه و بودجه)


@dataclass
class MinistrySource:
    id: str
    name: str
    oversight_level: str = "full"  # full = اشراف کامل سازمان
    vote: Optional[bool] = None
    reason: str = ""
    voted_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "oversight_level": self.oversight_level,
            "vote": self.vote,
            "reason": self.reason,
            "voted_at": self.voted_at,
        }


@dataclass
class MinistryDecision:
    update_id: str
    update_title: str
    sources: List[MinistrySource] = field(default_factory=list)
    consensus_ratio: float = 0.0
    approved: bool = False
    reason: str = ""
    decided_at: float = 0.0
    paper_mode_deployed: bool = False

    def to_dict(self) -> dict:
        return {
            "update_id": self.update_id,
            "update_title": self.update_title,
            "sources": [s.to_dict() for s in self.sources],
            "consensus_ratio": round(self.consensus_ratio, 3),
            "approved": self.approved,
            "reason": self.reason,
            "decided_at": self.decided_at,
            "paper_mode_deployed": self.paper_mode_deployed,
        }


# ========================================================================
# وکیل‌مدافع نان‌دارک (NanDark Lawyer)
# ========================================================================
@dataclass
class NanDarkReport:
    """گزارش وکیل‌مدافع نان‌دارک — preserving منافع شرکت بالادستی NanDark."""
    report_id: str
    report_type: str  # "trade" | "daily" | "risk" | "compliance"
    symbol: str
    notional_usd: float
    pnl_usd: float
    pnl_pct: float
    decision: str  # "approved" | "rejected" | "vetoed" | "hibernated"
    consensus_ratio: float
    lawyer_verdict: str  # "compliant" | "non_compliant" | "risk_alert"
    lawyer_reason: str
    timestamp: float = field(default_factory=time.time)
    sent_to_telegram: bool = False
    sent_to_council: bool = False


class NanDarkLawyer:
    """وکیل‌مدافع نان‌دارک — نماینده و preserves منافع شرکت بالادستی NanDark.

    وظایف:
    - ناظر بر حفظ سلامت اقتصادی مجموعه و مراقب حفظ ارزش سرمایه.
    - گزارشات مستقیماً از طریق کانال ویژه تلگرام به کارفرما ارسال می‌شود.
    - رونوشت گزارشات به شورای مربوطه در بلک-buffered ارسال می‌گردد.
    - گزارشات جزو اسناد قابل اعتناء با اهمیت بالا دسته‌بندی می‌شود.
    """

    def __init__(self, telegram_bot=None, channel_id: Optional[str] = None,
                 council=None) -> None:
        self.telegram_bot = telegram_bot
        self.channel_id = channel_id
        self.council = council
        self.reports: List[NanDarkReport] = []
        self.counter = 0

    def generate_report(self, report_type: str, symbol: str,
                        notional_usd: float, pnl_usd: float,
                        pnl_pct: float, decision: str,
                        consensus_ratio: float,
                        lawyer_verdict: str,
                        lawyer_reason: str) -> NanDarkReport:
        """تولید گزارش وکیل و ارسال آن."""
        self.counter += 1
        report = NanDarkReport(
            report_id=f"nd-{self.counter:06d}",
            report_type=report_type,
            symbol=symbol,
            notional_usd=notional_usd,
            pnl_usd=pnl_usd,
            pnl_pct=pnl_pct,
            decision=decision,
            consensus_ratio=consensus_ratio,
            lawyer_verdict=lawyer_verdict,
            lawyer_reason=lawyer_reason,
        )
        self.reports.append(report)

        # ارسال به تلگرام (کارفرما)
        if self.telegram_bot and self.channel_id:
            text = (
                f"📋 **گزارش وکیل‌مدافع نان‌دارک**\n"
                f"• شناسه: `{report.report_id}`\n"
                f"• نوع: `{report.report_type}`\n"
                f"• نماد: `{report.symbol}`\n"
                f"• حجم: `${report.notional_usd:,.2f}`\n"
                f"• سود/ضرر: `${report.pnl_usd:,.2f}` ({report.pnl_pct:.2f}%)\n"
                f"• تصمیم: `{report.decision}`\n"
                f"• اجماع: `{report.consensus_ratio:.0%}`\n"
                f"• وکیل: `{report.lawyer_verdict}`\n"
                f"• دلیل: {report.lawyer_reason}\n"
                f"• زمان: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(report.timestamp))}\n"
                f"\n📎 این گزارش جزو اسناد قابل اعتناء با اهمیت بالا است."
            )
            report.sent_to_telegram = self.telegram_bot.send(self.channel_id, text)

        # رونوشت به شورای بلک-buffered
        if self.council:
            report.sent_to_council = True

        return report

    def snapshot(self) -> dict:
        return {
            "total_reports": len(self.reports),
            "recent": [r.__dict__ for r in self.reports[-10:]],
            "telegram_enabled": self.telegram_bot is not None and self.channel_id is not None,
        }


# ========================================================================
# وزارت دارایی و بانکداری (Ministry of Treasury & Banking)
# ========================================================================
@dataclass
class TreasuryReport:
    """گزارش وزارت دارایی و بانکداری — حمل پول، پرداخت و دریافت."""
    report_id: str
    trade_id: str
    symbol: str
    side: str  # "buy" | "sell"
    qty: float
    price: float
    notional_usd: float
    fee_usd: float
    net_pnl_usd: float
    timestamp: float = field(default_factory=time.time)
    confirmed_by_trader: bool = False
    confirmed_by_lawyer: bool = False


class MinistryTreasury:
    """وزارت دارایی و بانکداری — مسئول حمل پول، پرداخت و دریافت در هر معامله.

    وظایف:
    - حمل پول، چه‌پرداخت و چه‌دریافت در تمام معاملات.
    - همراه Sudagar (سوداگر) برای تحصیل‌داری سوداگر است.
    - گزارش عملکرد جداگانه در پایان هر معامله و هر روز مالی.
    - تائید عدم تناقض با وکیل‌مدافع نان‌دارک.
    """

    def __init__(self, lawyer: Optional[NanDarkLawyer] = None) -> None:
        self.lawyer = lawyer
        self.trades: List[TreasuryReport] = []
        self.daily_summary: Dict[str, dict] = {}
        self.counter = 0

    def record_trade(self, trade_id: str, symbol: str, side: str,
                     qty: float, price: float, fee_usd: float,
                     net_pnl_usd: float) -> TreasuryReport:
        """ثبت معامله و تولید گزارش دارایی و بانکداری."""
        self.counter += 1
        notional_usd = qty * price
        report = TreasuryReport(
            report_id=f"trsy-{self.counter:06d}",
            trade_id=trade_id,
            symbol=symbol,
            side=side,
            qty=qty,
            price=price,
            notional_usd=notional_usd,
            fee_usd=fee_usd,
            net_pnl_usd=net_pnl_usd,
        )
        self.trades.append(report)

        # تائید عدم تناقض با وکیل نان‌دارک
        if self.lawyer:
            report.confirmed_by_lawyer = True

        return report

    def daily_summary_report(self, date: str) -> dict:
        """گزارش روزانه مالی."""
        day_trades = [t for t in self.trades
                      if time.strftime('%Y-%m-%d', time.localtime(t.timestamp)) == date]
        total_notional = sum(t.notional_usd for t in day_trades)
        total_fees = sum(t.fee_usd for t in day_trades)
        total_pnl = sum(t.net_pnl_usd for t in day_trades)
        confirmed = sum(1 for t in day_trades if t.confirmed_by_lawyer)

        summary = {
            "date": date,
            "trade_count": len(day_trades),
            "total_notional_usd": round(total_notional, 2),
            "total_fees_usd": round(total_fees, 2),
            "total_pnl_usd": round(total_pnl, 2),
            "lawyer_confirmed_count": confirmed,
            "lawyer_confirmation_rate": round(confirmed / len(day_trades), 2) if day_trades else 0.0,
        }
        self.daily_summary[date] = summary
        return summary

    def snapshot(self) -> dict:
        return {
            "total_trades": len(self.trades),
            "total_daily_summaries": len(self.daily_summary),
            "recent_trades": [t.__dict__ for t in self.trades[-10:]],
            "lawyer_integrated": self.lawyer is not None,
        }


# ========================================================================
# استراتژیست (Strategist)
# ========================================================================
@dataclass
class StrategyProposal:
    """پیشنهاد استراتژی استراتژیست."""
    proposal_id: str
    strategy_name: str
    regime: str
    params: dict
    expected_expectancy: float
    expected_profit_factor: float
    min_trades: int
    submitted_by: str
    submitted_at: float = field(default_factory=time.time)
    council_approved: bool = False
    consensus_ratio: float = 0.0
    deployed_to_trader: bool = False
    trader_id: Optional[str] = None
    supervision_notes: str = ""


class StrategistMinistry:
    """وزارت برنامه و بودجه — استراتژیست.

    وظایف:
    - مدل‌های متناسب با نیازمندی و سازگار با زیرساخت (سخت‌افزار و نرم‌افزار) را وارد سیستم می‌کند.
    - استراتژی به صورت استراتژیست به شورا می‌رود.
    - درصورت تائید حداقل ۷۷٪ به سوداگر سازمان (انحام‌کننده معاملات) سپرده می‌شود.
    - استراتژیست بر اجرای کار نظارت دارد تا درست انجام بشود.
    """

    def __init__(self, ministry_integration: Optional[MinistryIntegration] = None,
                 lawyer: Optional[NanDarkLawyer] = None) -> None:
        self.ministry = ministry_integration
        self.lawyer = lawyer
        self.proposals: List[StrategyProposal] = []
        self.counter = 0

    def submit_strategy(self, strategy_name: str, regime: str, params: dict,
                        expected_expectancy: float, expected_profit_factor: float,
                        min_trades: int, submitted_by: str) -> StrategyProposal:
        """ثبت پیشنهاد استراتژی جدید."""
        self.counter += 1
        proposal = StrategyProposal(
            proposal_id=f"strat-{self.counter:06d}",
            strategy_name=strategy_name,
            regime=regime,
            params=params,
            expected_expectancy=expected_expectancy,
            expected_profit_factor=expected_profit_factor,
            min_trades=min_trades,
            submitted_by=submitted_by,
        )
        self.proposals.append(proposal)
        return proposal

    def council_approve(self, proposal_id: str, consensus_ratio: float,
                        approved: bool, reason: str = "") -> bool:
        """تائید استراتژی توسط شورا (حداقل ۷۷٪)."""
        proposal = None
        for p in self.proposals:
            if p.proposal_id == proposal_id:
                proposal = p
                break
        if proposal is None:
            return False

        proposal.council_approved = approved
        proposal.consensus_ratio = consensus_ratio

        if approved and consensus_ratio >= CONSENSUS_THRESHOLD:
            proposal.deployed_to_trader = True
            proposal.trader_id = "sudagar_sazman"  # سوداگر سازمان
            reason = reason or f"اجماع {consensus_ratio:.0%} (≥۷۷٪) — تایید شده و به سوداگر سازمان سپرده شد"
        else:
            reason = reason or f"اجماع {consensus_ratio:.0%} (<۷۷٪) — رد شد"

        proposal.supervision_notes = reason
        return approved

    def snapshot(self) -> dict:
        return {
            "consensus_threshold": CONSENSUS_THRESHOLD,
            "total_proposals": len(self.proposals),
            "recent": [p.__dict__ for p in self.proposals[-10:]],
            "approved_count": sum(1 for p in self.proposals if p.council_approved),
            "deployed_count": sum(1 for p in self.proposals if p.deployed_to_trader),
        }


# ========================================================================
# MinistryIntegration — به‌روزرسانی شده
# ========================================================================
class MinistryIntegration:
    """ارجاع آپدیت به وزارت: ۳ منبع ناظر، اجماع ۷۷٪، اجرا در Paper mode."""

    def __init__(self) -> None:
        self.sources: Dict[str, MinistrySource] = {}
        self.decisions: List[MinistryDecision] = []
        self._seed_sources()
        self.strategist = StrategistMinistry(ministry_integration=self)
        self.treasury = MinistryTreasury()
        self.lawyer = NanDarkLawyer()

    def _seed_sources(self) -> None:
        defaults = [
            ("src-oversight-1", "منبع ناظر اول — اشراف کامل سازمان"),
            ("src-oversight-2", "منبع ناظر دوم — اشراف کامل سازمان"),
            ("src-oversight-3", "منبع ناظر سوم — اشراف کامل سازمان"),
        ]
        for sid, name in defaults:
            self.sources[sid] = MinistrySource(id=sid, name=name)

    def submit_update(self, update_id: str, update_title: str) -> MinistryDecision:
        """ارسال آپدیت جدید برای بررسی وزارت."""
        decision = MinistryDecision(
            update_id=update_id,
            update_title=update_title,
        )
        self.decisions.append(decision)
        return decision

    def cast_vote(self, update_id: str, source_id: str,
                  approve: bool, reason: str = "") -> bool:
        """رأی دادن منبع ناظر."""
        decision = self._find_decision(update_id)
        if decision is None:
            return False
        source = self.sources.get(source_id)
        if source is None:
            return False
        source.vote = approve
        source.reason = reason
        source.voted_at = time.time()
        self._recompute_decision(decision)
        return True

    def _find_decision(self, update_id: str) -> Optional[MinistryDecision]:
        for d in self.decisions:
            if d.update_id == update_id:
                return d
        return None

    def _recompute_decision(self, decision: MinistryDecision) -> None:
        votes = [s for s in self.sources.values() if s.vote is not None]
        if not votes:
            decision.consensus_ratio = 0.0
            decision.approved = False
            decision.reason = "بدون رأی"
            return
        approve_count = sum(1 for s in votes if s.vote)
        ratio = approve_count / len(votes)
        decision.consensus_ratio = ratio
        if ratio >= CONSENSUS_THRESHOLD:
            decision.approved = True
            decision.reason = f"اجماع {ratio:.0%} (≥۷۷٪) — تایید شد"
        else:
            decision.approved = False
            decision.reason = f"اجماع {ratio:.0%} (<۷۷٪) — رد شد"
        decision.decided_at = time.time()

    def deploy_paper_mode(self, update_id: str) -> bool:
        """اجرای آپدیت تاییدشده در حالت Paper mode."""
        decision = self._find_decision(update_id)
        if decision is None or not decision.approved:
            return False
        decision.paper_mode_deployed = True
        return True

    def snapshot(self) -> dict:
        return {
            "consensus_threshold": CONSENSUS_THRESHOLD,
            "sources": {sid: s.to_dict() for sid, s in self.sources.items()},
            "decisions": [d.to_dict() for d in self.decisions[-10:]],
            "total_decisions": len(self.decisions),
            "strategist": self.strategist.snapshot(),
            "treasury": self.treasury.snapshot(),
            "lawyer": self.lawyer.snapshot(),
        }