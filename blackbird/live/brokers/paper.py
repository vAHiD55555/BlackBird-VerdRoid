"""بروکر کاغذی (Paper) — پیش‌فرض پروژه؛ بدون کلید، بدون ریسک واقعی.

از معاملات بلند و کوتاه (long/short) پشتیبانی می‌کند — مثل یک بروکر
مشتقهٔ واقعی. قوانین سخت: کارمزد دو طرف (حداقل ۰.۲۲٪ رفت‌وبرگشت،
هم‌راستا با cost_bp=22)، بدون لغزش برای Maker، رد سفارش اگر
موجودی/وثیقه کافی نیست. حالت در `var/broker_paper.json` ذخیره می‌شود
تا بعد از ری‌استارت هم زنده بماند.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Optional

from ...models import Order, Side
from ..http import LiveError

# حداقل هزینهٔ رفت‌وبرگشت: ۰.۲۲٪ نوشنال (۲۲ بیس‌پوینت) — همان cost_bp موتور.
MIN_ROUND_TRIP_COST = 0.0022


class PaperBroker:
    name = "paper"
    live = False

    def __init__(self, balance: float, maker_fee: float = 0.0002,
                 taker_fee: float = 0.0006, path: Path | None = None,
                 margin_frac: float = 0.2, slip_buffer: float = 0.0005,
                 min_round_trip_cost: float = MIN_ROUND_TRIP_COST) -> None:
        self.maker_fee = maker_fee
        self.taker_fee = taker_fee
        self.slip_buffer = max(0.0, float(slip_buffer))
        self.min_round_trip_cost = max(float(min_round_trip_cost),
                                       2.0 * (float(taker_fee) + self.slip_buffer))
        self.margin_frac = margin_frac
        self.path = path
        self.initial_balance = float(balance)
        self.cash = float(balance)
        self.qty = 0.0          # مثبت = بلند، منفی = کوتاه
        self.entry = 0.0
        self.opened = 0.0
        self.entry_fee = 0.0    # کارمزد سمت ورود برای پوزیشن باز
        self.fees = 0.0
        self.realized_pnl = 0.0
        self.trades = 0
        self.wins = 0
        self.last_trade_fee = 0.0
        self.last_close_fee = 0.0
        self._mark = 0.0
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
            self.entry_fee = float(d.get("entry_fee", 0.0))
            self.fees = float(d.get("fees", 0.0))
            self.realized_pnl = float(d.get("realized_pnl", self.realized_pnl))
            self.trades = int(d.get("trades", self.trades))
            self.wins = int(d.get("wins", self.wins))
            self.initial_balance = float(d.get("initial_balance", self.initial_balance))
        except (json.JSONDecodeError, OSError, ValueError):
            pass   # فایل خراب → شروع تازه با موجودی اولیه

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "cash": self.cash, "qty": self.qty, "entry": self.entry,
            "opened": self.opened, "entry_fee": self.entry_fee,
            "fees": self.fees, "ts": time.time(),
            "realized_pnl": self.realized_pnl, "trades": self.trades,
            "wins": self.wins, "initial_balance": self.initial_balance,
        }), encoding="utf-8")
        os.replace(tmp, self.path)

    def _entry_rate(self, maker: bool) -> float:
        base = self.maker_fee if maker else self.taker_fee
        # کارمزد + لغزش سمت ورود؛ هرگز کمتر از نرخ taker نیست.
        return max(float(base), float(self.taker_fee)) + self.slip_buffer

    def _exit_rate(self) -> float:
        # خروج (استاپ/هدف/زمان) همیشه بازار است: taker + لغزش.
        return float(self.taker_fee) + self.slip_buffer

    # ---------- واسط ----------
    def available(self) -> float:
        return max(0.0, self.cash)

    def equity(self, mark: float) -> float:
        return self.cash + self.qty * mark

    def position(self) -> Optional[dict]:
        if self.qty == 0:
            return None
        return {"qty": self.qty, "entry": self.entry, "opened": self.opened,
                "fee": self.entry_fee}

    def submit(self, order: Order) -> Order:
        """باز کردن پوزیشن جدید؛ کارمزد ورود همان لحظه ثبت و کسر می‌شود."""
        if self.qty != 0:
            raise LiveError("paper: پوزیشن باز تکراری رد شد.")
        entry_rate = self._entry_rate(bool(order.maker))
        notional = abs(order.quantity * order.price)
        fee = notional * entry_rate
        if order.side == Side.BUY:
            if notional + fee > self.cash:
                raise LiveError(f"paper: موجودی ناکافی ({self.cash:.2f}).")
            self.cash -= notional + fee
            self.qty = order.quantity
        else:  # SELL → باز کردن کوتاه (شورت)
            margin = notional * self.margin_frac
            if margin + fee > self.cash:
                raise LiveError(f"paper: وثیقه ناکافی برای شورت ({self.cash:.2f}).")
            self.cash += notional - fee
            self.qty = -order.quantity
        self.entry = order.price
        self.opened = time.time()
        self.entry_fee = fee
        self.fees += fee
        self.last_trade_fee = fee
        self.last_close_fee = 0.0
        order.filled = True
        order.slippage = entry_rate
        self._save()
        return order

    def close(self, qty: float, mark: float, reason: str) -> float:
        """بستن پوزیشن باز؛ برمی‌گرداند سود/زیان خالص پس از کارمزد دو طرف."""
        if self.qty == 0:
            return 0.0
        q = min(abs(qty), abs(self.qty))
        entry_price = float(self.entry)
        entry_fee = float(self.entry_fee)
        if abs(q - abs(self.qty)) > 1e-12 and abs(self.qty) > 0:
            entry_fee = entry_fee * (q / abs(self.qty))
        exit_notional = q * abs(float(mark))
        close_fee = exit_notional * self._exit_rate()
        # تضمین کف هزینهٔ رفت‌وبرگشت روی نوشنال ورود.
        min_total = q * abs(entry_price) * self.min_round_trip_cost
        if entry_fee + close_fee < min_total:
            close_fee = max(0.0, min_total - entry_fee)
        if self.qty > 0:   # بلند → فروش برای بستن
            gross = (float(mark) - entry_price) * q
            self.cash += q * float(mark) - close_fee
        else:              # کوتاه → خرید برای بستن
            gross = (entry_price - float(mark)) * q
            self.cash -= q * float(mark) + close_fee
        pnl = gross - entry_fee - close_fee
        self.qty = 0.0
        self.entry = 0.0
        self.entry_fee = 0.0
        self.fees += close_fee
        self.last_trade_fee = entry_fee + close_fee
        self.last_close_fee = close_fee
        self._save()
        return pnl

    # ---------- P&L و آمار ----------
    def record_trade(self, pnl: float) -> None:
        self.realized_pnl += float(pnl)
        self.trades += 1
        if pnl > 0:
            self.wins += 1
        self._save()

    @property
    def mark(self) -> float:
        if self._mark and self._mark > 0:
            return self._mark
        return self.entry if self.entry else 0.0

    @mark.setter
    def mark(self, value: float) -> None:
        self._mark = float(value)

    def unrealized_pnl(self, mark: float | None = None) -> float:
        m = self.entry if mark is None else mark
        if mark is None:
            m = self._mark if self._mark else self.entry
        if self.qty == 0:
            return 0.0
        if self.qty > 0:
            return (m - self.entry) * self.qty
        return (self.entry - m) * abs(self.qty)

    def total_pnl(self, mark: float | None = None) -> float:
        m = mark if mark is not None else (self._mark if self._mark else self.entry)
        return self.realized_pnl + self.unrealized_pnl(m)

    def equity_with_mark(self, mark: float | None = None) -> float:
        m = mark if mark is not None else (self._mark if self._mark else self.entry)
        return self.equity(m) if m else self.cash

    def win_rate(self) -> float:
        if self.trades <= 0:
            return 0.0
        return self.wins / self.trades

    def snapshot(self) -> dict:
        m = self._mark if self._mark else (self.entry if self.entry else 0.0)
        pos = self.position()
        return {
            "cash": self.cash,
            "equity": self.equity(m) if m else self.cash,
            "initial_balance": self.initial_balance,
            "realized_pnl": self.realized_pnl,
            "unrealized_pnl": self.unrealized_pnl(m),
            "total_pnl": self.total_pnl(m),
            "fees": self.fees,
            "position": pos,
            "entry_price": (pos or {}).get("entry"),
            "size": (pos or {}).get("qty", 0.0),
            "trades": self.trades,
            "wins": self.wins,
            "win_rate": self.win_rate(),
            "mark_price": m,
        }
