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
    def register(self, proposal, order, trade_id: str,
                 strategy_id: Optional[str] = None) -> None:
        entry = float(order.price)
        stop = float(proposal.stop)
        if abs(stop - entry) <= 1e-12:
            raise ValueError("paper: stop must not equal entry")
        self.store.set_open({
            "id": trade_id,
            "symbol": proposal.symbol,
            "side": proposal.side.value,
            "qty": order.quantity,
            "entry": order.price,
            "stop": stop,
            "target": proposal.target,
            "opened": time.time(),
            "bars": 0,
            "last_bar_ts": 0,
            "strategy": strategy_id,
            "risk": abs(proposal.entry - proposal.stop) * order.quantity,
            "risk_unit": abs(proposal.entry - proposal.stop),
            "best": order.price,
        })

    # ---------- نردبان trailing ----------
    def _update_stop(self, pos: dict, price: float, atr: float) -> Optional[float]:
        """استاپ را بر اساس نردبان به‌روز می‌کند. استاپ جدید را برمی‌گرداند."""
        R = float(pos.get("trail_r_unit") or pos.get("risk_unit", 0.0))
        atr_for_trail = float(pos.get("trail_atr_value") or atr or 0.0)
        entry = float(pos["entry"])
        is_buy = pos["side"] == Side.BUY.value
        direction = 1.0 if is_buy else -1.0
        if R <= 0 or price <= 0:
            return None

        gain = (price - entry) * direction
        if gain < self.be_at_r * R:
            return None

        old_stop = float(pos["stop"])
        # Breakeven stop is nudged to the profitable side of entry so the state
        # never stores stop == entry (which caused fake zero-PnL stop exits).
        eps = max(abs(entry) * 1e-6, 1e-9)
        be_stop = entry + direction * eps
        candidates = [old_stop, be_stop]
        locked = gain >= self.lock_at_r * R
        if locked:
            candidates.append(entry + direction * R)   # قفل سود
        ancient_ladder = pos.get("trail_r_unit") is not None
        if atr_for_trail > 0 and (not ancient_ladder or locked):
            candidates.append(price - direction * self.trail_atr * atr_for_trail)

        if is_buy:
            new_stop = max(candidates)
            if abs(new_stop - entry) <= 1e-12:
                new_stop = be_stop
            if new_stop < price and new_stop > old_stop + 1e-9:
                pos["stop"] = new_stop
                return new_stop
        else:
            new_stop = min(candidates)
            if abs(new_stop - entry) <= 1e-12:
                new_stop = be_stop
            if new_stop > price and new_stop < old_stop - 1e-9:
                pos["stop"] = new_stop
                return new_stop
        return None

    def _interval_seconds(self) -> float:
        raw = str(getattr(self.cfg, "interval", "") or "").strip().lower()
        try:
            if raw.endswith("h"):
                return float(raw[:-1]) * 3600.0
            if raw.endswith("d"):
                return float(raw[:-1]) * 86400.0
            return float(raw) * 60.0
        except ValueError:
            return 0.0

    # ---------- بررسی خروج ----------
    def check(self, candle: Optional[Candle], mark: float,
              halted: bool = False) -> Optional[ClosedTrade]:
        pos = self.store._open
        if not pos:
            return None
        trade_id = str(pos.get("id") or "")
        # A position can close exactly once: if its id is already recorded,
        # drop the stale open marker without writing another closed record.
        if trade_id and self.store.has_closed_id(trade_id):
            self.store.set_open(None)
            self.store.save()
            return None
        # Guard against corrupt legacy open state that stored stop == entry.
        if abs(float(pos.get("stop", 0.0)) - float(pos.get("entry", 0.0))) <= 1e-12:
            entry = float(pos.get("entry", 0.0))
            direction = 1.0 if pos["side"] == Side.BUY.value else -1.0
            pos["stop"] = entry + direction * max(abs(entry) * 1e-6, 1e-9)
            self.store.set_open(pos)
        is_buy = pos["side"] == Side.BUY.value
        exit_price: Optional[float] = None
        reason = ""
        # فقط کندلی که بعد از ورود شروع شده می‌تواند حد ضرر یا حد سود را فعال کند.
        # کندل جاری ممکن است high/low قبل از ورود را داشته باشد و خروج جعلی بسازد.
        opened_ts = float(pos.get("opened", 0.0) or 0.0)
        if candle is not None and opened_ts > 0 and candle.ts > 0 and float(candle.ts) < opened_ts:
            candle = None
        # bars فقط با آمدن کندل جدید شمرده می‌شود؛ قبلاً هر فراخوانی (چند ثانیه)
        # یک بار شمرده می‌شد و پوزیشن بعد از ۴ دقیقه به‌جای ۱۲ ساعت بسته می‌شد.
        if candle is not None and candle.ts and candle.ts > 0:
            last_bar_ts = float(pos.get("last_bar_ts", 0.0) or 0.0)
            if float(candle.ts) > last_bar_ts:
                pos["bars"] = int(pos.get("bars", 0)) + 1
                pos["last_bar_ts"] = float(candle.ts)
                self.store.set_open(pos)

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
        elapsed = max(0.0, time.time() - float(pos.get("opened", 0.0) or 0.0))
        interval_sec = self._interval_seconds()
        max_hold_sec = self.max_hold_bars * interval_sec
        if exit_price is None and (pos["bars"] >= self.max_hold_bars
                                   or (max_hold_sec > 0 and elapsed >= max_hold_sec)):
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
        pnl = float(self.broker.close(qty, exit_price, reason))
        trade_fee = float(getattr(self.broker, "last_trade_fee", 0.0) or 0.0)
        risk = max(1e-9, float(pos.get("risk", 0.0)))
        stop_val = float(pos["stop"])
        entry_val = float(pos["entry"])
        if abs(stop_val - entry_val) <= 1e-12:
            direction = 1.0 if is_buy else -1.0
            stop_val = entry_val + direction * max(abs(entry_val) * 1e-6, 1e-9)
        trade = ClosedTrade(
            id=str(pos["id"]), symbol=str(pos["symbol"]), side=str(pos["side"]),
            qty=qty, entry=entry_val, exit=float(exit_price),
            stop=stop_val, target=float(pos.get("target") or 0.0),
            opened=float(pos["opened"]), closed=time.time(),
            r_multiple=round(pnl / risk, 4), pnl=round(pnl, 6),
            fee=round(trade_fee, 8), reason=reason,
        )
        recorded = self.store.record_close_once(trade)
        return trade if recorded else None