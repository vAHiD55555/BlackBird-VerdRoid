"""پژوهشگر — کشف روزانهٔ استراتژی‌های جدید.

هر روز (یا هر `research_interval` ثانیه) پژوهشگر:
  ۱) نامزدهایی تولید می‌کند: جهش پارامترهای استراتژی‌های خوب فعلی + الگوهای شناخته‌شده.
  ۲) هر نامزد را روی کندل‌های اخیر پس‌تست می‌کند (شبیه‌سازی معاملات).
  ۳) نامزدهای برنده (امید ریاضی > خط مبنا، profit factor ≥ ۱.۱، حداقل تعداد نمونه)
     را به وضعیت «فعال» ارتقا می‌دهد و به بانک اضافه می‌کند.

این هسته هیچ‌گاه قوانین سخت (ریسک/سرمایه) را تغییر نمی‌دهد؛ فقط «ابزار» جدید
می‌سازد. با شکست کامل، آرام رد می‌شود (بقا مقدم بر کشف).
"""

from __future__ import annotations

import random
import time
from typing import Dict, List, Optional

from .bank import StrategyBank
from .config import LiveConfig
from .feeds import AutoFeed, Candle
from .journal import DiskJournal
from .rulebook import RuleBook, RuleConfig
from .spool import Spool
from .strategy import Strategy, default_params

CORE = "research"

# الگوهای شناخته‌شده (بذر تنوع) — فقط پارامتر، نه کد
TEMPLATES: List[Dict[str, float | int]] = [
    {"ema_fast": 8, "ema_slow": 30, "atr_mult": 1.2, "rr": 2.0},
    {"ema_fast": 20, "ema_slow": 60, "atr_mult": 2.0, "rr": 3.0},
    {"ema_fast": 12, "ema_slow": 48, "atr_mult": 1.5, "rr": 2.5},
    {"ema_fast": 30, "ema_slow": 100, "atr_mult": 1.8, "rr": 2.0},
    {"ema_fast": 10, "ema_slow": 40, "atr_mult": 1.3, "rr": 1.8},
]

KINDS = ["trend", "range", "vwap", "momentum"]
REGIMES = ["up", "down", "range", "any"]


class Researcher:
    name = CORE

    def __init__(self, cfg: Optional[LiveConfig] = None) -> None:
        self.cfg = cfg or LiveConfig.from_env()
        self.cfg.ensure_dirs()
        self.bank = StrategyBank(self.cfg)
        self.feed = AutoFeed(self.cfg.feed, getattr(self.cfg, "frankfurter_base_url", "https://api.frankfurter.dev/v1"))
        self.spool = Spool(self.cfg)
        self.journal = DiskJournal(self.cfg, CORE)
        self.rng = random.Random()

    # ---------- تولید نامزد ----------
    def _mutate(self, base: dict) -> dict:
        """جهش کوچک پارامترها (تنوع کنترل‌شده)."""
        p = dict(base)
        p["ema_fast"] = max(4, int(p["ema_fast"] * self.rng.uniform(0.7, 1.4)))
        p["ema_slow"] = max(12, int(p["ema_slow"] * self.rng.uniform(0.8, 1.3)))
        if p["ema_slow"] <= p["ema_fast"]:
            p["ema_slow"] = p["ema_fast"] * 3
        p["atr_mult"] = round(p["atr_mult"] * self.rng.uniform(0.8, 1.3), 2)
        p["rr"] = round(max(1.2, p["rr"] * self.rng.uniform(0.85, 1.3)), 2)
        p["min_edge_mult"] = round(max(1.1, p.get("min_edge_mult", 1.5)
                                      * self.rng.uniform(0.9, 1.2)), 2)
        p["max_hold_bars"] = int(max(6, p.get("max_hold_bars", 12)
                                     * self.rng.uniform(0.8, 1.4)))
        return p

    def _candidates(self, n: int) -> List[Strategy]:
        seeds = [s.params for s in self.bank.active()] or [default_params()]
        seeds += TEMPLATES
        out: List[Strategy] = []
        for i in range(n):
            base = self.rng.choice(seeds)
            params = self._mutate(base)
            kind = self.rng.choice(KINDS)
            regime = self.rng.choice(REGIMES)
            out.append(Strategy.new(
                name=f"کشف #{i+1} ({kind}/{regime})",
                kind=kind, regime=regime, params=params,
                source="researcher", status="paper"))
        return out

    # ---------- پس‌تست ----------
    def _backtest(self, candles: List[Candle], strategy: Strategy) -> tuple[float, float, int, int, float, float]:
        """خروجی: (امید R، profit factor، تعداد معاملات، بردها، سود، ضرر)."""
        if len(candles) < 80:
            return 0.0, 0.0, 0, 0, 0.0, 0.0
        rules = RuleConfig(**strategy.params)
        rb = RuleBook(self.cfg, rules)
        r_sum = 0.0
        gains = losses = 0.0
        trades = wins = 0
        warmup = rules.ema_slow + rules.slope_lookback + 5
        max_hold = rules.max_hold_bars
        for i in range(warmup, len(candles) - 2):
            window = candles[: i + 1]
            price = candles[i].close
            prop = rb.evaluate(window, price, self.cfg.symbol,
                               self.cfg.balance, 0, 0, 0)
            if prop is None:
                continue
            stop_dist = abs(prop.entry - prop.stop)
            if stop_dist <= 0:
                continue
            is_buy = prop.side.value == "BUY"
            exit_price = None
            for j in range(i + 1, min(len(candles), i + 1 + max_hold)):
                c = candles[j]
                if is_buy:
                    if c.low <= prop.stop:
                        exit_price = prop.stop
                        break
                    if c.high >= prop.target:
                        exit_price = prop.target
                        break
                else:
                    if c.high >= prop.stop:
                        exit_price = prop.stop
                        break
                    if c.low <= prop.target:
                        exit_price = prop.target
                        break
            if exit_price is None:
                exit_price = candles[min(len(candles) - 1, i + max_hold)].close
            pnl = (exit_price - prop.entry) if is_buy else (prop.entry - exit_price)
            r_mult = pnl / stop_dist
            r_sum += r_mult
            trades += 1
            if pnl > 0:
                wins += 1
                gains += pnl
            else:
                losses += -pnl
        pf = (gains / losses) if losses > 0 else (float("inf") if gains > 0 else 0.0)
        exp = r_sum / trades if trades else 0.0
        return exp, pf, trades, wins, gains, losses

    # ---------- ترویج ----------
    def _promote(self, strategy: Strategy, exp: float, pf: float,
                 trades: int, wins: int, gains: float, losses: float) -> bool:
        cfg = self.cfg
        if exp < cfg.promote_min_expectancy:
            return False
        if pf < cfg.promote_min_profit_factor:
            return False
        if trades < cfg.promote_min_trades:
            return False
        strategy.status = "active"
        # بذر آمار از پس‌تست تا انتخاب/رتبه‌بندی بلافاصله معنادار باشد
        strategy.stats.wins = wins
        strategy.stats.losses = max(0, trades - wins)
        strategy.stats.r_sum = exp * trades
        strategy.stats.pnl = gains - losses
        self.bank.add(strategy)
        self.journal.append("promoted", {
            "id": strategy.id, "name": strategy.name,
            "regime": strategy.regime, "expectancy": round(exp, 3),
            "profit_factor": round(pf, 2), "trades": trades})
        return True

    # ---------- یک دور پژوهش ----------
    def research_once(self) -> dict:
        candles = self.feed.candles(self.cfg.symbol, self.cfg.interval,
                                    self.cfg.klines)
        if len(candles) < 80:
            return {"candidates": 0, "promoted": 0, "reason": "low_data"}
        candidates = self._candidates(self.cfg.research_candidates)
        promoted = 0
        for s in candidates:
            exp, pf, trades, wins, gains, losses = self._backtest(candles, s)
            if self._promote(s, exp, pf, trades, wins, gains, losses):
                promoted += 1
        self.journal.append("research_done", {
            "candidates": len(candidates), "promoted": promoted,
            "at": time.strftime("%Y-%m-%d %H:%M:%S")})
        return {"candidates": len(candidates), "promoted": promoted}

    # ---------- چرخه ----------
    def step(self) -> None:
        self.spool.heartbeat(CORE)
        try:
            self.research_once()
        except Exception as exc:
            self.journal.append("research_error", {"error": repr(exc)})

    def run_forever(self, cycles: int = 0) -> None:
        n = 0
        while True:
            self.step()
            n += 1
            if cycles and n >= cycles:
                return
            # در طول انتظار (مثلاً روزانه) ضربان را زنده نگه می‌داریم
            # تا سرپرست فکر نکند هسته مرده است.
            wait = max(10.0, self.cfg.research_interval)
            slept = 0.0
            while slept < wait:
                self.spool.heartbeat(CORE)
                time.sleep(min(5.0, wait - slept))
                slept += 5.0


if __name__ == "__main__":
    _cfg = LiveConfig.from_env()
    Researcher(_cfg).run_forever(_cfg.cycles)