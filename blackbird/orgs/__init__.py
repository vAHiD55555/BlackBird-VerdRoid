"""سازمان‌های سه‌گانهٔ بلک‌برد (گفتار مالک #26 — 2026-12-10).

1. پژوهش، بازسازی و نوآوری   — تحقیق/بازطراحی/آزمایش Paper؛ بدون سفارش زنده.
2. برنامه و بودجه          — تخصیص در سقف‌های سخت ریسک و سقف هزینه؛ بدون دور زدن گارد.
3. مالیات، دارایی و حسابرسی — دفتر کل Paper + تطبیق + مالیات شبیه‌سازی‌شده؛ فقط‌خواندنی.

هیچ‌کدام حق ثبت سفارش ندارند (`can_place_orders = False`) و ارتقای هر
پیشنهاد فقط از مسیر موجود Paper + تأیید مالک می‌گذرد.
"""

from .audit import TaxAssetsAuditOrg
from .planning import PlanningBudgetOrg
from .research import ResearchRebuildInnovationOrg

# Register the read-only Forex dashboard endpoints on the server handler.
try:
    from ..live.forex_dashboard import install_dashboard_patch as _install_forex_dashboard_patch
    _install_forex_dashboard_patch()
except Exception:
    pass

__all__ = [
    "ResearchRebuildInnovationOrg",
    "PlanningBudgetOrg",
    "TaxAssetsAuditOrg",
]
