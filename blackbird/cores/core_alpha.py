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

import hashlib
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


def constitution_fingerprint(rules: ConstitutionEngine) -> str:
    """Bind a proposal to both the Constitution file and its effective parameters."""
    raw = Path(rules.source).read_bytes()
    params = json.dumps(rules.params, sort_keys=True, separators=(",", ":"),
                        ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw + b"\\0" + params).hexdigest()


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
        self.tracker.reconcile()
        self.plugins = PluginRegistry(self.cfg)
        register_defaults(self.plugins)
        self.last: Optional[dict] = None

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
        data = self.feed.market(self.cfg.symbol)
        candles = self.feed.candles(self.cfg.symbol, self.cfg.interval,
                                    self.cfg.klines)
        mark = data.price
        from ..live.trader_api import _intent_lock
        with _intent_lock(Path(self.cfg.var_dir)):
            self.store.state = self.store._load()
            reload_broker = getattr(self.broker, "_load", None)
            if callable(reload_broker):
                reload_broker()
            if not self.tracker.reconcile():
                return None
            return self._prepare_locked(data, candles, mark)

    def _prepare_locked(self, data, candles, mark: float) -> Optional[dict]:
        market_ts = float(getattr(data, "timestamp", getattr(data, "ts", 0.0)) or 0.0)
        if market_ts <= 0 or market_ts > time.time() + 5.0 or time.time() - market_ts > 180.0:
            self.journal.append("stale_market_snapshot", {"symbol": self.cfg.symbol})
            return None
        self.store.roll_day()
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

        # قانون اساسی باید معتبر باشد؛ در غیر این صورت هیچ ورودی جدیدی مجاز نیست.
        if not self._reload_rules():
            self.journal.append("constitution_error", {
                "error": self.rules_error, "source": str(constitution_path())})
            self.store.save()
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
            try:
                rules = self._rules_for_strategy(strategy)
            except (ConstitutionError, OSError, ValueError) as exc:
                self.rules_error = str(exc)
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
            self.journal.append("constitution_error", {
                "error": self.rules_error or "قانون اساسی بارگذاری نشد",
                "source": str(constitution_path())})
            self.store.save()
            return None
        evaluation_ts = time.time()
        trades_today = self.store.state.trades_today
        last_trade_ts = self.store.state.last_trade_ts
        proposal = rules.evaluate(
            candles, mark, self.cfg.symbol, equity,
            trades_today, last_trade_ts, evaluation_ts)
        compliance = rules.compliance() if callable(getattr(rules, "compliance", None)) else {}
        blocked = compliance.get("blocked", {}) if isinstance(compliance, dict) else {}
        reason_counts = {
            key: int(value) for key, value in blocked.items()
            if key not in ("evaluated", "proposals", "no_signal") and int(value) > 0
        } if isinstance(blocked, dict) else {}
        dominant_rejection = (max(reason_counts, key=reason_counts.get)
                              if reason_counts else ("no_signal" if proposal is None else None))
        self.journal.append("signal_evaluation", {
            "ts": evaluation_ts, "symbol": self.cfg.symbol,
            "timeframe": self.cfg.interval, "strategy": strategy.id if strategy else None,
            "market_ts": market_ts, "price": mark, "equity": equity,
            "trades_today": trades_today, "last_trade_ts": last_trade_ts,
            "proposal_generated": proposal is not None,
            "dominant_rejection": dominant_rejection,
            "blocked": blocked,
            "hit_rate_pct": compliance.get("hit_rate_pct") if isinstance(compliance, dict) else None,
            "cost_round_trip_market_pct": compliance.get("cost_round_trip_market_pct") if isinstance(compliance, dict) else None,
            "cost_round_trip_maker_pct": compliance.get("cost_round_trip_maker_pct") if isinstance(compliance, dict) else None,
        })
        if proposal is None:
            self.journal.append("no_trade", {
                "price": mark, "feed": self.feed.active,
                "trades_today": trades_today,
                "reason": dominant_rejection,
                "blocked": blocked})
            return None

        risk_overlay = self._risk_overlay(mark)
        pid = self.spool.put("proposals", {
            "scout": proposal.scout, "side": proposal.side.value,
            "symbol": proposal.symbol, "entry": proposal.entry,
            "stop": proposal.stop, "target": proposal.target,
            "rationale": proposal.rationale,
            "confidence": proposal.confidence, "equity": equity,
            "feed": self.feed.active, "strategy": strategy.id if strategy else None,
            "constitution_version": rules.constitution_version,
            "constitution_fingerprint": constitution_fingerprint(rules),
            "risk_overlay": risk_overlay})
        self.journal.append("proposal", {
            "id": pid, "side": proposal.side.value,
            "confidence": proposal.confidence,
            "strategy": strategy.id if strategy else None})
        self.last = {"id": pid, "proposal": proposal, "equity": equity,
                     "mark": mark, "market_ts": market_ts,
                     "strategy": strategy, "rules": rules,
                     "risk_overlay": risk_overlay}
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
        if decision.get("approved") is not True:
            self.journal.append("rejected", {"id": pid, "reason": decision.get("reason")})
            return None
        if verdict.get("allow") is not True:
            self.journal.append("veto", {"id": pid, "reason": verdict.get("reason")})
            return None
        checks = verdict.get("checks")
        if not isinstance(checks, dict) or not checks or any(
                not isinstance(item, dict) or item.get("ok") is not True
                for item in checks.values()):
            self.journal.append("veto", {"id": pid, "reason": "missing or failed Gamma checks"})
            return None

        prop = self.last["proposal"] if self.last and self.last["id"] == pid else None
        if prop is None:
            return None
        now = time.time()
        decision_ts = float(decision.get("ts") or 0.0)
        if decision_ts <= 0 or decision_ts > now + 5.0 or now - decision_ts > 2.0:
            self.journal.append("entry_aborted", {"id": pid, "reason": "jev_latency"})
            return None
        verdict_ts = float(verdict.get("ts") or 0.0)
        if verdict_ts <= 0 or verdict_ts > now + 5.0 or now - verdict_ts > 180.0:
            self.journal.append("entry_aborted", {"id": pid, "reason": "stale_gamma_verdict"})
            return None

        from ..live.trader_api import _intent_lock
        with _intent_lock(Path(self.cfg.var_dir)):
            now = time.time()
            if (now - decision_ts > 2.0 or now - verdict_ts > 180.0):
                self.journal.append("entry_aborted", {"id": pid, "reason": "approval_stale_after_lock"})
                return None
            self.store.state = self.store._load()
            self.broker._load()
            if not self.tracker.reconcile():
                return None
            market_ts = float(self.last.get("market_ts") or 0.0)
            if market_ts <= 0 or market_ts > now + 5.0 or now - market_ts > 180.0:
                self.journal.append("entry_aborted", {"id": pid, "reason": "market_snapshot_stale"})
                return None
            if self.spool.get("orders", pid) is not None:
                self.journal.append("duplicate_execution", {"id": pid})
                return None
            if self.store.state.halted or self.spool.halt_reason():
                return None
            if self.store._open is not None or abs(float(self.broker.qty)) > 1e-12:
                self.journal.append("entry_aborted", {"id": pid, "reason": "position_already_open"})
                return None

            proposal_data = self.spool.get("proposals", pid)
            if not isinstance(proposal_data, dict):
                self.journal.append("entry_aborted", {"id": pid, "reason": "proposal_missing"})
                return None
            proposal_ts = float(proposal_data.get("ts") or 0.0)
            if proposal_ts <= 0 or proposal_ts > now + 5.0 or now - proposal_ts > 180.0:
                self.journal.append("entry_aborted", {"id": pid, "reason": "proposal_stale"})
                return None

            strategy = self.last.get("strategy")
            try:
                if strategy:
                    strategy = StrategyBank(self.cfg).get(strategy.id)
                    if strategy is None:
                        return None
                    rules = self._rules_for_strategy(strategy)
                else:
                    rules = load_constitution_engine()
            except Exception as exc:
                self.journal.append("constitution_error", {"id": pid, "error": type(exc).__name__})
                return None
            if (proposal_data.get("strategy") != (strategy.id if strategy else None)
                    or proposal_data.get("symbol") != prop.symbol
                    or proposal_data.get("side") != prop.side.value
                    or abs(float(proposal_data.get("entry") or 0.0) - float(prop.entry)) > 1e-9
                    or abs(float(proposal_data.get("stop") or 0.0) - float(prop.stop)) > 1e-9
                    or abs(float(proposal_data.get("target") or 0.0) - float(prop.target or 0.0)) > 1e-9):
                self.journal.append("entry_aborted", {"id": pid, "reason": "proposal_payload_mismatch"})
                return None
            if (proposal_data.get("constitution_version") != rules.constitution_version
                    or proposal_data.get("constitution_fingerprint") != constitution_fingerprint(rules)):
                self.journal.append("entry_aborted", {"id": pid, "reason": "constitution_changed"})
                return None

            overlay = float(proposal_data.get("risk_overlay", 0.0))
            risk_mult = float(decision.get("risk_multiplier", -1.0))
            if not (0.0 < overlay <= 1.0 and 0.0 <= risk_mult <= 1.0):
                self.journal.append("entry_aborted", {"id": pid, "reason": "invalid_risk_multiplier"})
                return None
            mult = min(risk_mult, overlay)
            mark = float(self.last["mark"])
            if abs(mark - float(prop.entry)) / max(1e-12, float(prop.entry)) > float(rules.params["slip_buffer"]):
                self.journal.append("entry_aborted", {"id": pid, "reason": "entry_slippage"})
                return None

            equity = float(self.broker.equity(mark))
            self.store.mark(equity)
            from ..live.inspector import IndependentInspector
            audit = IndependentInspector(self.cfg).inspect(mark)
            if not audit.get("ok"):
                reason = "Independent Inspector blocked entry"
                self.store.halt(reason)
                self.spool.set_halt(reason)
                self.journal.append("inspector_veto", {
                    "id": pid, "reasons": audit.get("reasons", [])})
                return None
            guard_account = Account(
                equity=equity,
                start_of_day_equity=float(self.store.state.start_of_day_equity),
                peak_equity=float(self.store.state.peak_equity),
                daily_loss_limit=float(rules.params["daily_loss_limit"]),
                total_loss_limit=float(rules.params["total_loss_limit"]),
                halted=bool(self.store.state.halted),
            )
            kill = KillSwitch(guard_account)
            kill.update_equity(equity)
            if kill.active:
                reason = "Core execution guard: daily loss or drawdown limit"
                self.store.halt(reason)
                self.spool.set_halt(reason)
                return None
            if self.store.state.trades_today >= int(rules.params["max_trades_day"]):
                self.journal.append("entry_aborted", {"id": pid, "reason": "daily_trade_cap"})
                return None
            last_trade_ts = float(self.store.state.last_trade_ts or 0.0)
            if last_trade_ts and now - last_trade_ts < float(rules.params["cooldown_sec"]):
                self.journal.append("entry_aborted", {"id": pid, "reason": "cooldown"})
                return None

            qty = float(rules.size(prop, equity, mult))
            if qty <= 0:
                self.journal.append("no_size", {"id": pid, "mult": mult, "overlay": overlay})
                return None
            order = Order(symbol=prop.symbol, side=prop.side, quantity=qty,
                          price=prop.entry, maker=True)
            fees_before = getattr(self.broker, "fees", None)
            try:
                order = self.broker.submit(order)
            except LiveError as exc:
                self.journal.append("broker_error", {"id": pid, "error": str(exc)})
                return None
            fees_after = getattr(self.broker, "fees", None)
            entry_fee = (float(fees_after) - float(fees_before)
                         if fees_before is not None and fees_after is not None else None)
            self.store.note_trade_opened(now)
            self.tracker.register(prop, order, pid,
                                  strategy.id if strategy else None,
                                  entry_fee=entry_fee, proposal_id=pid)
            self.store.mark(self.broker.equity(mark))
            self.store.save()
            self.spool.put("orders", {
                "id": pid, "proposal_id": pid, "symbol": order.symbol,
                "side": order.side.value, "qty": order.quantity,
                "price": order.price, "filled": order.filled,
                "broker": self.broker.name})
            self.journal.append("order", {
                "id": pid, "qty": order.quantity, "price": order.price,
                "broker": self.broker.name, "risk_mult": mult,
                "overlay": overlay, "strategy": strategy.id if strategy else None})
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
        }


if __name__ == "__main__":
    _cfg = LiveConfig.from_env()
    CoreAlpha(_cfg).run_forever(_cfg.cycles)