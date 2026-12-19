"""بروکر کاغذی (Paper) — پیش‌فرض پروژه؛ بدون کلید، بدون ریسک واقعی.

از معاملات بلند و کوتاه (long/short) پشتیبانی می‌کند — مثل یک بروکر
مشتقهٔ واقعی. قوانین سخت: کارمزد، بدون لغزش برای Maker، رد سفارش اگر
موجودی/وثیقه کافی نیست. حالت در `var/broker_paper.json` ذخیره می‌شود
تا بعد از ری‌استارت هم زنده بماند.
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


class PaperBroker:
    name = "paper"
    live = False

    def __init__(self, balance: float, maker_fee: float = 0.0002,
                 taker_fee: float = 0.0006, path: Path | None = None,
                 margin_frac: float = 0.2) -> None:
        self.maker_fee = maker_fee
        self.taker_fee = taker_fee
        self.margin_frac = margin_frac
        self.path = path
        self.initial_balance = float(balance)
        self.cash = float(balance)
        self.qty = 0.0          # مثبت = بلند، منفی = کوتاه
        self.entry = 0.0
        self.opened = 0.0
        self.fees = 0.0
        self.realized_pnl = 0.0
        self.trades = 0
        self.wins = 0
        self._mark = 0.0
        self._load()

    # ---------- ذخیره/بازیابی ----------
    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(d, dict):
                raise ValueError("state root must be an object")
            required = {"cash", "qty", "entry", "opened", "fees", "trades", "wins", "initial_balance"}
            if not required.issubset(d):
                raise ValueError("required broker state fields are missing")
            values = {
                "cash": float(d["cash"]), "qty": float(d["qty"]),
                "entry": float(d["entry"]), "opened": float(d["opened"]),
                "fees": float(d["fees"]),
                "realized_pnl": float(d.get("realized_pnl", self.realized_pnl)),
                "initial_balance": float(d["initial_balance"]),
            }
            if not all(math.isfinite(v) for v in values.values()):
                raise ValueError("non-finite broker state")
            trades, wins = int(d["trades"]), int(d["wins"])
            if (values["cash"] < 0 or values["fees"] < 0 or values["initial_balance"] <= 0
                    or trades < 0 or wins < 0 or wins > trades
                    or (abs(values["qty"]) > 1e-12 and values["entry"] <= 0)):
                raise ValueError("broker state invariant failed")
            self.cash, self.qty, self.entry = values["cash"], values["qty"], values["entry"]
            self.opened, self.fees = values["opened"], values["fees"]
            self.realized_pnl, self.initial_balance = values["realized_pnl"], values["initial_balance"]
            self.trades, self.wins = trades, wins
        except (json.JSONDecodeError, OSError, ValueError, TypeError) as exc:
            raise LiveError("Paper broker state is corrupt; refusing to reset the account.") from exc

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "cash": self.cash, "qty": self.qty, "entry": self.entry,
            "opened": self.opened, "fees": self.fees, "ts": time.time(),
            "realized_pnl": self.realized_pnl, "trades": self.trades,
            "wins": self.wins, "initial_balance": self.initial_balance,
        }), encoding="utf-8")
        os.replace(tmp, self.path)

    # ---------- واسط ----------
    def available(self) -> float:
        return max(0.0, self.cash)

    def equity(self, mark: float) -> float:
        return self.cash + self.qty * mark

    def position(self) -> Optional[dict]:
        if self.qty == 0:
            return None
        return {"qty": self.qty, "entry": self.entry, "opened": self.opened}

    def submit(self, order: Order) -> Order:
        """باز کردن یک پوزیشن جدید (بلند یا کوتاه)."""
        if self.qty != 0:
            raise LiveError("paper: پوزیشن باز تکراری رد شد.")
        fee_rate = self.maker_fee if order.maker else self.taker_fee
        notional = order.quantity * order.price
        fee = notional * fee_rate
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
        self.fees += fee
        order.filled = True
        order.slippage = fee_rate if not order.maker else 0.0
        self._save()
        return order

    def close(self, qty: float, mark: float, reason: str, *, maker: bool = False) -> float:
        """بستن پوزیشن؛ فقط خروج هدفِ limit با maker=True کارمزد Maker دارد."""
        if self.qty == 0:
            return 0.0
        q = min(abs(qty), abs(self.qty))
        fee_rate = self.maker_fee if maker else self.taker_fee
        fee = q * mark * fee_rate
        if self.qty > 0:   # بلند → فروش برای بستن
            pnl = (mark - self.entry) * q - fee
            self.cash += q * mark - fee
        else:              # کوتاه → خرید برای بستن
            pnl = (self.entry - mark) * q - fee
            self.cash -= q * mark + fee
        self.qty = 0.0
        self.entry = 0.0
        self.fees += fee
        self._save()
        return pnl

    # ---------- P&L و آمار ----------
    def record_trade(self, pnl: float | None) -> None:
        self.trades += 1
        if pnl is not None:
            self.realized_pnl += float(pnl)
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