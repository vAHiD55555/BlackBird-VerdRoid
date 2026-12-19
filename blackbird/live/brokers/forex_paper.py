"""بروکر Paper فارکس — شبیه‌سازی واقع‌گرایانه‌تر، فقط کاغذی.

قراردادش دقیقاً مثل PaperBroker است (available/equity/position/submit/close)
تا Tracker و هستهٔ آلفا بدون تغییر کار کنند. تفاوت‌ها با Paper کریپتو:
  - جفت‌های USDمحور (EURUSD و USDJPY و مانند آن)؛ جفت‌های کراس (EURGBP)
    فعلاً جای خالی‌اند و رد می‌شوند تا تبدیل سود/زیان گمراه‌کننده نشود.
  - هزینهٔ ورود/خروج = نیمی از اسپرد + کارمزد سفارش (commission proxy).
  - مارجین بر مبنای اهرم (پیش‌فرض ۵۰) از موجودی قابل‌استفاده کم می‌شود؛
    پول نقد هنگام بازکردن دست نخورده می‌ماند و سود/زیان در بستن تسویه می‌شود.
  - سواپ شبانه اگر در کانفیگ تنظیم شود (bps در روز روی نوشنال ورود) اعمال می‌شود؛
    پیش‌فرض صفر است تا عدد جعلی وارد مدل نشود.
  - مقدار سفارش (qty) واحد ارز پایه است (۱ لات استاندارد = ۱۰۰٬۰۰۰ واحد).
حالت در فایل جدا (broker_forex_paper.json) ذخیره می‌شود تا با Paper کریپتو قاطی نشود.
این بروکر هرگز به شبکه وصل نمی‌شود و سفارش واقعی ثبت نمی‌کند.
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path
from typing import Optional

from ...models import Order, Side
from ..http import LiveError
from ..instruments import is_forex_symbol, normalize_symbol, split_forex_symbol


class ForexPaperBroker:
    name = "forex_paper"
    live = False

    def __init__(self, balance: float, spread_bps: float = 8.0,
                 maker_fee: float = 0.0002, taker_fee: float = 0.0006,
                 path: Path | None = None, leverage: float = 50.0,
                 swap_long_bps_per_day: float = 0.0,
                 swap_short_bps_per_day: float = 0.0) -> None:
        self.spread_bps = float(spread_bps)
        self.maker_fee = float(maker_fee)
        self.taker_fee = float(taker_fee)
        self.leverage = max(1.0, float(leverage))
        self.swap_long_bps_per_day = float(swap_long_bps_per_day)
        self.swap_short_bps_per_day = float(swap_short_bps_per_day)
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
            if not isinstance(d, dict):
                raise ValueError("state root must be an object")
            required = {"cash", "qty", "entry", "opened", "fees", "swaps", "symbol"}
            if not required.issubset(d):
                raise ValueError("required forex broker state fields are missing")
            values = {k: float(d[k]) for k in ("cash", "qty", "entry", "opened", "fees", "swaps")}
            if not all(math.isfinite(v) for v in values.values()):
                raise ValueError("non-finite forex broker state")
            if values["cash"] < 0 or values["fees"] < 0 or values["entry"] < 0:
                raise ValueError("forex broker state invariant failed")
            if abs(values["qty"]) > 1e-12 and values["entry"] <= 0:
                raise ValueError("open forex position has no entry price")
            self.cash, self.qty, self.entry = values["cash"], values["qty"], values["entry"]
            self.opened, self.fees, self.swaps = values["opened"], values["fees"], values["swaps"]
            self.symbol = str(d["symbol"])
        except (json.JSONDecodeError, OSError, ValueError, TypeError) as exc:
            raise LiveError("Forex paper broker state is corrupt; refusing to reset the account.") from exc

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
        fee_rate = self.maker_fee if order.maker else self.taker_fee
        fee = notional_usd * fee_rate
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

    def close(self, qty: float, mark: float, reason: str, *, maker: bool = False) -> float:
        """بستن پوزیشن فارکس؛ خروج فعلاً همیشه با نرخ Taker محاسبه می‌شود.""""
        if self.qty == 0:
            return 0.0
        q = min(abs(float(qty)), abs(self.qty))
        mark = float(mark)
        direction = 1.0 if self.qty > 0 else -1.0
        gross = self._pnl_usd(direction * q, self.entry, mark, self.symbol)
        notional_usd_close = self._notional_usd(q, mark, self.symbol)
        entry_notional_usd = self._notional_usd(q, self.entry, self.symbol)
        spread_cost = notional_usd_close * (self.spread_bps / 10000.0) / 2.0
        fee = notional_usd_close * self.taker_fee
        days = max(0.0, (time.time() - self.opened) / 86400.0) if self.opened else 0.0
        swap_bps = self.swap_long_bps_per_day if direction > 0 else self.swap_short_bps_per_day
        swap_cost = entry_notional_usd * (swap_bps / 10000.0) * days
        net = gross - spread_cost - fee - swap_cost
        self.cash += net
        self.fees += spread_cost + fee
        self.swaps += swap_cost
        self.qty = 0.0
        self.entry = 0.0
        self.opened = 0.0
        self.symbol = ""
        self._save()
        return net
