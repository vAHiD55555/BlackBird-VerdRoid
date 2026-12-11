"""سازمان مالیات، دارایی و حسابرسی — دفتر کل Paper، فقط‌خواندنی.

  - دفتر کل: ثبت سود/زیان، کارمزد و سواپِ بسته‌شدهٔ Paper.
  - مالیات: محاسبهٔ شبیه‌سازی (Paper) برای گزارش مالک؛ مشاوره یا پرداخت مالیاتی واقعی نیست.
  - حسابرسی: تطبیق موجودی موردانتظار و واقعی (reconcile) و خلاصهٔ ژورنال.

این سازمان معامله باز/بسته نمی‌کند؛ فقط ثبت و گزارش می‌دهد.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class LedgerEntry:
    ts: float
    kind: str            # pnl | fee | swap | adjustment
    symbol: str = ""
    amount_usd: float = 0.0
    note: str = ""

    def to_dict(self) -> dict:
        return {"ts": self.ts, "kind": self.kind, "symbol": self.symbol,
                "amount_usd": self.amount_usd, "note": self.note}


class TaxAssetsAuditOrg:
    name_fa = "سازمان مالیات، دارایی و حسابرسی"
    name_en = "Tax, Assets & Audit Organization"
    read_only = True
    can_place_orders = False
    paper_only = True
    tax_is_simulation_only = True

    def __init__(self) -> None:
        self.entries: list[LedgerEntry] = []

    def record(self, kind: str, amount_usd: float, symbol: str = "", note: str = "") -> LedgerEntry:
        entry = LedgerEntry(ts=time.time(), kind=str(kind), symbol=str(symbol or ""),
                            amount_usd=float(amount_usd or 0.0), note=str(note or ""))
        self.entries.append(entry)
        return entry

    def totals(self) -> dict:
        pnl = sum(e.amount_usd for e in self.entries if e.kind == "pnl")
        fees = sum(e.amount_usd for e in self.entries if e.kind == "fee")
        swaps = sum(e.amount_usd for e in self.entries if e.kind == "swap")
        return {
            "realized_pnl_usd": round(pnl, 6),
            "fees_usd": round(fees, 6),
            "swaps_usd": round(swaps, 6),
            "ledger_entries": len(self.entries),
            "net_usd": round(pnl + fees + swaps, 6),
        }

    def paper_tax(self, realized_pnl_usd: float, tax_rate: float = 0.20,
                  loss_carryforward_usd: float = 0.0) -> dict:
        """مالیات شبیه‌سازی Paper — فقط برای گزارش؛ نرخ را مالک تعیین می‌کند."""
        rate = min(1.0, max(0.0, float(tax_rate)))
        taxable = max(0.0, float(realized_pnl_usd or 0.0) - max(0.0, float(loss_carryforward_usd or 0.0)))
        return {
            "simulation_only": True,
            "tax_rate": rate,
            "taxable_base_usd": round(taxable, 6),
            "paper_tax_usd": round(taxable * rate, 6),
            "note": "محاسبهٔ شبیه‌سازی داخلی است؛ پرداخت/مشاورهٔ مالیاتی واقعی نیست.",
        }

    def reconcile(self, expected_cash: float, actual_cash: float,
                  tolerance_usd: float = 0.01) -> dict:
        diff = float(actual_cash) - float(expected_cash)
        return {
            "expected_cash": float(expected_cash), "actual_cash": float(actual_cash),
            "diff_usd": round(diff, 6),
            "ok": abs(diff) <= max(0.0, float(tolerance_usd)),
            "tolerance_usd": float(tolerance_usd),
        }

    def summary(self, journal_ok=None, entries=None, equity=None, peak=None) -> dict:
        totals = self.totals()
        return {
            "name_fa": self.name_fa, "name_en": self.name_en,
            "read_only": True, "can_place_orders": False, "paper_only": True,
            "totals": totals,
            "assets": {"equity": equity, "peak": peak},
            "journal": {"ok": journal_ok, "entries": entries},
            "paper_tax": self.paper_tax(totals["realized_pnl_usd"]),
        }

    def snapshot(self, full: bool = False, **summary_kw) -> dict:
        out = self.summary(**summary_kw)
        out["entries"] = [e.to_dict() for e in self.entries[-50:]] if full else []
        out["entries_shown"] = len(out["entries"])
        return out
