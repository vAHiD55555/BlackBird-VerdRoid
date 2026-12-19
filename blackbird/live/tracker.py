"""مدیریت پوزیشن (Tracker) — نردبان خروج + trailing.

اولویت خروج (port از trader.js):
  ۱. halted / kill switch → خروج در بازار
  ۲. حد ضرر (stop)       → خروج در بازار (باید بیرون بیاییم)
  ۳. حد سود (target)     → خروج لیمیت (maker می‌مانیم)
  ۴. توقف زمانی           → خروج در بازار
  ۵. فاندینگ             → در هر مرز ۸ساعته محاسبه و در بستن تسویه

نردبان trailing (port از exits.js):
  gain < 1R          → استاپ ساختاری ثابت
  gain >= 1R (beAtR) → استاپ به نقطهٔ ورود (breakeven)
  gain >= 2R (lockAtR) → استاپ به +1R (سود واقعی قفل می‌شود)
  بعد از 1R          → استاپ ۱.۵ ATR پشت بهترین قیمت
"""

from __future__ import annotations

import time
from typing import Optional

from ..models import Side
from .config import LiveConfig
from .feeds import Candle
from .state import ClosedTrade, Store


class Tracker:
    def __init__(self, cfg: LiveConfig, store: Store, broker,
                 max_hold_bars: int = 12,
                 be_at_r: float = 1.0, lock_at_r: float = 2.0,
                 trail_atr: float = 1.5) -> None:
        self.cfg = cfg
        self.store = store
        self.broker = broker
        self.max_hold_bars = max_hold_bars
        self.be_at_r = be_at_r
        self.lock_at_r = lock_at_r
        self.trail_atr = trail_atr

    # ---------- باز کردن ----------
    def reconcile(self) -> bool:
        """Verify broker and tracker files describe the same single open position."""
        qty = float(getattr(self.broker, "qty", 0.0) or 0.0)
        pos = self.store._open if isinstance(self.store._open, dict) else None
        problem = None
        if abs(qty) <= 1e-12 and pos is not None:
            problem = "tracker has an open position but broker is flat"
        elif abs(qty) > 1e-12 and pos is None:
            problem = "broker has an open position but tracker metadata is missing"
        elif abs(qty) > 1e-12 and pos is not None:
            try:
                expected_side = "BUY" if qty > 0 else "SELL"
                pos_side = str(pos.get("side") or "").upper()
                pos_qty = float(pos.get("qty"))
                pos_entry = float(pos.get("entry"))
                broker_entry = float(getattr(self.broker, "entry", 0.0))
                tolerance = max(1e-8, abs(broker_entry) * 1e-8)
                if (pos_side != expected_side
                        or abs(pos_qty - abs(qty)) > max(1e-9, abs(qty) * 1e-8)
                        or abs(pos_entry - broker_entry) > tolerance
                        or not str(pos.get("symbol") or "").strip()):
                    problem = "broker position and tracker metadata do not match"
            except (TypeError, ValueError):
                problem = "broker position metadata is invalid"
        if problem is None:
            return True
        reason = "state reconciliation failed: " + problem
        self.store.halt(reason)
        try:
            from .spool import Spool
            Spool(self.cfg).set_halt(reason)
        except Exception:
            pass
        return False

    def register(self, proposal, order, trade_id: str,
                 strategy_id: Optional[str] = None,
                 entry_fee: Optional[float] = None,
                 proposal_id: Optional[str] = None) -> None:
        self.store.set_open({
            "id": trade_id,
            "symbol": proposal.symbol,
            "side": proposal.side.value,
            "qty": order.quantity,
            "entry": order.price,
            "stop": proposal.stop,
            "target": proposal.target,
            "opened": time.time(),
            "bars": 0,
            "strategy": strategy_id,
            "risk": abs(proposal.entry - proposal.stop) * order.quantity,
            "risk_unit": abs(proposal.entry - proposal.stop),
            "entry_fee": float(entry_fee) if entry_fee is not None else None,
            "proposal_id": str(proposal_id or trade_id),
            "best": order.price,
        })

    # ---------- نردبان trailing ----------
    def _update_stop(self, pos: dict, price: float, atr: float) -> Optional[float]:
        """استاپ را بر اساس نردبان به‌روز می‌کند. استاپ جدید را برمی‌گرداند."""
        R = float(pos.get("risk_unit", 0.0))
        entry = float(pos["entry"])
        is_buy = pos["side"] == Side.BUY.value
        direction = 1.0 if is_buy else -1.0
        if R <= 0 or price <= 0:
            return None

        gain = (price - entry) * direction
        if gain < self.be_at_r * R:
            return None

        old_stop = float(pos["stop"])
        candidates = [old_stop, entry]          # breakeven حداقل
        if gain >= self.lock_at_r * R:
            candidates.append(entry + direction * R)   # قفل سود
        if atr > 0:
            candidates.append(price - direction * self.trail_atr * atr)

        if is_buy:
            new_stop = max(candidates)
            if new_stop > old_stop + 1e-9:
                pos["stop"] = new_stop
                return new_stop
        else:
            new_stop = min(candidates)
            if new_stop < old_stop - 1e-9:
                pos["stop"] = new_stop
                return new_stop
        return None

    # ---------- بررسی خروج ----------
    def check(self, candle: Optional[Candle], mark: float,
              halted: bool = False) -> Optional[ClosedTrade]:
        pos = self.store._open
        if not pos:
            return None
        pos["bars"] = int(pos.get("bars", 0)) + 1
        is_buy = pos["side"] == Side.BUY.value
        exit_price: Optional[float] = None
        reason = ""

        # ۱. Kill switch → خروج فوری در بازار
        if halted:
            exit_price, reason = mark, "halt"

        # ۲. حد ضرر → بازار
        if exit_price is None and candle is not None:
            if is_buy:
                if candle.low <= pos["stop"]:
                    exit_price, reason = pos["stop"], "stop"
            else:
                if candle.high >= pos["stop"]:
                    exit_price, reason = pos["stop"], "stop"

        # ۳. حد سود → لیمیت (maker) — هدف اختیاری است (۰ یا None یعنی بدون هدف)
        if exit_price is None and candle is not None:
            target = pos.get("target")
            if target:
                if is_buy:
                    if candle.high >= target:
                        exit_price, reason = target, "target"
                else:
                    if candle.low <= target:
                        exit_price, reason = target, "target"

        # ۴. توقف زمانی → بازار
        if exit_price is None and pos["bars"] >= self.max_hold_bars:
            exit_price, reason = mark, "time"

        # به‌روزرسانی trailing (اگر هنوز باز است)
        if exit_price is None and candle is not None:
            atr_val = getattr(candle, "atr", 0.0) or 0.0
            self._update_stop(pos, mark, atr_val)
            self.store.set_open(pos)
            return None

        if exit_price is None:
            self.store.set_open(pos)
            return None

        qty = float(pos["qty"])
        from .accounting import funding_cost_for_close
        fees_before = getattr(self.broker, "fees", None)
        swaps_before = getattr(self.broker, "swaps", None)
        pnl_after_exit_costs = self.broker.close(
            qty, exit_price, reason, maker=(reason == "target"))
        closed_at = time.time()
        fees_after = getattr(self.broker, "fees", None)
        swaps_after = getattr(self.broker, "swaps", None)
        exit_fee = (float(fees_after) - float(fees_before)
                    if fees_before is not None and fees_after is not None else None)
        entry_fee = pos.get("entry_fee")
        funding = funding_cost_for_close(self.broker, pos.get("opened"), closed_at,
                                         swaps_before, swaps_after)
        fees_complete = entry_fee is not None and exit_fee is not None
        accounting_complete = fees_complete and funding is not None
        pnl = (float(pnl_after_exit_costs) - float(entry_fee)
               if accounting_complete else None)
        fee_total = (float(entry_fee) + float(exit_fee)
                     if fees_complete else None)
        risk = max(1e-9, float(pos.get("risk", 0.0)))
        if hasattr(self.broker, "record_trade"):
            self.broker.record_trade(pnl)
        trade = ClosedTrade(
            id=str(pos["id"]), symbol=str(pos["symbol"]), side=str(pos["side"]),
            qty=qty, entry=float(pos["entry"]), exit=float(exit_price),
            stop=float(pos["stop"]), target=float(pos.get("target") or 0.0),
            opened=float(pos["opened"]), closed=closed_at,
            r_multiple=round(pnl / risk, 4) if pnl is not None else None,
            pnl=round(pnl, 6) if pnl is not None else None,
            fee=round(fee_total, 8) if fee_total is not None else None,
            reason=reason, funding=round(funding, 8) if funding is not None else None,
            accounting_complete=accounting_complete,
        )
        self.store.add_closed(trade)
        self.store.set_open(None)
        if not accounting_complete:
            reason_text = ("funding settlement crossed but rate is unavailable"
                           if funding is None else
                           "trade accounting incomplete: entry or exit fee unavailable")
            self.store.halt(reason_text)
            try:
                from .spool import Spool
                Spool(self.cfg).set_halt(reason_text)
            except Exception:
                pass
        return trade