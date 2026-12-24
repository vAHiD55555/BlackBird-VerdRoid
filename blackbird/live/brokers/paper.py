"""بروکر کاغذی (Paper) — پیش‌فرض پروژه؛ بدون کلید، بدون ریسک واقعی.

از معاملات بلند و کوتاه (long/short) پشتیبانی می‌کند — مثل یک بروکر
مشتقهٔ واقعی. قوانین سخت: کارمزد، بدون لغزش برای Maker، رد سفارش اگر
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
from ..costs import (
    DEFAULT_MAKER_FEE, DEFAULT_SLIPPAGE, DEFAULT_TAKER_FEE, fill_price,
)
from ..http import LiveError


class PaperBroker:
    name = "paper"
    live = False

    def __init__(self, balance: float, maker_fee: float = DEFAULT_MAKER_FEE,
                 taker_fee: float = DEFAULT_TAKER_FEE, path: Path | None = None,
                 margin_frac: float = 0.2) -> None:
        self.maker_fee = maker_fee
        self.taker_fee = taker_fee
        self.slippage_fee = DEFAULT_SLIPPAGE
        self.margin_frac = margin_frac
        self.path = path
        self.initial_balance = float(balance)
        self.cash = float(balance)
        self.positions: dict[str, dict] = {}
        self.fees = 0.0
        self.realized_pnl = 0.0
        self.trades = 0
        self.wins = 0
        self._mark = 0.0
        self._load()

    # ---------- legacy single-position attributes ----------
    def _legacy_key(self) -> Optional[str]:
        if len(self.positions) == 1:
            return next(iter(self.positions))
        if "" in self.positions:
            return ""
        return None

    def _key_for(self, symbol: Optional[str]) -> Optional[str]:
        if symbol is not None and symbol in self.positions:
            return symbol
        if symbol is not None:
            for key, pos in self.positions.items():
                if str(pos.get("symbol") or key) == str(symbol):
                    return key
            if "" in self.positions:
                return ""
            return None
        return self._legacy_key()

    @property
    def qty(self) -> float:
        if not self.positions:
            return 0.0
        if len(self.positions) == 1:
            return float(next(iter(self.positions.values())).get("qty", 0.0))
        return sum(float(p.get("qty", 0.0)) for p in self.positions.values())

    @qty.setter
    def qty(self, value: float) -> None:
        value = float(value)
        key = self._legacy_key()
        if key is None:
            if value == 0.0:
                return
            key = ""
            self.positions[key] = {
                "symbol": "", "qty": value, "entry": 0.0,
                "opened": time.time(),
            }
        elif value == 0.0:
            if len(self.positions) == 1:
                self.positions.pop(key, None)
                return
            self.positions[key]["qty"] = 0.0
            return
        else:
            self.positions[key]["qty"] = value

    @property
    def entry(self) -> float:
        if not self.positions:
            return 0.0
        if len(self.positions) == 1:
            return float(next(iter(self.positions.values())).get("entry", 0.0))
        total = sum(abs(float(p.get("qty", 0.0))) for p in self.positions.values())
        if total <= 0:
            return 0.0
        return sum(float(p.get("entry", 0.0)) * abs(float(p.get("qty", 0.0)))
                   for p in self.positions.values()) / total

    @entry.setter
    def entry(self, value: float) -> None:
        value = float(value)
        key = self._legacy_key()
        if key is None:
            key = ""
            self.positions[key] = {
                "symbol": "", "qty": 0.0, "entry": value,
                "opened": 0.0,
            }
        else:
            self.positions[key]["entry"] = value

    @property
    def opened(self) -> float:
        if not self.positions:
            return 0.0
        if len(self.positions) == 1:
            return float(next(iter(self.positions.values())).get("opened", 0.0))
        return 0.0

    @opened.setter
    def opened(self, value: float) -> None:
        key = self._legacy_key()
        if key is None:
            key = ""
            self.positions[key] = {
                "symbol": "", "qty": 0.0, "entry": 0.0,
                "opened": float(value),
            }
        else:
            self.positions[key]["opened"] = float(value)

    # ---------- ذخیره/بازیابی ----------
    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            self.cash = float(d.get("cash", self.cash))
            self.fees = float(d.get("fees", 0.0))
            self.realized_pnl = float(d.get("realized_pnl", self.realized_pnl))
            self.trades = int(d.get("trades", self.trades))
            self.wins = int(d.get("wins", self.wins))
            self.initial_balance = float(d.get("initial_balance", self.initial_balance))
            raw_positions = d.get("positions")
            if isinstance(raw_positions, dict):
                for sym, pos in raw_positions.items():
                    if not isinstance(pos, dict):
                        continue
                    qty = float(pos.get("qty", 0.0))
                    if abs(qty) <= 1e-12:
                        continue
                    key = str(pos.get("symbol") or sym or "")
                    self.positions[key] = {
                        "symbol": key,
                        "qty": qty,
                        "entry": float(pos.get("entry", 0.0)),
                        "opened": float(pos.get("opened", 0.0)),
                    }
            else:
                qty = float(d.get("qty", 0.0))
                entry = float(d.get("entry", 0.0))
                opened = float(d.get("opened", 0.0))
                if abs(qty) > 1e-12:
                    key = str(d.get("symbol") or "")
                    self.positions[key] = {
                        "symbol": key, "qty": qty, "entry": entry,
                        "opened": opened,
                    }
        except (json.JSONDecodeError, OSError, ValueError, TypeError):
            self.positions = {}
            pass   # فایل خراب → شروع تازه با موجودی اولیه

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        positions = {k: dict(v) for k, v in self.positions.items()}
        single = len(self.positions) == 1
        only = next(iter(self.positions.values())) if single else None
        tmp.write_text(json.dumps({
            "cash": self.cash,
            "positions": positions,
            "qty": self.qty,
            "entry": self.entry,
            "opened": self.opened,
            "symbol": (only.get("symbol") if only else None),
            "fees": self.fees, "ts": time.time(),
            "realized_pnl": self.realized_pnl, "trades": self.trades,
            "wins": self.wins, "initial_balance": self.initial_balance,
        }), encoding="utf-8")
        os.replace(tmp, self.path)

    # ---------- واسط ----------
    def available(self) -> float:
        return max(0.0, self.cash)

    def equity(self, mark: Optional[float] = None, symbol: Optional[str] = None) -> float:
        if symbol is not None:
            pos = self.position(symbol)
            if pos is None:
                return self.cash
            return self.cash + float(pos.get("qty", 0.0)) * float(mark or 0.0)
        if not self.positions:
            return self.cash
        if len(self.positions) == 1:
            return self.cash + self.qty * float(mark or 0.0)
        total = self.cash
        for pos in self.positions.values():
            price = mark if mark is not None else pos.get("entry", 0.0)
            total += float(pos.get("qty", 0.0)) * float(price or 0.0)
        return total

    def equity_with_marks(self, marks: Optional[dict] = None,
                          default_mark: Optional[float] = None) -> float:
        marks = marks or {}
        total = self.cash
        for key, pos in self.positions.items():
            sym = str(pos.get("symbol") or key)
            price = marks.get(sym)
            if price is None:
                price = default_mark if default_mark is not None else pos.get("entry", 0.0)
            total += float(pos.get("qty", 0.0)) * float(price or 0.0)
        return total

    def position(self, symbol: Optional[str] = None) -> Optional[dict]:
        if not self.positions:
            return None
        key = self._key_for(symbol)
        if key is None:
            return None
        pos = self.positions[key]
        if abs(float(pos.get("qty", 0.0))) <= 1e-12:
            return None
        return {
            "symbol": str(pos.get("symbol") or key),
            "qty": float(pos.get("qty", 0.0)),
            "entry": float(pos.get("entry", 0.0)),
            "opened": float(pos.get("opened", 0.0)),
        }

    def open_positions(self) -> dict[str, dict]:
        return {k: dict(v) for k, v in self.positions.items()}

    def submit(self, order: Order) -> Order:
        """باز کردن یک پوزیشن جدید (بلند یا کوتاه)."""
        symbol = str(order.symbol or "")
        if symbol and self._key_for(symbol) is not None:
            raise LiveError(f"paper: symbol already open ({symbol}).")
        if not symbol and self.positions:
            raise LiveError("paper: symbol already open.")
        fee_rate = self.maker_fee if order.maker else self.taker_fee
        notional = order.quantity * order.price
        fee = notional * fee_rate
        if order.side == Side.BUY:
            if notional + fee > self.cash:
                raise LiveError(f"paper: موجودی ناکافی ({self.cash:.2f}).")
            self.cash -= notional + fee
            qty = order.quantity
        else:  # SELL → باز کردن کوتاه (شورت)
            margin = notional * self.margin_frac
            if margin + fee > self.cash:
                raise LiveError(f"paper: وثیقه ناکافی برای شورت ({self.cash:.2f}).")
            self.cash += notional - fee
            qty = -order.quantity
        key = symbol or ""
        self.positions[key] = {
            "symbol": symbol,
            "qty": qty,
            "entry": order.price,
            "opened": time.time(),
        }
        self.fees += fee
        order.filled = True
        order.slippage = fee_rate if not order.maker else 0.0
        self._save()
        return order

    def close(self, qty: float, mark: float, reason: str,
              symbol: Optional[str] = None) -> float:
        """بستن پوزیشن باز و برگرداندن سود/زیان واقعی‌شده."""
        if not self.positions:
            return 0.0
        key = self._key_for(symbol)
        if key is None:
            return 0.0
        pos = self.positions[key]
        pos_qty = float(pos.get("qty", 0.0))
        if abs(pos_qty) <= 1e-12:
            self.positions.pop(key, None)
            return 0.0
        q = min(abs(float(qty)), abs(pos_qty))
        entry = float(pos.get("entry", 0.0))
        reason_key = str(reason or "").strip().lower()
        is_target = reason_key in ("target", "take_profit")
        if is_target:
            # خروج لیمیت (هدف): maker، بدون لغزش.
            exit_price = float(mark)
            fee_rate = self.maker_fee
        else:
            # خروج بازار (حد ضرر/زمان/توقف): taker + لغزش adverse روی قیمت خروج.
            side = "BUY" if pos_qty > 0 else "SELL"
            exit_price = fill_price(mark, side, self.slippage_fee, exit=True)
            fee_rate = self.taker_fee
        fee = q * exit_price * fee_rate
        if pos_qty > 0:   # بلند → فروش برای بستن
            pnl = (exit_price - entry) * q - fee
            self.cash += q * exit_price - fee
            remaining = pos_qty - q
        else:              # کوتاه → خرید برای بستن
            pnl = (entry - exit_price) * q - fee
            self.cash -= q * exit_price + fee
            remaining = pos_qty + q
        self.fees += fee
        if abs(remaining) <= 1e-12:
            self.positions.pop(key, None)
        else:
            pos["qty"] = remaining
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

    def unrealized_pnl(self, mark: float | None = None,
                       symbol: Optional[str] = None) -> float:
        if symbol is not None:
            pos = self.position(symbol)
            if pos is None:
                return 0.0
            entry = float(pos["entry"])
            qty = float(pos["qty"])
            m = entry if mark is None else float(mark)
            if mark is None and self._mark:
                m = self._mark
            return (m - entry) * qty
        if not self.positions:
            return 0.0
        if len(self.positions) == 1:
            pos = next(iter(self.positions.values()))
            entry = float(pos.get("entry", 0.0))
            qty = float(pos.get("qty", 0.0))
            m = entry if mark is None else float(mark)
            if mark is None:
                m = self._mark if self._mark else entry
            if qty == 0:
                return 0.0
            if qty > 0:
                return (m - entry) * qty
            return (entry - m) * abs(qty)
        total = 0.0
        for key, pos in self.positions.items():
            entry = float(pos.get("entry", 0.0))
            qty = float(pos.get("qty", 0.0))
            m = mark if mark is not None else entry
            total += (m - entry) * qty
        return total

    def total_pnl(self, mark: float | None = None) -> float:
        m = mark if mark is not None else (self._mark if self._mark else self.entry)
        return self.realized_pnl + self.unrealized_pnl(m)

    def equity_with_mark(self, mark: float | None = None) -> float:
        if not self.positions:
            return self.cash
        if len(self.positions) == 1:
            m = mark if mark is not None else (self._mark if self._mark else self.entry)
            return self.equity(m) if m else self.cash
        return self.equity_with_marks(default_mark=mark)

    def win_rate(self) -> float:
        if self.trades <= 0:
            return 0.0
        return self.wins / self.trades

    def snapshot(self) -> dict:
        m = self._mark if self._mark else (self.entry if self.entry else 0.0)
        pos = self.position()
        rows = []
        for key, item in self.positions.items():
            row = dict(item)
            row.setdefault("symbol", key)
            rows.append(row)
        return {
            "cash": self.cash,
            "equity": self.equity(m) if m else self.cash,
            "initial_balance": self.initial_balance,
            "realized_pnl": self.realized_pnl,
            "unrealized_pnl": self.unrealized_pnl(m),
            "total_pnl": self.total_pnl(m),
            "fees": self.fees,
            "position": pos,
            "positions": rows,
            "entry_price": (pos or {}).get("entry"),
            "size": (pos or {}).get("qty", 0.0),
            "trades": self.trades,
            "wins": self.wins,
            "win_rate": self.win_rate(),
            "mark_price": m,
        }
