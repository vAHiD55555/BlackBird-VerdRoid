"""سازمان برنامه و بودجه — تخصیص در سقف سخت، هزینه در سقف ماهانه.

قاعده‌ها:
  - تخصیص سرمایه هیچ‌وقت از سقف‌های کانفیگ (ریسک هر معامله/سقف پوزیشن/ضرر روزانه)
    بالاتر نمی‌رود؛ این سازمان حق دور زدن گارد امنیتی را ندارد.
  - سرویس پولی پیش‌فرض «نه» است؛ فقط اگر در بودجهٔ ماهانه جا شود پیشنهاد می‌شود
    و فعال‌سازی‌اش کلید و تأیید مالک می‌خواهد.
"""
from __future__ import annotations

from ..live.instruments import infer_market


class PlanningBudgetOrg:
    name_fa = "سازمان برنامه و بودجه"
    name_en = "Planning & Budget Organization"
    can_place_orders = False
    can_exceed_risk_limits = False
    paper_only = True

    def __init__(self, cfg=None, monthly_budget_usd: float = 10.0) -> None:
        self.cfg = cfg
        self.monthly_budget_usd = max(0.0, float(monthly_budget_usd))

    def _cfg_float(self, field: str, default: float) -> float:
        try:
            return float(getattr(self.cfg, field, default))
        except (TypeError, ValueError):
            return default

    def budget_status(self, spent_usd: float = 0.0) -> dict:
        spent = max(0.0, float(spent_usd or 0.0))
        return {
            "monthly_budget_usd": self.monthly_budget_usd,
            "spent_usd": round(spent, 6),
            "remaining_usd": round(max(0.0, self.monthly_budget_usd - spent), 6),
            "within_budget": spent <= self.monthly_budget_usd,
        }

    def allocate(self, symbols=None, total_risk_fraction: float = 0.40) -> list[dict]:
        """تخصیص برابرِ سقف‌دار بین نمادها؛ جمع هرگز از سقف کل بیشتر نمی‌شود."""
        if symbols is None:
            symbols = list(getattr(self.cfg, "symbols", []) or ["BTCUSDT"])
        pool = [str(s).upper() for s in symbols if str(s).strip()]
        if not pool:
            pool = ["BTCUSDT"]
        per_symbol_cap = self._cfg_float("max_position_fraction", 0.20)
        total_cap = min(max(0.0, float(total_risk_fraction)), 1.0)
        each = min(per_symbol_cap, total_cap / len(pool)) if pool else 0.0
        rows = []
        for sym in pool:
            market = infer_market(sym)
            rows.append({
                "symbol": sym, "market": market,
                "max_position_fraction": round(each, 6),
                "feed_hint": "frankfurter" if market == "forex" else "auto (bybit/binance)",
                "broker_hint": "forex_paper" if market == "forex" else "paper",
            })
        return rows

    def service_decision(self, monthly_cost_usd: float, spent_usd: float = 0.0) -> dict:
        cost = max(0.0, float(monthly_cost_usd or 0.0))
        status = self.budget_status(spent_usd)
        fits = cost <= status["remaining_usd"]
        return {
            "monthly_cost_usd": cost,
            "fits_budget": fits,
            "free": cost == 0.0,
            "recommendation": ("free_ok" if cost == 0.0 else
                               "owner_approval_and_key_required" if fits else "reject_over_budget"),
            "note": "سرویس پولی بدون کلید در env امن سرور و تأیید مالک فعال نمی‌شود.",
        }

    def snapshot(self, spent_usd: float = 0.0) -> dict:
        symbols = list(getattr(self.cfg, "symbols", []) or [])
        allocations = self.allocate(symbols) if symbols else []
        return {
            "name_fa": self.name_fa, "name_en": self.name_en,
            "paper_only": True, "can_place_orders": False,
            "can_exceed_risk_limits": False,
            "budget": self.budget_status(spent_usd),
            "allocations": allocations,
            "allocation_total_fraction": round(
                sum(a["max_position_fraction"] for a in allocations), 6),
            "rules": [
                "سقف‌های سخت ریسک کانفیگ هرگز دور زده نمی‌شوند",
                "سرویس پولی فقط در بودجهٔ ماهانه و با تأیید مالک",
                "پیش‌فرض داده/فید رایگان است",
            ],
        }
