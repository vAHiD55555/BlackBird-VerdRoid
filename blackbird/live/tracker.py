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

import inspect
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
                 strategy_id: Optional[str] = None,
                 technique: Optional[str] = None) -> None:
        technique = (technique
                     or getattr(proposal, "technique", None)
                     or self._technique_for_scout(getattr(proposal, "scout", None)))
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
            "last_bar_ts": 0,
            "strategy": strategy_id,
            "scout": getattr(proposal, "scout", None),
            "technique": technique or "",
            "risk": abs(proposal.entry - proposal.stop) * order.quantity,
            "risk_unit": abs(proposal.entry - proposal.stop),
            "best": order.price,
        })

    @staticmethod
    def _technique_for_scout(scout) -> str:
        from . import technique_scores
        return technique_scores.technique_for_scout(scout)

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
        candidates = [old_stop, entry]          # breakeven حداقل
        locked = gain >= self.lock_at_r * R
        if locked:
            candidates.append(entry + direction * R)   # قفل سود
        ancient_ladder = pos.get("trail_r_unit") is not None
        if atr_for_trail > 0 and (not ancient_ladder or locked):
            candidates.append(price - direction * self.trail_atr * atr_for_trail)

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

    def _broker_close(self, qty: float, exit_price: float, reason: str,
                      symbol: str) -> float:
        close = self.broker.close
        try:
            params = inspect.signature(close).parameters
            accepts_symbol = ("symbol" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in params.values()))
        except (TypeError, ValueError):
            accepts_symbol = False
        if accepts_symbol:
            return close(qty, exit_price, reason, symbol=symbol)
        return close(qty, exit_price, reason)

    # ---------- بررسی خروج ----------
    def check(self, candle: Optional[Candle], mark: float,
              halted: bool = False, symbol: Optional[str] = None) -> Optional[ClosedTrade]:
        open_map = self.store.open_positions()
        if not open_map:
            return None
        key = symbol
        if key is None:
            key = next(iter(open_map))
        pos = self.store.get_open(key)
        if pos is None:
            for cand_key, cand_pos in open_map.items():
                if str(cand_pos.get("symbol") or cand_key) == str(key):
                    pos, key = cand_pos, cand_key
                    break
        if not pos:
            return None
        pos_symbol = str(pos.get("symbol") or key)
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
        pnl = self._broker_close(qty, exit_price, reason, pos_symbol)
        if pnl == 0.0:
            pnl = (exit_price - pos["entry"]) * qty * (1 if is_buy else -1)
        risk = max(1e-9, float(pos.get("risk", 0.0)))
        trade = ClosedTrade(
            id=str(pos["id"]), symbol=str(pos["symbol"]), side=str(pos["side"]),
            qty=qty, entry=float(pos["entry"]), exit=float(exit_price),
            stop=float(pos["stop"]), target=float(pos.get("target") or 0.0),
            opened=float(pos["opened"]), closed=time.time(),
            r_multiple=round(pnl / risk, 4), pnl=round(pnl, 6),
            fee=0.0, reason=reason,
            technique=str(pos.get("technique") or ""),
        )
        self.store.add_closed(trade)
        self.store.remove_open(key)
        return trade