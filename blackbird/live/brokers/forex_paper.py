"""بروکر Paper فارکس — شبیه‌سازی واقع‌گرایانه‌تر، فقط کاغذی.

قراردادش دقیقاً مثل PaperBroker است (available/equity/position/submit/close)
تا Tracker و هستهٔ آلفا بدون تغییر کار کنند. تفاوت‌ها با Paper کریپتو:
  - جفت‌های USDمحور (EURUSD و USDJPY و مانند آن)؛ جفت‌های کراس (EURGBP)
    فعلاً جای خالی‌اند و رد می‌شوند تا تبدیل سود/زیان گمراه‌کننده نشود.
  - هزینهٔ ورود/خروج = نیمی از اسپرد مشاهده‌شده + کارمزد ثابت USD به‌ازای هر لات استاندارد.
  - مارجین بر مبنای اهرم (پیش‌فرض ۵۰) از موجودی قابل‌استفاده کم می‌شود؛
    پول نقد هنگام بازکردن دست نخورده می‌ماند و سود/زیان در بستن تسویه می‌شود.
  - کمیسیون هر سمت با FOREX_COMMISSION_USD_PER_LOT تنظیم می‌شود؛ پیش‌فرض صفر یعنی سناریوی spread-only، نه هزینهٔ تأییدشدهٔ بروکر.
  - سواپ شبانه اگر در کانفیگ تنظیم شود (bps در روز روی نوشنال ورود) اعمال می‌شود؛
    پیش‌فرض صفر است تا عدد جعلی وارد مدل نشود.
  - مقدار سفارش (qty) واحد ارز پایه است (۱ لات استاندارد = ۱۰۰٬۰۰۰ واحد).
حالت در فایل جدا (broker_forex_paper.json) ذخیره می‌شود تا با Paper کریپتو قاطی نشود.
این بروکر هرگز به شبکه وصل نمی‌شود و سفارش واقعی ثبت نمی‌کند.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Optional

from ...models import Order, Side
from ..http import LiveError
from ..instruments import (
    is_forex_major,
    is_forex_symbol,
    normalize_symbol,
    split_forex_symbol,
)


def forex_cost_gate(symbol: str, entry: float, target: float, qty: float,
                    spread_bps: float, commission_usd_per_lot: float = 0.0) -> dict:
    """Cost gate for the paper-only Forex line (all values in USD).

    Costs are the observed spread (round trip) plus a configurable USD per
    standard lot commission on entry and exit. A zero/default commission is
    labelled ``spread_only_unverified`` because it is not a real broker cost.
    Expected profit must be strictly greater than total cost.
    """
    base, quote = split_forex_symbol(symbol) or ("", "")
    entry = float(entry)
    target = float(target)
    qty = abs(float(qty))
    spread_bps = max(0.0, float(spread_bps))
    commission_usd_per_lot = max(0.0, float(commission_usd_per_lot))
    if quote == "USD":
        entry_notional_usd = qty * entry
        expected_profit_usd = abs(target - entry) * qty
    elif base == "USD":
        entry_notional_usd = qty
        expected_profit_usd = (abs(target - entry) * qty / entry) if entry > 0 else 0.0
    else:
        entry_notional_usd = qty * entry
        expected_profit_usd = abs(target - entry) * qty
    spread_cost_usd = entry_notional_usd * (spread_bps / 10000.0)
    lots = qty / 100_000.0
    commission_usd = lots * commission_usd_per_lot * 2.0  # entry + exit
    total_cost_usd = spread_cost_usd + commission_usd
    cost_model = ("spread_only_unverified" if commission_usd_per_lot <= 0
                  else "spread_plus_commission")
    return {
        "symbol": normalize_symbol(symbol),
        "qty": qty,
        "expected_profit_usd": expected_profit_usd,
        "spread_cost_usd": spread_cost_usd,
        "commission_usd": commission_usd,
        "total_cost_usd": total_cost_usd,
        "allowed": expected_profit_usd > total_cost_usd,
        "cost_model": cost_model,
        "commission_usd_per_lot": commission_usd_per_lot,
        "spread_bps": spread_bps,
    }


class ForexPaperBroker:
    name = "forex_paper"
    live = False

    def __init__(self, balance: float, spread_bps: float = 8.0,
                 path: Path | None = None, leverage: float = 50.0,
                 commission_usd_per_lot: float = 0.0,
                 swap_long_bps_per_day: float = 0.0,
                 swap_short_bps_per_day: float = 0.0) -> None:
        self.spread_bps = float(spread_bps)
        self.commission_usd_per_lot = max(0.0, float(commission_usd_per_lot))
        self.leverage = max(1.0, float(leverage))
        self.swap_long_bps_per_day = float(swap_long_bps_per_day)
        self.swap_short_bps_per_day = float(swap_short_bps_per_day)
        self.cost_model = ("spread_only_unverified"
                           if self.commission_usd_per_lot <= 0
                           else "spread_plus_commission")
        self.path = Path(path) if path else None
        self.cash = float(balance)
        self.qty = 0.0            # علامت‌دار: مثبت=خرید، منفی=فروش (واحد ارز پایه)
        self.entry = 0.0
        self.opened = 0.0
        self.fees = 0.0
        self.swaps = 0.0
        self.symbol = ""
        self._load()

    # ---------- ذخیره/بازیابی ----------
    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            self.cash = float(d.get("cash", self.cash))
            self.qty = float(d.get("qty", 0.0))
            self.entry = float(d.get("entry", 0.0))
            self.opened = float(d.get("opened", 0.0))
            self.fees = float(d.get("fees", 0.0))
            self.swaps = float(d.get("swaps", 0.0))
            self.symbol = str(d.get("symbol", ""))
        except (json.JSONDecodeError, OSError, ValueError):
            pass

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "cash": self.cash, "qty": self.qty, "entry": self.entry,
            "opened": self.opened, "fees": self.fees, "swaps": self.swaps,
            "symbol": self.symbol, "ts": time.time(),
        }), encoding="utf-8")
        os.replace(tmp, self.path)

    # ---------- ابزار ----------
    @property
    def commission_unverified(self) -> bool:
        """True when the commission scenario is only spread-only (unverified)."""
        return self.commission_usd_per_lot <= 0

    @staticmethod
    def lots_to_units(lots: float, contract_size: float = 100_000.0) -> float:
        return float(lots) * float(contract_size)

    @staticmethod
    def units_to_lots(units: float, contract_size: float = 100_000.0) -> float:
        return float(units) / float(contract_size) if contract_size else 0.0

    def _pair_kinds(self, symbol=None):
        pair = split_forex_symbol(symbol or self.symbol)
        return pair if pair is not None else ("", "")

    def _notional_usd(self, qty_abs: float, price: float, symbol=None) -> float:
        base, quote = self._pair_kinds(symbol)
        if quote == "USD":
            return abs(float(qty_abs)) * float(price)
        if base == "USD":
            return abs(float(qty_abs))
        return abs(float(qty_abs)) * float(price)

    def _pnl_usd(self, qty_signed: float, entry: float, mark: float, symbol=None) -> float:
        base, quote = self._pair_kinds(symbol)
        gross = float(qty_signed) * (float(mark) - float(entry))
        if base == "USD" and quote != "USD":
            return gross / float(mark) if mark else 0.0
        return gross

    def _margin_required(self) -> float:
        if self.qty == 0 or self.entry <= 0:
            return 0.0
        return self._notional_usd(abs(self.qty), self.entry, self.symbol) / self.leverage

    # ---------- واسط ----------
    def available(self) -> float:
        return max(0.0, self.cash - self._margin_required())

    def equity(self, mark: float) -> float:
        if self.qty == 0:
            return self.cash
        return self.cash + self._pnl_usd(self.qty, self.entry, float(mark), self.symbol)

    def position(self) -> Optional[dict]:
        if self.qty == 0:
            return None
        return {"qty": self.qty, "entry": self.entry, "opened": self.opened,
                "symbol": self.symbol, "margin": self._margin_required()}

    def submit(self, order: Order) -> Order:
        """باز کردن پوزیشن فارکس Paper (بلند یا کوتاه)."""
        if self.qty != 0:
            raise LiveError("forex_paper: پوزیشن باز تکراری رد شد.")
        symbol = normalize_symbol(order.symbol or self.symbol)
        if not is_forex_symbol(symbol):
            raise LiveError(f"forex_paper: نماد فارکس نیست: {symbol!r}")
        if not is_forex_major(symbol):
            raise LiveError(
                "forex_paper: فقط جفت‌های اصلی انتخاب‌شده برای خط Paper "
                f"پشتیبانی می‌شوند (EURUSD, GBPUSD, USDJPY, AUDUSD, USDCAD, USDCHF): {symbol}")
        pair = split_forex_symbol(symbol)
        if pair is None:
            raise LiveError(f"forex_paper: نماد فارکس نیست: {symbol!r}")
        base_c, quote_c = pair
        if quote_c != "USD" and base_c != "USD":
            raise LiveError(
                "forex_paper: جفت‌های کراس (مثل EURGBP) فعلاً جای خالی‌اند؛ "
                f"فقط جفت‌های USDمحور پشتیبانی می‌شوند: {symbol}")
        qty = abs(float(order.quantity))
        price = float(order.price)
        if qty <= 0 or price <= 0:
            raise LiveError("forex_paper: مقدار/قیمت نامعتبر.")
        notional_usd = self._notional_usd(qty, price, symbol)
        # Forex commissions are configured in USD per standard lot, not as
        # crypto-style percentages of notional.
        fee = (qty / 100_000.0) * self.commission_usd_per_lot
        spread_cost = notional_usd * (self.spread_bps / 10000.0) / 2.0
        margin = notional_usd / self.leverage
        if fee + spread_cost + margin > self.cash:
            raise LiveError(f"forex_paper: مارجین/موجودی ناکافی ({self.cash:.2f}).")
        self.cash -= fee + spread_cost
        self.fees += fee + spread_cost
        self.qty = qty if order.side == Side.BUY else -qty
        self.entry = price
        self.opened = time.time()
        self.symbol = symbol
        order.filled = True
        order.slippage = (self.spread_bps / 10000.0) / 2.0
        self._save()
        return order

    def close(self, qty: float, mark: float, reason: str) -> float:
        """بستن پوزیشن و تسویهٔ خالص سود/زیان (پس از اسپرد، کارمزد، سواپ)."""
        if self.qty == 0:
            return 0.0
        q = min(abs(float(qty)), abs(self.qty))
        mark = float(mark)
        direction = 1.0 if self.qty > 0 else -1.0
        gross = self._pnl_usd(direction * q, self.entry, mark, self.symbol)
        notional_usd_close = self._notional_usd(q, mark, self.symbol)
        entry_notional_usd = self._notional_usd(q, self.entry, self.symbol)
        spread_cost = notional_usd_close * (self.spread_bps / 10000.0) / 2.0
        fee = (q / 100_000.0) * self.commission_usd_per_lot
        days = max(0.0, (time.time() - self.opened) / 86400.0) if self.opened else 0.0
        swap_bps = self.swap_long_bps_per_day if direction > 0 else self.swap_short_bps_per_day
        swap_cost = entry_notional_usd * (swap_bps / 10000.0) * days
        net = gross - spread_cost - fee - swap_cost
        self.cash += net
        self.fees += spread_cost + fee
        self.swaps += swap_cost

        # A partial close must leave the residual position intact.  Clearing
        # the whole position here would silently erase exposure and corrupt
        # subsequent equity/risk calculations.
        remaining = abs(self.qty) - q
        if remaining <= max(1e-12, abs(self.qty) * 1e-12):
            self.qty = 0.0
            self.entry = 0.0
            self.opened = 0.0
            self.symbol = ""
        else:
            self.qty = direction * remaining

        self._save()
        return net
