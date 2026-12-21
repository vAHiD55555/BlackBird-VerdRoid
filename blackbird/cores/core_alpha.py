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

import json
import os
import time
from pathlib import Path
from typing import Optional

from ..core.killswitch import KillSwitch
from ..live.bank import StrategyBank
from ..live.brokers import make_broker
from ..live.config import LiveConfig
from ..live.feeds import AutoFeed
from ..live.http import LiveError
from ..live.journal import DiskJournal
from ..live.plugins import PluginRegistry, register_defaults
from ..live.sessions import session_for_symbol
from ..live.spool import Spool
from ..live.state import Store
from ..live.tracker import Tracker
from ..monitor import LOAD_MONITOR
from ..models import Account, Order, Proposal, Side
from ..rules.engine import ConstitutionEngine
from ..rules.schema import ConstitutionError

CORE = "alpha"
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONSTITUTION_PATH = ROOT / "constitution" / "constitution.yaml"
CONSTITUTION_PATH = DEFAULT_CONSTITUTION_PATH
MAX_HOLD_BARS = 12  # خروج زمانی A3.c1 هنوز در قانون اساسی نیست؛ رفتار قبلی tracker حفظ می‌شود


def constitution_path() -> Path:
    override = (os.environ.get("BLACKBIRD_CONSTITUTION_PATH") or "").strip()
    return Path(override) if override else Path(CONSTITUTION_PATH)


def _state_overrides(path: Path) -> dict:
    state_path = path.parent / "state.json"
    if not state_path.exists():
        return {}
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ConstitutionError(f"وضعیت قانون اساسی نامعتبر است ({state_path}): {exc}") from exc
    if not isinstance(raw, dict):
        raise ConstitutionError(f"وضعیت قانون اساسی باید نگاشت باشد ({state_path})")
    overrides = raw.get("overrides") or {}
    if not isinstance(overrides, dict):
        raise ConstitutionError(f"بازنویسی‌های قانون اساسی باید نگاشت باشند ({state_path})")
    return dict(overrides)


def load_constitution_engine(path: Optional[Path] = None,
                             overrides: Optional[dict] = None) -> ConstitutionEngine:
    """ساخت موتور از قانون اساسی؛ در نبود یا نقص قانون، خطای صریح می‌دهد."""
    target = Path(path) if path is not None else constitution_path()
    if not target.is_file():
        raise ConstitutionError(f"قانون اساسی پیدا نشد: {target}")
    merged = _state_overrides(target)
    if overrides:
        merged.update(overrides)
    return ConstitutionEngine.from_constitution(str(target), merged)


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
        self.rules: Optional[ConstitutionEngine] = None
        self.rules_error: str = ""
        self._reload_rules()
        self.bank = StrategyBank(self.cfg)
        self.tracker = Tracker(self.cfg, self.store, self.broker, MAX_HOLD_BARS)
        self.plugins = PluginRegistry(self.cfg)
        register_defaults(self.plugins)
        self.last: Optional[dict] = None
        self._last_rejection: str = ""

    # ---------- قانون اساسی ----------
    def _reload_rules(self) -> bool:
        """بارگذاری مجدد قانون اساسی؛ هیچ fallback به RuleBook قدیمی وجود ندارد."""
        try:
            self.rules = load_constitution_engine()
            self.rules_error = ""
            return True
        except (ConstitutionError, OSError, ValueError) as exc:
            self.rules = None
            self.rules_error = str(exc)
            return False

    def _rules_for_strategy(self, strategy) -> ConstitutionEngine:
        if self.rules is None:
            raise ConstitutionError(self.rules_error or "قانون اساسی بارگذاری نشد")
        overrides = {}
        for key, value in (getattr(strategy, "params", None) or {}).items():
            if key in self.rules.params:
                overrides[key] = value
        return load_constitution_engine(overrides=overrides)

    # ---------- ابزار ----------
    def _account(self, equity: float) -> Account:
        st = self.store.state
        params = self.rules.params if self.rules is not None else {}
        daily_limit = float(params.get("daily_loss_limit", self.cfg.daily_loss_limit))
        total_limit = float(params.get("total_loss_limit", self.cfg.total_loss_limit))
        return Account(equity=equity,
                       start_of_day_equity=st.start_of_day_equity,
                       peak_equity=st.peak_equity,
                       daily_loss_limit=daily_limit,
                       total_loss_limit=total_limit)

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
        data = self.feed.market(self.cfg.symbol)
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
                    "scout": "constitution", "correct": closed.pnl > 0,
                    "pnl": closed.pnl, "r": closed.r_multiple,
                    "reason": closed.reason, "strategy": opened_strategy})
                self.journal.append("closed", {
                    "id": closed.id, "reason": closed.reason,
                    "pnl": closed.pnl, "r": closed.r_multiple,
                    "strategy": opened_strategy})

        halted = self._guard(equity)
        if halted:
            self._last_rejection = "halted"
            self.journal.append("halt", {"reason": halted})
            self.store.save()
            return None
        if self.store._open:
            self._last_rejection = "position_open"
            self.journal.append("position_open", {
                "symbol": self.cfg.symbol, "bars": self.store._open.get("bars")})
            self.store.save()
            return None
        reason = self.spool.halt_reason()
        if reason:
            self._last_rejection = "spool_halt"
            self.journal.append("halt", {"reason": reason, "source": "spool"})
            return None
        if self.store.state.halted:
            self._last_rejection = "store_halted"
            return None

        # قانون اساسی باید معتبر باشد؛ در غیر این صورت هیچ ورودی جدیدی مجاز نیست.
        if not self._reload_rules():
            self._last_rejection = "constitution_error"
            self.journal.append("constitution_error", {
                "error": self.rules_error, "source": str(constitution_path())})
            self.store.save()
            return None

        # گارد سشن بازار: ورود جدید در بازار بسته ممنوع؛ مدیریت خروج
        # (بالای همین متد) بدون قید سشن اجرا شده است.
        if getattr(self.cfg, "respect_market_session", True):
            sess = session_for_symbol(self.cfg.symbol)
            if not sess.get("open", True):
                self._last_rejection = "session_closed"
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
            try:
                rules = self._rules_for_strategy(strategy)
            except (ConstitutionError, OSError, ValueError) as exc:
                self.rules_error = str(exc)
                self._last_rejection = "strategy_constitution_error"
                self.journal.append("constitution_error", {
                    "error": str(exc), "strategy": strategy.id,
                    "source": str(constitution_path())})
                self.store.save()
                return None
            strategy.mark_used()
        else:
            rules = self.rules
            strategy = None
        if rules is None:
            self._last_rejection = "no_rules"
            self.journal.append("constitution_error", {
                "error": self.rules_error or "قانون اساسی بارگذاری نشد",
                "source": str(constitution_path())})
            self.store.save()
            return None
        proposal = None
        _advisor_used = False
        try:
            from ..live import event_advisor as _ea
            if not _ea.advisor_enabled():
                self._last_rejection = "advisor_disabled"
            elif _ea.router_disabled():
                self._last_rejection = "router_disabled"
            if _ea.advisor_enabled() and not _ea.router_disabled():
                ev = _ea.detect_event_at(
                    candles, len(candles) - 1, symbol=self.cfg.symbol,
                    timeframe=str(self.cfg.interval))
                if ev is None:
                    self._last_rejection = "no_event"
                if ev is not None:
                    rec = _ea.advise_event(
                        ev, candles, cfg=self.cfg, equity=equity, write_log=True,
                        log_path=_ea.live_log_path())
                    if rec.get("accepted") and rec.get("decision") in ("BUY", "SELL"):
                        locked = rec.get("locked") or {}
                        side = (Side.BUY if rec["decision"] == "BUY"
                                else Side.SELL)
                        proposal = Proposal(
                            scout="model-advisor", side=side,
                            symbol=self.cfg.symbol,
                            entry=float(locked.get("entry", mark)),
                            stop=float(locked.get("stop", mark)),
                            target=float(locked.get("target", mark)),
                            rationale=str((rec.get("proposal") or {}).get(
                                "reason") or "model advisor event"),
                            confidence=0.6)
                        _advisor_used = True
                        self._last_rejection = ""
                    else:
                        self._last_rejection = str(rec.get("reason_code") or "advisor_rejected")
        except Exception as exc:  # fail-closed: fall through to rules
            self._last_rejection = "advisor_error"
            self.journal.append("advisor_error", {"error": str(exc)})
        if proposal is None and not _advisor_used:
            self._last_rejection = "rules_no_trade"
            proposal = rules.evaluate(
                candles, mark, self.cfg.symbol, equity,
                self.store.state.trades_today, self.store.state.last_trade_ts,
                time.time())
        if proposal is not None:
            self._last_rejection = ""
        if proposal is None:
            self._last_rejection = (self._last_rejection or "no_proposal")
            self.journal.append("no_trade", {
                "price": mark, "feed": self.feed.active,
                "trades_today": self.store.state.trades_today,
                "rejection": self._last_rejection})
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
                     "mark": mark, "strategy": strategy, "rules": rules}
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
        rules = self.last.get("rules")
        if rules is None:
            self.journal.append("constitution_error", {
                "id": pid, "error": "موتور قانون اساسی برای این پیشنهاد موجود نیست"})
            return None
        qty = rules.size(prop, self.last["equity"], mult)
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
            "rules_engine": "constitution",
            "rules_source": str(constitution_path()),
            "rules_version": (self.rules.constitution_version
                              if self.rules is not None else None),
            "rules_error": self.rules_error,
            "last_rejection": self._last_rejection,
        }


if __name__ == "__main__":
    _cfg = LiveConfig.from_env()
    CoreAlpha(_cfg).run_forever(_cfg.cycles)