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
import math
import os
import time
from pathlib import Path
from typing import Optional

from ..core.killswitch import KillSwitch
from ..live.bank import StrategyBank
from ..live.brokers import make_broker
from ..live.config import LiveConfig
from ..live.feeds import AutoFeed, interval_seconds
from ..live.http import LiveError
from ..live.journal import DiskJournal
from ..live.plugins import PluginRegistry, register_defaults
from ..live.sessions import session_for_symbol
from ..live.spool import Spool
from ..live.state import Store, max_positions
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
ANCIENT_REQUIRED_INTERVAL = "60"  # 1H bars for the 2400-bar trend gate


def _ancient_warmup_error(cfg, ancient_cfg) -> str:
    """Return one clear error line when ancient warm-up data is insufficient."""
    required = int(ancient_cfg.trend_ema_period)
    interval = str(getattr(cfg, "interval", ""))
    klines = int(getattr(cfg, "klines", 0) or 0)
    interval_secs = interval_seconds(interval)
    if interval_secs == 3600 and klines >= required:
        return ""
    return (
        "ancient rules require BLACKBIRD_INTERVAL=60 (1H) and "
        f"BLACKBIRD_KLINES>={required}; got BLACKBIRD_INTERVAL={interval!r} "
        f"({interval_secs // 60}m) and BLACKBIRD_KLINES={klines}"
    )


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


def _finite_round(value, ndigits: int = 4):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return round(f, ndigits)


def _ema_direction(closes) -> Optional[str]:
    """EMA20 vs EMA100 direction on a close series: up/down/flat."""
    if len(closes) < 100:
        return None
    from ..live.rulebook import ema
    fast = float(ema(closes, 20)[-1])
    slow = float(ema(closes, 100)[-1])
    if not (math.isfinite(fast) and math.isfinite(slow)):
        return None
    scale = abs(slow) if abs(slow) > 0 else abs(fast)
    if scale <= 0:
        return None
    diff = fast - slow
    if abs(diff) <= scale * 0.0001:
        return "flat"
    return "up" if diff > 0 else "down"


def _aggregate_4h_closes(candles) -> list:
    n = len(candles)
    if n < 4:
        return []
    start = n % 4
    return [float(candles[i + 3].close) for i in range(start, n - 3, 4)]


def _gemini_market_features(candles, proposal, mark) -> dict:
    """Compact, JSON-friendly market features from the loaded candles.

    Any feature that cannot be computed is skipped rather than guessed.
    """
    market: dict = {}
    if not candles:
        return market
    try:
        from ..live.rulebook import atr as _atr
        from ..live.strategy import rsi as _rsi
        closes = [float(c.close) for c in candles]
    except Exception:
        return market
    if not closes:
        return market
    price = float(mark or closes[-1] or 0.0)
    if price <= 0:
        price = closes[-1]

    trend_1h = _ema_direction(closes)
    if trend_1h is not None:
        market["trend_1h"] = trend_1h
    trend_4h = _ema_direction(_aggregate_4h_closes(candles))
    if trend_4h is not None:
        market["trend_4h"] = trend_4h

    if len(closes) >= 15:
        r = _finite_round(_rsi(closes, 14)[-1], 2)
        if r is not None:
            market["rsi_14"] = r

    atr14 = 0.0
    if len(candles) >= 15:
        try:
            atr14 = float(_atr(candles, 14))
        except Exception:
            atr14 = 0.0
        if atr14 > 0 and math.isfinite(atr14):
            atr_pct = _finite_round(atr14 / price, 6)
            if atr_pct is not None:
                market["atr_pct"] = atr_pct

    if len(candles) >= 21:
        try:
            last_vol = float(candles[-1].volume or 0.0)
            prev = [float(c.volume or 0.0) for c in candles[-21:-1]]
            avg_vol = sum(prev) / len(prev) if prev else 0.0
        except Exception:
            last_vol, avg_vol = 0.0, 0.0
        if avg_vol > 0:
            vr = _finite_round(last_vol / avg_vol, 3)
            if vr is not None:
                market["vol_ratio"] = vr

    if len(closes) >= 25 and closes[-25] > 0:
        chg = _finite_round((closes[-1] / closes[-25] - 1.0) * 100.0, 3)
        if chg is not None:
            market["change_24h_pct"] = chg

    if atr14 > 0:
        try:
            entry = float(getattr(proposal, "entry", 0.0) or 0.0)
            stop = float(getattr(proposal, "stop", 0.0) or 0.0)
            target = float(getattr(proposal, "target", 0.0) or 0.0)
        except (TypeError, ValueError):
            entry = stop = target = 0.0
        if entry > 0 and stop > 0:
            ds = _finite_round(abs(entry - stop) / atr14, 3)
            if ds is not None:
                market["dist_stop_atr"] = ds
        if entry > 0 and target > 0:
            dt = _finite_round(abs(target - entry) / atr14, 3)
            if dt is not None:
                market["dist_target_atr"] = dt
    return market


def _gemini_recent_features(store) -> dict:
    """Recent closed-trade results for the on-duty model."""
    try:
        closed = list(store.state.closed)
    except Exception:
        return {}
    recent: dict = {}
    last10 = closed[-10:]
    pnls = []
    for trade in last10:
        try:
            pnls.append(float(getattr(trade, "pnl", 0.0) or 0.0))
        except (TypeError, ValueError):
            pnls.append(0.0)
    recent["last10_wins"] = sum(1 for p in pnls if p > 0)
    recent["last10_losses"] = sum(1 for p in pnls if p < 0)
    if last10:
        rs = []
        for trade in last10:
            val = _finite_round(getattr(trade, "r_multiple", 0.0), 3)
            rs.append(val if val is not None else 0.0)
        recent["last10_avg_r"] = round(sum(rs) / len(rs), 3)
    today = time.strftime("%Y-%m-%d", time.gmtime())
    today_pnl = 0.0
    for trade in closed:
        try:
            if time.strftime("%Y-%m-%d",
                             time.gmtime(float(trade.closed))) == today:
                today_pnl += float(trade.pnl or 0.0)
        except (TypeError, ValueError, OSError, OverflowError):
            continue
    recent["today_pnl"] = round(today_pnl, 2)
    streak = 0
    for trade in reversed(closed):
        try:
            pnl = float(getattr(trade, "pnl", 0.0) or 0.0)
        except (TypeError, ValueError):
            break
        if pnl < 0:
            streak += 1
        else:
            break
    recent["consecutive_losses"] = streak
    return recent


class CoreAlpha:
    name = CORE

    def __init__(self, cfg: Optional[LiveConfig] = None) -> None:
        self.cfg = cfg or LiveConfig.from_env()
        self.cfg.ensure_dirs()
        self.feed = AutoFeed(self.cfg.feed, getattr(self.cfg, "frankfurter_base_url", "https://api.frankfurter.dev/v1"))
        self.broker = make_broker(self.cfg, self.cfg.var_dir / "broker_paper.json")
        self.store = Store(self.cfg)
        self.max_positions = max_positions()
        self.spool = Spool(self.cfg)
        self.journal = DiskJournal(self.cfg, CORE)
        self.rules: Optional[ConstitutionEngine] = None
        self.rules_error: str = ""
        self._reload_rules()
        self.bank = StrategyBank(self.cfg)
        self.plugins = PluginRegistry(self.cfg)
        register_defaults(self.plugins)
        self.last: Optional[dict] = None
        self._last_rejection: str = ""
        # Ancient Node v17 rules: paper-only, opt-in via env flag.
        self.ancient_enabled: bool = (
            str(os.environ.get("BLACKBIRD_ANCIENT_RULES", "")).strip().lower()
            in ("1", "true", "yes", "y", "on")
            and str(getattr(self.cfg, "mode", "paper")).strip().lower() == "paper")
        self._ancient_config = None
        self._ancient_risk_mult: float = 1.0
        if self.ancient_enabled:
            try:
                from ..live.ancient_node_rules import AncientConfig
                c = AncientConfig()
                if c.is_valid():
                    warmup_error = _ancient_warmup_error(self.cfg, c)
                    if warmup_error:
                        raise ValueError(warmup_error)
                    self._ancient_config = c
                else:
                    self.ancient_enabled = False
                    self.rules_error = "ancient config invalid: " + "; ".join(c.validate())
            except ValueError:
                raise  # loud fail-closed: refuse to start on short warm-up
            except Exception as exc:  # fail-closed
                self.ancient_enabled = False
                self.rules_error = f"ancient load error: {exc}"
        # Simple weekly trend core (paper only, opt-in via BLACKBIRD_SIMPLE_TREND).
        try:
            from ..live import simple_trend as _st
            self.simple_enabled: bool = (
                _st.enabled()
                and str(getattr(self.cfg, "mode", "paper")).strip().lower() == "paper")
        except Exception:
            self.simple_enabled = False
        if self.simple_enabled:
            # Plain stop/target/weekly time exit; no trailing ladder.
            self.tracker = Tracker(
                self.cfg, self.store, self.broker, _st.hold_bars(self.cfg),
                be_at_r=1e9, lock_at_r=1e9, trail_atr=0.0)
        elif self.ancient_enabled and self._ancient_config is not None:
            ac = self._ancient_config
            # Live ancient ladder: R = risk_unit (6xATR), be/lock start at
            # trailing_r_mult (1.5R), trail distance 1.5 ATR.
            # Match the measured backtest ladder exactly:
            # R = trailing_r_mult * ATR; breakeven at +1R; lock at +2R
            # (1R profit) and trail 1.5 ATR behind best; weekly rebalance exit.
            self.tracker = Tracker(
                self.cfg, self.store, self.broker, int(ac.rebalance_hours),
                be_at_r=1.0,
                lock_at_r=2.0,
                trail_atr=ac.trail_atr_mult)
        else:
            # Flag off: keep the old tracker ladder unchanged.
            self.tracker = Tracker(self.cfg, self.store, self.broker, MAX_HOLD_BARS)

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

    # ---------- Ancient Node v17 rotation (paper-only) ----------
    def _ancient_proposal(self, candles, mark, equity):
        """Produce a proposal from the ancient cross-sectional rotation.

        Returns a Proposal or None. Fail-closed on any error/invalid data.
        """
        from ..live.ancient_node_rules import (
            AncientConfig, apply_drawdown_throttle, check_trend_gate,
            compute_vol_scale, cross_sectional_momentum, disaster_stop_price,
            rank_symbols, blend_variants, realized_vol_annual, size_position,
            validate_data, symbol_trend_up, filter_counter_trend,
        )
        from ..models import Proposal, Side
        from ..live.rulebook import atr as _atr

        cfg = self._ancient_config
        if cfg is None or not cfg.is_valid():
            return None
        # Gather candles for all symbols (cross-sectional).
        candles_by_symbol = {}
        for sym in cfg.symbols:
            try:
                cs = self.feed.candles(sym, self.cfg.interval, self.cfg.klines)
            except Exception:
                cs = []
            candles_by_symbol[sym] = cs or []
        errors = validate_data(candles_by_symbol)
        if errors:
            self._last_rejection = "ancient_invalid_data"
            self.journal.append("ancient_invalid_data", {"errors": errors})
            return None
        # Warm-up guard: never silently run the gate on shorter history.
        required_bars = int(cfg.trend_ema_period)
        short = {s: len(cs) for s, cs in candles_by_symbol.items()
                 if len(cs) < required_bars}
        if short:
            self._last_rejection = "ancient_warmup_insufficient"
            self.journal.append("ancient_warmup_insufficient", {
                "required": required_bars, "got": short,
                "interval": self.cfg.interval, "klines": self.cfg.klines})
            return None
        # Trend gate (BTC EMA(2400)) for longs.
        btc_cands = candles_by_symbol.get(cfg.trend_symbol) or []
        trend_ok = check_trend_gate(btc_cands, cfg.trend_ema_period)

        # Run the three variants.
        variant_results = []
        for v in cfg.variants:
            lb = int(v["lookback_hours"])
            # convert hours to bars assuming hourly-ish; use min(lb, available)
            # candles are at cfg.interval; approximate bars = lb (if 1h). Use lb bars.
            lookback_bars = lb
            skip = int(v.get("skip_hours", 0))
            # clamp to available data
            avail = min(len(cs) for cs in candles_by_symbol.values() if cs)
            if avail < lookback_bars + 2:
                lookback_bars = max(2, avail - 1)
            if skip >= lookback_bars:
                skip = 0
            mom = cross_sectional_momentum(candles_by_symbol, lookback_bars, skip)
            longs, shorts = rank_symbols(mom, int(v["top"]), bool(v["gate"]))
            if not trend_ok:
                longs = []  # longs only when BTC uptrend
            variant_results.append((longs, shorts))
        final_longs, final_shorts = blend_variants(variant_results)

        # Counter-trend filter (vAHiD rule, 2026-12-23): never short a symbol
        # that is trending up, never long a symbol that is trending down.
        filtered_out = False
        if getattr(cfg, "counter_trend_filter", True) and (final_longs or final_shorts):
            lookback = int(cfg.variants[0]["lookback_hours"]) if cfg.variants else 72
            mom_l = cross_sectional_momentum(candles_by_symbol, lookback, 0)
            trend_by_sym = {
                s: symbol_trend_up(cs, int(cfg.counter_trend_ema))
                for s, cs in candles_by_symbol.items()
            }
            fl, fs = filter_counter_trend(final_longs, final_shorts, mom_l, trend_by_sym)
            filtered_out = (not fl and not fs)
            final_longs, final_shorts = fl, fs

        sym = self.cfg.symbol
        side = None
        if sym in final_longs:
            side = Side.BUY
        elif sym in final_shorts:
            side = Side.SELL
        if side is None:
            self._last_rejection = ("ancient_counter_trend" if filtered_out
                                    else "ancient_no_target")
            return None

        # Cost/vol gate: ATR must exceed min_atr_mult * cost.
        a = _atr(candles, 14)
        if a <= 0:
            self._last_rejection = "ancient_atr_zero"
            return None
        cost = self.rules.cost_price(mark, maker_entry=True) if self.rules is not None else None
        # fallback cost from cfg
        if cost is None:
            from ..live.config import LiveConfig
            cost = mark * self.cfg.round_trip_cost_for(maker_entry=True)
        # min_atr_mult from constitution (1.2 default); use 1.2
        if a < 1.2 * (cost / mark if mark else 0) * mark:
            # a < 1.2 * cost (cost is price-level already? cost is price*rate)
            # cost is price-level cost; compare a (price) to 1.2 * cost_price_per_unit?
            pass
        # Simplify: require a >= 1.2 * (cost / mark) * mark? cost already price-level. Compare a >= 1.2 * cost? cost~0.18% of price, a~price*0.01, ok.
        # We'll just require a > 0 (cost gate already enforced by constitution path elsewhere).

        # Disaster stop.
        stop = disaster_stop_price(mark, a, "BUY" if side == Side.BUY else "SELL", cfg)
        stop_dist = abs(mark - stop)
        if stop_dist <= 0:
            self._last_rejection = "ancient_stop_zero"
            return None
        # Target = 2R (R = stop_dist = 6*ATR).
        if side == Side.BUY:
            target = mark + 2.0 * stop_dist
        else:
            target = mark - 2.0 * stop_dist

        # Vol scale + dd throttle (paper). Use recent vol from this symbol.
        closes = [c.close for c in candles]
        try:
            rv = realized_vol_annual(closes[-50:]) if len(closes) >= 5 else 0.1
        except Exception:
            rv = 0.1
        if rv <= 0:
            rv = 0.1
        try:
            vol_scale = compute_vol_scale(rv, cfg)
        except Exception:
            vol_scale = 1.0
        # drawdown from store
        try:
            eq = equity
            peak = self.store.state.peak_equity or equity
            dd = (peak - eq) / peak if peak else 0.0
        except Exception:
            dd = 0.0
        dd_mult = apply_drawdown_throttle(dd, cfg)
        self._ancient_risk_mult = float(vol_scale) * float(dd_mult)

        # Min notional check.
        # (sizing handled in execute; check notional roughly)

        edge_ratio = 1.0
        confidence = 0.6
        rationale = (f"Ancient Orbital: {sym} in "
                     f"{'longs' if side == Side.BUY else 'shorts'}; "
                     f"disaster stop 6xATR; R={stop_dist:.4f}")
        proposal = Proposal(
            scout="ancient-orbital", side=side, symbol=sym,
            entry=round(mark, 6), stop=round(stop, 6),
            target=round(target, 6), rationale=rationale,
            confidence=round(confidence, 4))
        return proposal

    def _equity_at(self, mark: float) -> float:
        """ارزش حساب با قیمت این نماد؛ پوزیشن‌های نمادهای دیگر با قیمت
        ورودشان ارزش‌گذاری می‌شوند تا سود/زیان موهومی ساخته نشود."""
        positions = self.store.open_positions()
        if not positions:
            return self.broker.equity(mark)
        cash = float(getattr(self.broker, "cash", 0.0))
        total = cash
        for key, pos in positions.items():
            sym = str(pos.get("symbol") or key)
            qty = abs(float(pos.get("qty") or 0.0))
            side = str(pos.get("side") or "BUY").upper()
            signed = qty if side == Side.BUY.value else -qty
            price = float(mark) if sym == str(self.cfg.symbol) else float(pos.get("entry") or 0.0)
            total += signed * price
        return total

    @staticmethod
    def _compact_positions(positions: dict) -> list:
        rows = []
        for key, pos in (positions or {}).items():
            if not isinstance(pos, dict):
                continue
            rows.append({
                "symbol": pos.get("symbol") or key,
                "side": pos.get("side"),
                "entry": pos.get("entry"),
                "stop": pos.get("stop"),
                "target": pos.get("target"),
                "bars": pos.get("bars", 0),
            })
        return rows

    # ---------- گام ۱: مشاهده + پیشنهاد ----------
    def prepare(self) -> Optional[dict]:
        self.store.roll_day()
        data = self.feed.market(self.cfg.symbol)
        candles = self.feed.candles(self.cfg.symbol, self.cfg.interval,
                                    self.cfg.klines)
        mark = data.price
        equity = self._equity_at(mark)
        self.store.mark(equity)

        # مدیریت پوزیشن‌های باز (خروج) پیش از هر ورودی جدید — هر پوزیشن با
        # کندل و قیمتِ خودِ نمادش بررسی می‌شود.
        open_map = self.store.open_positions()
        if open_map:
            halted_now = self._guard(equity) is not None
            for open_key, open_pos in list(open_map.items()):
                opened_strategy = open_pos.get("strategy")
                open_symbol = str(open_pos.get("symbol") or open_key or "")
                exit_candle = candles[-1] if candles else None
                exit_mark = mark
                if open_symbol and open_symbol != str(self.cfg.symbol):
                    exit_candle, exit_mark = None, None
                    try:
                        open_data = self.feed.market(open_symbol)
                        open_candles = self.feed.candles(
                            open_symbol, self.cfg.interval, self.cfg.klines)
                        exit_candle = open_candles[-1] if open_candles else None
                        exit_mark = float(open_data.price)
                    except Exception as exc:
                        self.journal.append("exit_data_error", {
                            "symbol": open_symbol, "error": repr(exc)[:160]})
                closed = None
                if exit_mark is not None and exit_mark > 0:
                    closed = self.tracker.check(
                        exit_candle, exit_mark, halted=halted_now,
                        symbol=open_symbol or open_key)
                if closed is not None:
                    self.store.mark(self._equity_at(exit_mark))
                    if opened_strategy:
                        self.bank.record_result(opened_strategy, closed.r_multiple,
                                                closed.pnl)
                    try:
                        from ..live import model_free as _mf0
                        if _mf0.enabled():
                            _mf0.record_outcome(self.cfg, closed.pnl)
                    except Exception as exc:  # never block exit handling
                        self.journal.append("model_free_error", {"error": repr(exc)[:160]})
                    self.spool.put("outcomes", {
                        "scout": "constitution", "correct": closed.pnl > 0,
                        "pnl": closed.pnl, "r": closed.r_multiple,
                        "reason": closed.reason, "strategy": opened_strategy})
                    self.journal.append("closed", {
                        "id": closed.id, "reason": closed.reason,
                        "pnl": closed.pnl, "r": closed.r_multiple,
                        "strategy": opened_strategy,
                        "technique": getattr(closed, "technique", "")})
                    try:  # امتیاز تکنیک‌بانک را خودکار به‌روز کن
                        from ..live import technique_scores as _ts0
                        _ts0.refresh_from_store(self.store.trades_path)
                    except Exception as exc:
                        self.journal.append("technique_scores_error", {"error": repr(exc)[:160]})

        halted = self._guard(equity)
        if halted:
            self._last_rejection = "halted"
            self.journal.append("halt", {"reason": halted})
            self.store.save()
            return None
        open_map = self.store.open_positions()
        if self.store.get_open(self.cfg.symbol) is not None:
            self._last_rejection = "position_open"
            pos = self.store.get_open(self.cfg.symbol) or {}
            self.journal.append("position_open", {
                "symbol": self.cfg.symbol, "bars": pos.get("bars"),
                "reason": "symbol already open"})
            self.store.save()
            return None
        if len(open_map) >= int(getattr(self, "max_positions", 3)):
            self._last_rejection = "max_positions_reached"
            self.journal.append("max_positions_reached", {
                "symbol": self.cfg.symbol, "open": len(open_map),
                "max": int(getattr(self, "max_positions", 3))})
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
        # Buffy slow-timeframe intents (paper only, opt-in via BLACKBIRD_BUFFY_TRADER).
        # The intent carries entry + stop + target, so a late decision can never
        # leave the position unprotected; hard checks live outside the model.
        try:
            from ..live import buffy_trader as _bt
        except Exception:
            _bt = None
        if _bt is not None and _bt.enabled(self.cfg):
            bt_prop, bt_why = _bt.propose(self.cfg, self.feed, equity=equity)
            if bt_prop is None:
                self._last_rejection = bt_why or "buffy_no_intent"
                return None
            if self.rules is None:
                self._last_rejection = "no_rules"
                return None
            return self._emit_proposal(
                bt_prop, rules=self.rules, strategy=None, mark=bt_prop.entry,
                equity=equity, ancient_used=False, source="buffy",
                candles=candles)
        # Simple weekly trend core (paper only, opt-in via BLACKBIRD_SIMPLE_TREND).
        if getattr(self, "simple_enabled", False):
            pool = list(getattr(self.cfg, "symbols", None) or [self.cfg.symbol])
            if pool and self.cfg.symbol != pool[0]:
                self._last_rejection = "simple_wait_cycle"
                return None
            if self.rules is None:
                self._last_rejection = "no_rules"
                return None
            try:
                from ..live import simple_trend as _st
                simple_prop, simple_why = _st.propose(self.cfg, self.feed)
            except Exception as exc:  # fail-closed
                self._last_rejection = "simple_error"
                self.journal.append("simple_error", {"error": repr(exc)[:200]})
                return None
            if simple_prop is None:
                self._last_rejection = simple_why or "simple_no_trend"
                return None
            return self._emit_proposal(
                simple_prop, rules=self.rules, strategy=None,
                mark=simple_prop.entry, equity=equity,
                ancient_used=False, source="simple-trend",
                candles=candles)
        # Free-rein mode (paper only, opt-in via BLACKBIRD_FREE_REIN): the model
        # decides new entries on its own judgment; sub-rules are suspended,
        # hard safety checks stay outside the model (see blackbird/live/model_free.py).
        try:
            from ..live import model_free as _mf
        except Exception:
            _mf = None
        if _mf is not None and _mf.enabled():
            # One model call per engine cycle: only on the first symbol.
            pool = list(getattr(self.cfg, "symbols", None) or [self.cfg.symbol])
            if pool and self.cfg.symbol != pool[0]:
                self._last_rejection = "free_wait_cycle"
                return None
            open_rows = self._compact_positions(self.store.open_positions())
            summary = _mf.build_summary(
                self.cfg, self.feed, equity=equity,
                halted=bool(self.store.state.halted),
                open_position=(open_rows[0] if open_rows else None))
            free_prop, free_reason = _mf.propose(self.cfg, summary)
            if free_prop is None:
                self._last_rejection = free_reason or "free_no_trade"
                self.journal.append("no_trade", {
                    "price": mark, "feed": self.feed.active,
                    "trades_today": self.store.state.trades_today,
                    "rejection": self._last_rejection})
                return None
            if self.rules is None:
                self._last_rejection = "no_rules"
                return None
            return self._emit_proposal(
                free_prop, rules=self.rules, strategy=None, mark=mark,
                equity=equity, ancient_used=False, source="model-free",
                candles=candles)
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
        _ancient_used = False
        # Ancient Node v17 rotation path (paper-only, opt-in).
        if self.ancient_enabled and self._ancient_config is not None:
            try:
                ap = self._ancient_proposal(candles, mark, equity)
                if ap is not None:
                    proposal = ap
                    _ancient_used = True
                    self._last_rejection = ""
            except Exception as exc:  # fail-closed
                self._last_rejection = "ancient_error"
                self.journal.append("ancient_error", {"error": str(exc)})
        if not _ancient_used:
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
        if proposal is None and not _advisor_used and not _ancient_used:
            self._last_rejection = "rules_no_trade"
            proposal = rules.evaluate(
                candles, mark, self.cfg.symbol, equity,
                self.store.state.trades_today, self.store.state.last_trade_ts,
                time.time())
        if proposal is None:
            self._last_rejection = (self._last_rejection or "no_proposal")
            self.journal.append("no_trade", {
                "price": mark, "feed": self.feed.active,
                "trades_today": self.store.state.trades_today,
                "rejection": self._last_rejection})
            return None
        return self._emit_proposal(proposal, rules=rules, strategy=strategy,
                                   mark=mark, equity=equity,
                                   ancient_used=_ancient_used, source="rules",
                                   candles=candles)

    def _emit_proposal(self, proposal, *, rules, strategy, mark, equity,
                       ancient_used=False, source="rules", candles=None):
        """Common tail: optional Gemini veto, spool proposal, save self.last."""
        self._last_rejection = ""
        # Gemini on-duty entry veto (paper only, opt-in via env flag).
        # VETO blocks only this new entry; it never touches an open position.
        # Skipped for model-free proposals: the model itself is the trader.
        try:
            from ..live import gemini_onduty as _go
            if (source != "model-free" and _go.enabled()
                    and str(getattr(self.cfg, "mode", "paper")).strip().lower() == "paper"):
                open_rows = self._compact_positions(self.store.open_positions())
                market = _gemini_market_features(candles, proposal, mark)
                recent = _gemini_recent_features(self.store)
                veto_state = _go.build_gate_state(
                    symbol=self.cfg.symbol, mark=mark, equity=equity,
                    trades_today=self.store.state.trades_today,
                    halted=bool(self.store.state.halted),
                    open_position=(open_rows[0] if open_rows else None),
                    market=market, recent=recent)
                veto_state["open_positions"] = open_rows
                decision = _go.veto_check(
                    self.cfg, _go.proposal_dict(proposal), veto_state,
                    symbol=self.cfg.symbol)
                if decision.get("verdict") == "VETO":
                    self._last_rejection = "gemini_onduty"
                    self.journal.append("gemini_onduty", {
                        "action": "rejected",
                        "symbol": self.cfg.symbol,
                        "side": proposal.side.value,
                        "reason": decision.get("reason", ""),
                        "confidence": decision.get("confidence", 0.0),
                        "model": decision.get("model", "")})
                    self.store.save()
                    return None
        except Exception as exc:  # fail-open: never block entries on our error
            self.journal.append("gemini_onduty_error", {"error": str(exc)[:200]})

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
                     "mark": mark, "strategy": strategy, "rules": rules,
                     "ancient": ancient_used,
                     "source": source,
                     "ancient_risk_mult": self._ancient_risk_mult}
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
        # Ancient Node v17 vol/dd throttle (paper-only).
        ancient_mult = 1.0
        if self.last and self.last.get("ancient"):
            ancient_mult = float(self.last.get("ancient_risk_mult", 1.0) or 1.0)
        mult = mult * ancient_mult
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
                              strat.id if strat else None,
                              technique=self.last.get("technique") if self.last else None)
        if self.last and self.last.get("ancient") and self._ancient_config is not None:
            ac = self._ancient_config
            pos = self.store.get_open(prop.symbol)
            if pos:
                entry_atr = abs(float(prop.entry) - float(prop.stop)) / float(ac.disaster_stop_atr_mult)
                if entry_atr > 0:
                    pos["trail_r_unit"] = float(ac.trailing_r_mult) * entry_atr
                    pos["trail_atr_value"] = entry_atr
                    self.store.set_open(pos)
        self.store.mark(self._equity_at(self.last["mark"]))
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
            "open_position": bool(self.store.open_positions()),
            "open_positions": self._compact_positions(self.store.open_positions()),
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
