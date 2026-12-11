"""سازمان پژوهش، بازسازی و نوآوری — فقط پیشنهاد و ارزیابی Paper.

کارها:
  - پژوهش: ارزیابی استراتژی با آستانه‌های کانفیگ (امید ریاضی، ضریب سود، تعداد معامله).
  - بازسازی: برای ضعفِ مشاهده‌شده (توقف، زیان روزانه، ژورنال ناسالم) پیشنهاد بازسازی ثبت می‌کند.
  - نوآوری: آزمایش فقط به‌صورت پیشنهادِ جداگانه (پلاگین drop-in) تا هستهٔ امن دست نخورد.

این سازمان سفارش ثبت نمی‌کند و چیزی را به‌صورت خودکار ارتقا نمی‌دهد؛
خروجی‌اش پیشنهادِ مستدل برای مسیر Paper و تأیید مالک است.
"""
from __future__ import annotations

import time
from typing import Optional


class ResearchRebuildInnovationOrg:
    name_fa = "سازمان پژوهش، بازسازی و نوآوری"
    name_en = "Research, Rebuild & Innovation Organization"
    can_place_orders = False
    paper_only = True

    def __init__(self, cfg=None, bank=None) -> None:
        self.cfg = cfg
        self.bank = bank
        self.proposals: list[dict] = []
        self.evaluations: list[dict] = []
        self._seq = 0

    # ---------- ارزیابی ----------
    def _threshold(self, field: str, default: float) -> float:
        try:
            return float(getattr(self.cfg, field, default))
        except (TypeError, ValueError):
            return default

    def evaluate_strategy(self, record: dict, record_result: bool = True) -> dict:
        """حکم Paper برای یک استراتژی: promote_candidate فقط با شواهد کافی."""
        record = record or {}
        expectancy = record.get("expectancy")
        profit_factor = record.get("profit_factor")
        trades = record.get("trades")
        min_expectancy = self._threshold("promote_min_expectancy", 0.08)
        min_pf = self._threshold("promote_min_profit_factor", 1.1)
        min_trades = self._threshold("promote_min_trades", 5)
        evidence = {
            "expectancy": expectancy, "profit_factor": profit_factor,
            "trades": trades, "win_rate": record.get("win_rate"),
        }
        if expectancy is None or profit_factor is None or trades is None:
            verdict, reason = "insufficient_data", "دادهٔ کافی برای ارزیابی نیست؛ عدد جعلی ساخته نمی‌شود."
        elif float(trades) < min_trades:
            verdict, reason = "insufficient_data", f"معاملهٔ کافی نیست ({trades} < {min_trades:g})."
        elif float(expectancy) >= min_expectancy and float(profit_factor) >= min_pf:
            verdict, reason = "promote_candidate", "شواهد Paper از آستانهٔ ارتقا گذشته است (تأیید مالک لازم است)."
        elif float(expectancy) < 0 or float(profit_factor) < 1.0:
            verdict, reason = "rebuild_needed", "عملکرد منفی است؛ بازسازی و آزمایش دوباره در Paper لازم است."
        else:
            verdict, reason = "continue_paper", "هنوز در محدودهٔ مشاهدهٔ Paper بماند."
        out = {
            "strategy": record.get("name") or record.get("id") or "نامشخص",
            "verdict": verdict, "reason": reason, "evidence": evidence,
            "thresholds": {"min_expectancy": min_expectancy,
                           "min_profit_factor": min_pf, "min_trades": min_trades},
            "paper_only": True, "requires_owner_approval": verdict == "promote_candidate",
            "ts": time.time(),
        }
        if record_result:
            self.evaluations.append(out)
        return out

    # ---------- پیشنهاد ----------
    def propose(self, weakness: str, organ: str, action: str, kind: str = "rebuild") -> dict:
        self._seq += 1
        proposal = {
            "id": f"rri-{int(time.time())}-{self._seq}",
            "org": self.name_fa, "kind": kind,
            "weakness": str(weakness), "organ": str(organ), "action": str(action),
            "status": "pending", "paper_only": True,
            "requires": ["paper_run_evidence", "owner_approval"],
            "ts": time.time(),
        }
        self.proposals.append(proposal)
        return proposal

    def diagnose(self, snapshot: dict) -> list[dict]:
        snapshot = snapshot or {}
        weaknesses = []
        if snapshot.get("halted"):
            weaknesses.append({"organ": "alpha", "kind": "rebuild",
                               "weakness": "سیستم متوقف شده",
                               "action": "بررسی علت توقف و بازگشت ایمن پس از رفع علت"})
        daily_loss = float(snapshot.get("daily_loss") or 0.0)
        if abs(daily_loss) > 0.03:
            weaknesses.append({"organ": "alpha", "kind": "rebuild",
                               "weakness": f"زیان روزانه {daily_loss:.2%}",
                               "action": "بازبینی اندازهٔ ریسک در Paper و آزمایش کاهش آن"})
        if snapshot.get("journal_ok") is False:
            weaknesses.append({"organ": "beta", "kind": "rebuild",
                               "weakness": "زنجیرهٔ ژورنال ناسالم",
                               "action": "بازسازی/راستی‌آزمایی ژورنال پیش از هر ارتقا"})
        active = snapshot.get("bank_active")
        if active == 0:
            weaknesses.append({"organ": "research", "kind": "research",
                               "weakness": "استراتژی فعالی در بانک نیست",
                               "action": "پژوهش و افزودن نامزد تازه فقط در Paper"})
        return weaknesses

    def run_diagnostics(self, snapshot: dict) -> list[dict]:
        return [self.propose(w["weakness"], w["organ"], w["action"], w.get("kind", "rebuild"))
                for w in self.diagnose(snapshot)]

    # ---------- نما ----------
    def snapshot(self, bank_snapshot: Optional[dict] = None) -> dict:
        bank_snapshot = bank_snapshot or {}
        records = bank_snapshot.get("active") or bank_snapshot.get("strategies") or []
        evaluated = [self.evaluate_strategy(r, record_result=False) for r in records[:10] if isinstance(r, dict)]
        return {
            "name_fa": self.name_fa, "name_en": self.name_en,
            "paper_only": True, "can_place_orders": False,
            "mandates": ["research", "rebuild", "innovation"],
            "counts": {"proposals": len(self.proposals), "evaluations": len(self.evaluations),
                       "bank_active": bank_snapshot.get("count", len(records))},
            "evaluated": evaluated,
            "proposals": self.proposals[-20:],
            "note": "پیشنهادها خودکار اجرا/ارتقا نمی‌شوند؛ مسیر Paper و تأیید مالک لازم است.",
        }
