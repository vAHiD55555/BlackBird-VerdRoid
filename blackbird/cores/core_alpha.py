"""هستهٔ آلفا — بدن: فید، قاعده، اجرا، ثبت سفارش.

تنها هسته‌ای که به بروکر دست می‌زند. بدون تأیید هستهٔ بتا (تصمیم) و
هستهٔ گاما (وتوی دلفین) هیچ سفارشی ثبت نمی‌کند (fail-closed).

بهبودهای v16:
  - نردبان trailing (beAtR → lockAtR → trailAtr)
  - پلاگین risk-overlay (vol-brake)
  - JEV latency budget (اگر تأخیر بیش از بودجه → لغو ورود)
  - کد واحد لونگ/شورت
"""

from __future__ import annotations

import time
from typing import Optional

from ..core.killswitch import KillSwitch
from ..live.bank import StrategyBank
from ..live.brokers import make_broker
from ..live.brokers.forex_paper import forex_cost_gate
from ..live.config import LiveConfig
from ..live.feeds import AutoFeed
from ..live.http import LiveError
from ..live.instruments import is_forex_major, split_forex_symbol
from ..live.journal import DiskJournal
from ..live.plugins import PluginRegistry, register_defaults
from ..live.rulebook import RuleBook, RuleConfig
from ..live.sessions import session_for_symbol
from ..live.spool import Spool
from ..live.state import Store
from ..live.tracker import Tracker
from ..monitor import LOAD_MONITOR
from ..models import Account, Order, Proposal, Side

CORE = "alpha"


class CoreAlpha:
    name = CORE

    def __init__(self, cfg: Optional[LiveConfig] = None) -> None:
        self.cfg = cfg or LiveConfig.from_env()
        self.cfg.ensure_dirs()
        self.feed = AutoFeed(self.cfg.feed, getattr(self.cfg, "frankfurter_base_url", "https://api.frankfurter.dev/v1"))
        self.broker = make_broker(self.cfg, self.cfg.var_dir / "broker_paper.json")
        self.store = Store(self.cfg)
        self.spool = Spool(self.cfg)
        self.journal = DiskJournal(self.cfg, CORE)
        self.rules = RuleBook(self.cfg)
        self.bank = StrategyBank(self.cfg)
        self.tracker = Tracker(self.cfg, self.store, self.broker,
                               self.rules.rules.max_hold_bars)
        self.plugins = PluginRegistry(self.cfg)
        register_defaults(self.plugins)
        self.last: Optional[dict] = None

    # ---------- ابزار ----------
    def _account(self, equity: float) -> Account:
        st = self.store.state
        return Account(equity=equity,
                       start_of_day_equity=st.start_of_day_equity,
                       peak_equity=st.peak_equity,
                       daily_loss_limit=self.cfg.daily_loss_limit,
                       total_loss_limit=self.cfg.total_loss_limit)

    def _guard(self, equity: float) -> Optional[str]:
        """KillSwitch + توقف اسپول. خروجی: دلیل توقف یا None."""
        ks = KillSwitch(self._account(equity))
        ks.update_equity(equity)
        if ks.active:
            reason = (f"daily_loss={self.store.state.daily_loss():.2%} "
                      f"drawdown={self.store.state.total_drawdown():.2%}")
            self.store.halt(reason)
            self.spool.set_halt(reason)
            return reason
        return None

    def _risk_overlay(self, mark: float) -> float:
        """پلاگین‌ها ضریب ریسک پیشنهادی می‌دهند؛ MIN گرفته می‌شود."""
        return self.plugins.risk_multiplier(self.cfg.symbol, mark)

    # ---------- گام ۱: مشاهده + پیشنهاد ----------
    def prepare(self) -> Optional[dict]:
        self.store.roll_day()
        # Forex paper line is off by default behind an explicit feature flag.
        # Public quotes only; no live broker, credentials, bypass or real orders.
        if self.cfg.market == "forex":
            if not bool(getattr(self.cfg, "forex_enabled", False)):
                self.journal.append("feed_blocked", {
                    "market": "forex", "reason": "forex_feature_disabled"})
                return None
            if not is_forex_major(self.cfg.symbol):
                self.journal.append("feed_blocked", {
                    "market": "forex", "symbol": self.cfg.symbol,
                    "reason": "unsupported_forex_pair"})
                return None
        data = self.feed.market(self.cfg.symbol)

        # Forex entries require a fresh, source-attributed Bid/Ask quote.
        # Never let the daily Frankfurter reference rate or synthetic data
        # reach the strategy/execution path.
        fx_spread_bps: Optional[float] = None
        if self.cfg.market == "forex":
            quote = getattr(self.feed, "last_quote", None) or {}
            if self.feed.active_quality != "live_quote" or not quote:
                self.journal.append("feed_blocked", {
                    "market": "forex", "feed": self.feed.active,
                    "quality": self.feed.active_quality,
                    "reason": "fresh_bid_ask_quote_required"})
                return None
            spread_bps = float(quote.get("spread_bps", 0.0))
            if not (0.0 < spread_bps <= 100.0):
                self.journal.append("feed_blocked", {
                    "market": "forex", "feed": self.feed.active,
                    "reason": "invalid_quote_spread", "spread_bps": spread_bps})
                return None
            # The paper broker charges half the observed spread on entry
            # and half on exit, rather than a guessed fixed spread.
            self.broker.spread_bps = spread_bps
            fx_spread_bps = spread_bps
            self.journal.append("fx_quote", {
                "symbol": self.cfg.symbol, "bid": quote.get("bid"),
                "ask": quote.get("ask"), "mid": quote.get("mid"),
                "spread_bps": spread_bps, "source": quote.get("source"),
                "timestamp": quote.get("timestamp"),
                "age_seconds": quote.get("age_seconds"),
                "commission_model": getattr(self.cfg, "forex_commission_model", "")})

        candles = self.feed.candles(self.cfg.symbol, self.cfg.interval,
                                    self.cfg.klines)
        mark = data.price
        equity = self.broker.equity(mark)
        self.store.mark(equity)

        # مدیریت پوزیشن باز (خروج) پیش از هر ورودی جدید
        if self.store._open:
            opened_strategy = self.store._open.get("strategy")
            halted_now = self._guard(equity) is not None
            closed = self.tracker.check(
                candles[-1] if candles else None, mark, halted=halted_now)
            if closed is not None:
                self.store.mark(self.broker.equity(mark))
                if opened_strategy:
                    self.bank.record_result(opened_strategy, closed.r_multiple,
                                            closed.pnl)
                self.spool.put("outcomes", {
                    "scout": "rulebook", "correct": closed.pnl > 0,
                    "pnl": closed.pnl, "r": closed.r_multiple,
                    "reason": closed.reason, "strategy": opened_strategy})
                self.journal.append("closed", {
                    "id": closed.id, "reason": closed.reason,
                    "pnl": closed.pnl, "r": closed.r_multiple,
                    "strategy": opened_strategy})

        halted = self._guard(equity)
        if halted:
            self.journal.append("halt", {"reason": halted})
            self.store.save()
            return None
        if self.store._open:
            self.journal.append("position_open", {
                "symbol": self.cfg.symbol, "bars": self.store._open.get("bars")})
            self.store.save()
            return None
        reason = self.spool.halt_reason()
        if reason:
            self.journal.append("halt", {"reason": reason, "source": "spool"})
            return None
        if self.store.state.halted:
            return None

        # گارد سشن بازار: ورود جدید در بازار بسته ممنوع؛ مدیریت خروج
        # (بالای همین متد) بدون قید سشن اجرا شده است.
        if getattr(self.cfg, "respect_market_session", True):
            sess = session_for_symbol(self.cfg.symbol)
            if not sess.get("open", True):
                self.journal.append("session_closed", {
                    "symbol": self.cfg.symbol, "market": sess.get("market"),
                    "session": sess.get("session"),
                    "next_open_utc": sess.get("next_open_utc")})
                self.store.save()
                return None

        self.store.save()
        # انتخاب ابزار از بانک براساس رژیم بازار
        strategy = self.bank.select(data.trend)
        if strategy is not None:
            rules = RuleBook(self.cfg, RuleConfig.from_strategy(strategy))
            strategy.mark_used()
        else:
            rules = self.rules
            strategy = None
        if self.cfg.market == "forex" and fx_spread_bps is not None:
            # Replace crypto fee fractions with observed spread + configured
            # USD-per-standard-lot commission for the Forex edge/ATR filters.
            _base, quote_c = split_forex_symbol(self.cfg.symbol) or ("", "")
            notional_1lot = 100_000.0 * mark if quote_c == "USD" else 100_000.0
            commission = max(0.0, float(getattr(self.cfg, "forex_commission_usd_per_lot", 0.0)))
            rules.cost_override = (fx_spread_bps / 10000.0) + (
                2.0 * commission / max(1e-9, notional_1lot))
        proposal = rules.evaluate(
            candles, mark, self.cfg.symbol, equity,
            self.store.state.trades_today, self.store.state.last_trade_ts,
            time.time())
        if proposal is None:
            self.journal.append("no_trade", {
                "price": mark, "feed": self.feed.active,
                "trades_today": self.store.state.trades_today})
            return None

        # Forex cost gate: expected profit must exceed observed spread plus
        # the configured USD-per-lot commission (entry and exit).
        if self.cfg.market == "forex" and fx_spread_bps is not None:
            qty_est = rules.size(proposal, equity, 1.0)
            gate = forex_cost_gate(
                proposal.symbol, proposal.entry, proposal.target, qty_est,
                fx_spread_bps,
                float(getattr(self.cfg, "forex_commission_usd_per_lot", 0.0)))
            self.journal.append("fx_cost_gate", gate)
            if not gate["allowed"]:
                self.journal.append("cost_gate_blocked", gate)
                return None

        pid = self.spool.put("proposals", {
            "scout": proposal.scout, "side": proposal.side.value,
            "symbol": proposal.symbol, "entry": proposal.entry,
            "stop": proposal.stop, "target": proposal.target,
            "rationale": proposal.rationale,
            "confidence": proposal.confidence, "equity": equity,
            "feed": self.feed.active, "strategy": strategy.id if strategy else None})
        self.journal.append("proposal", {
            "id": pid, "side": proposal.side.value,
            "confidence": proposal.confidence,
            "strategy": strategy.id if strategy else None})
        self.last = {"id": pid, "proposal": proposal, "equity": equity,
                     "mark": mark, "strategy": strategy}
        return self.last

    # ---------- گام ۲: اجرا (پس از تأیید بتا و گاما) ----------
    def execute(self, pid: str) -> Optional[dict]:
        decision = self.spool.wait("decisions", pid, self.cfg.verdict_timeout)
        verdict = self.spool.wait("verdicts", pid, self.cfg.verdict_timeout)
        if decision is None or verdict is None:
            self.journal.append("no_response", {"id": pid,
                                                "decision": decision is not None,
                                                "verdict": verdict is not None})
            return None
        if not decision.get("approved"):
            self.journal.append("rejected", {"id": pid,
                                             "reason": decision.get("reason")})
            return None
        if not verdict.get("allow"):
            self.journal.append("veto", {"id": pid,
                                         "reason": verdict.get("reason")})
            return None

        prop = self.last["proposal"] if self.last and self.last["id"] == pid \
            else None
        if prop is None:
            return None

        # JEV latency budget: اگر تأخیر بیش از بودجه → لغو
        latency_budget = 2000  # paper: بودجهٔ ۲ ثانیه‌ای برای تأخیر حلقهٔ محلی
        decision_ts = decision.get("ts", 0)
        if decision_ts and (time.time() - decision_ts) > latency_budget / 1000.0:
            self.journal.append("entry_aborted", {
                "id": pid, "reason": "jev_latency",
                "latency_ms": (time.time() - decision_ts) * 1000,
                "budget_ms": latency_budget})
            return None

        mult = float(decision.get("risk_multiplier", 0.0))
        # پلاگین risk-overlay: ضریب را کاهش می‌دهد (هرگز افزایش)
        overlay = self._risk_overlay(self.last["mark"])
        mult = min(mult, overlay)
        qty = self.rules.size(prop, self.last["equity"], mult)
        if qty <= 0:
            self.journal.append("no_size", {"id": pid, "mult": mult,
                                            "overlay": overlay})
            return None

        order = Order(symbol=prop.symbol, side=prop.side, quantity=qty,
                      price=prop.entry, maker=True)
        try:
            order = self.broker.submit(order)
        except LiveError as exc:
            self.journal.append("broker_error", {"id": pid, "error": str(exc)})
            return None

        self.store.note_trade_opened(time.time())
        strat = self.last.get("strategy") if self.last else None
        self.tracker.register(prop, order, pid,
                              strat.id if strat else None)
        self.store.mark(self.broker.equity(self.last["mark"]))
        self.store.save()
        self.spool.put("orders", {
            "symbol": order.symbol, "side": order.side.value,
            "qty": order.quantity, "price": order.price,
            "filled": order.filled, "broker": self.broker.name})
        self.journal.append("order", {
            "id": pid, "qty": order.quantity, "price": order.price,
            "broker": self.broker.name, "risk_mult": mult,
            "overlay": overlay,
            "strategy": strat.id if strat else None})
        return {"id": pid, "qty": order.quantity, "price": order.price}

    # ---------- چرخه ----------
    def step(self) -> Optional[dict]:
        LOAD_MONITOR.heartbeat("alpha")
        LOAD_MONITOR.cycle_start("alpha")
        work_done = 0
        errors = 0
        try:
            self.spool.heartbeat(CORE)
            self.plugins.on_tick(self.cfg.symbol, self.feed.ticker(self.cfg.symbol))
            prep = self.prepare()
            if not prep:
                return None
            self.execute(prep["id"])
            work_done = 1
        except Exception as exc:
            errors = 1
            self.journal.append("error", {"error": repr(exc)})
        finally:
            LOAD_MONITOR.cycle_end("alpha", work_done, errors)
        return None

    def run_forever(self, cycles: int = 0) -> None:
        n = 0
        while True:
            try:
                self.step()
            except LiveError as exc:
                self.journal.append("feed_error", {"error": str(exc)})
            except Exception as exc:
                self.journal.append("error", {"error": repr(exc)})
            n += 1
            self.store.state.cycles = n
            if cycles and n >= cycles:
                return
            time.sleep(max(0.5, self.cfg.poll))

    def snapshot(self) -> dict:
        return {
            "name": self.name,
            "cycles": self.store.state.cycles,
            "halted": self.store.state.halted,
            "trades_today": self.store.state.trades_today,
            "open_position": bool(self.store._open),
            "last": self.last,
        }


if __name__ == "__main__":
    _cfg = LiveConfig.from_env()
    CoreAlpha(_cfg).run_forever(_cfg.cycles)
