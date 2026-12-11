"""Auditors & Lawyer — ممیزی هزینه/لغزش و انطباق با منشور."""

from __future__ import annotations

from typing import List

from ..models import AuditReport, Order


class Auditor:
    """کارایی هزینه و میزان لغزش را ممیزی می‌کند."""

    def __init__(self, max_slippage: float = 0.001) -> None:
        self.max_slippage = max_slippage

    def audit(self, order: Order) -> AuditReport:
        if order.slippage > self.max_slippage:
            return AuditReport("auditor", False,
                               f"لغزش {order.slippage:.4f} از حد گذشت.", "warning")
        return AuditReport("auditor", True, f"هزینه/لغزش در محدوده ({order.slippage:.4f}).")


class Lawyer:
    """انطباق با منشور را بررسی می‌کند؛ در صورت سرپیچی گزارش بحرانی."""

    def __init__(self, charter_max_risk: float = 0.01) -> None:
        self.charter_max_risk = charter_max_risk

    def check(self, order: Order, risk_fraction: float) -> AuditReport:
        if risk_fraction > self.charter_max_risk:
            return AuditReport("lawyer", False,
                               f"سرپیچی از منشور: ریسک {risk_fraction:.3f} > {self.charter_max_risk}.",
                               "critical")
        if not order.maker:
            return AuditReport("lawyer", True,
                               "سفارش Maker نیست؛ توصیه به اصلاح.", "info")
        return AuditReport("lawyer", True, "انطباق کامل با منشور.")