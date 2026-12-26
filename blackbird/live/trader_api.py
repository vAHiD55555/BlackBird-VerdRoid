"""Paper-only trader API helpers (GET /api/positions, POST /api/trader/intent).

This module routes external paper trade intents through the same paper
broker, persistent state, journal and spool that Core's own paper engine
uses (`var/broker_paper.json`, `var/live_state.json`, `var/journal/alpha.jsonl`).
It never creates a live broker and never bypasses Core risk limits.

Freshness rule: an intent is accepted only when `var/engine_status.json` is
available and fresh (`age <= snapshot.stale_seconds`, default 180s) and the
feed is not marked stale. Otherwise the intent is rejected with `STALE_DATA`.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

from ..core.killswitch import KillSwitch
from ..models import Account, Order, Proposal, Side
from .bank import StrategyBank
from .brokers import PaperBroker, make_broker
from .config import LiveConfig
from .engine_state import read_engine_state
from .feeds import LIVE_SOURCES, AutoFeed
from .http import LiveError
from .instruments import infer_market, normalize_symbol
from .journal import DiskJournal
from .risk_limits import RiskLimits
from .spool import Spool
from .state import ClosedTrade, Store
from .tracker import Tracker

ROOT = Path(__file__).resolve().parents[2]
_LOCK = threading.RLock()


def _num(value) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _reject(code: str, reason: str) -> dict:
    return {"ok": False, "accepted": False, "code": code, "reason": reason,
            "message": reason}


@contextmanager
def _intent_lock(var_dir: Path):
    """Serialize intent handling in this process and, on POSIX, across processes."""
    var_dir = Path(var_dir)
    var_dir.mkdir(parents=True, exist_ok=True)
    lock_path = var_dir / ".trader_intent.lock"
    with _LOCK:
        fh = None
        try:
            fh = lock_path.open("a+")
            try:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            except Exception:
                pass
            yield
        finally:
            if fh is not None:
                try:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
                fh.close()


def _intents_path(cfg: LiveConfig) -> Path:
    return Path(cfg.var_dir) / "trader_intents.json"


def _load_intents(cfg: LiveConfig) -> dict:
    path = _intents_path(cfg)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not data:
            raise ValueError("idempotency state root must be a non-empty object")
        return data
    except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
        raise RuntimeError("trader idempotency state is corrupt") from exc


def _save_intents(cfg: LiveConfig, data: dict) -> None:
    path = _intents_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def technique_codes() -> set[str]:
    """Technique codes from Core's technique bank (same parser as server)."""
    path = ROOT / "Vision" / "BlackBird_Technique_Bank.md"
    out: set[str] = set()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    start = text.find("فهرست تکنیک‌ها")
    if start == -1:
        return out
    for line in text[start:].splitlines():
        line = line.strip()
        if not line.startswith("| T"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) >= 6 and cells[0].startswith("T") and cells[0][1:].isdigit():
            out.add(cells[0].upper())
    return out


def normalize_symbols(value: Any = None) -> list[str]:
    """Normalize a symbol list, or the BLACKBIRD_SYMBOLS env value when value is None."""
    if value is None:
        value = os.environ.get("BLACKBIRD_SYMBOLS", "")
    raw: list[Any] = []
    if isinstance(value, str):
        for part in value.replace(";", ",").replace("\n", ",").split(","):
            raw.extend(part.split())
    else:
        try:
            raw = list(value or [])
        except TypeError:
            raw = [value]
    out: list[str] = []
    for item in raw:
        n = normalize_symbol(item)
        if n and n not in out:
            out.append(n)
    return out


def _allowed_symbols(cfg: LiveConfig) -> set[str]:
    out: set[str] = set()
    try:
        out.update(normalize_symbols(cfg.normalized_symbols()))
    except Exception:
        pass
    try:
        out.update(normalize_symbols(getattr(cfg, "symbols", None) or []))
    except Exception:
        pass
    out.update(normalize_symbols(os.environ.get("BLACKBIRD_SYMBOLS")))
    n = normalize_symbol(cfg.symbol)
    if n:
        out.add(n)
    return out


def engine_context(cfg: LiveConfig) -> dict:
    """Freshness + mark price from the same engine state Core's dashboard reads."""
    try:
        engine = read_engine_state(cfg=cfg)
    except Exception:
        engine = {}
    snap = ((engine.get("engine_status") or {}).get("snapshot") or {})
    price = _num(engine.get("price"))
    if price is None:
        price = _num(snap.get("price"))
    fresh = bool(engine.get("available")) and bool(engine.get("fresh")) \
        and not bool(engine.get("feed_stale"))
    return {
        "available": bool(engine.get("available")),
        "fresh": fresh,
        "price": price,
        "symbol": normalize_symbol(snap.get("symbol") or ""),
        "timestamp": _num(snap.get("ts")),
        "age_seconds": engine.get("age_seconds"),
        "stale_after_seconds": engine.get("stale_after_seconds"),
        "mode": engine.get("mode"),
        "kill_switch": bool(snap.get("kill_switch")),
    }


def _build_feed(cfg: LiveConfig):
    """Build the existing live AutoFeed chain. Never use synthetic data for marks."""
    mode = str(getattr(cfg, "feed", "auto") or "auto").strip().lower()
    if mode not in ("auto", "live", "bybit", "okx", "bitget", "mexc", "binance"):
        mode = "auto"
    return AutoFeed(mode=mode, interval=str(getattr(cfg, "interval", "5") or "5"))


def _fetch_live_mark(cfg: LiveConfig, symbol: str) -> Optional[float]:
    """Fetch one symbol's own live price through AutoFeed with a strict freshness check."""
    try:
        feed = _build_feed(cfg)
        price = _num(feed.ticker(symbol))
        if price is None or price <= 0:
            return None
        status = feed.status_snapshot()
    except Exception:
        return None
    if not isinstance(status, dict):
        return None
    if status.get("stale") is not False:
        return None
    if str(status.get("quality") or "") != "real":
        return None
    source = str(status.get("source") or "").strip().lower()
    if source not in LIVE_SOURCES:
        return None
    limit = _num(status.get("stale_after_sec"))
    age = _num(status.get("last_tick_age_sec"))
    tick_at = _num(status.get("last_tick_at"))
    if limit is None or limit <= 0 or age is None or tick_at is None:
        return None
    if age < 0 or age > limit:
        return None
    wall_age = time.time() - tick_at
    if wall_age < -5.0 or wall_age > limit:
        return None
    return price


def resolve_mark(cfg: LiveConfig, symbol: str, ctx: Optional[dict] = None) -> dict:
    """Resolve the mark for one symbol.

    Prefer the engine snapshot price only when its symbol matches the requested
    symbol and it is fresh. Otherwise fetch that symbol's own live price.
    """
    wanted = normalize_symbol(symbol) or normalize_symbol(cfg.symbol)
    ctx = ctx if ctx is not None else engine_context(cfg)
    snap_symbol = normalize_symbol(ctx.get("symbol") or "")
    snap_price = _num(ctx.get("price"))
    if (ctx.get("fresh") and snap_symbol and snap_symbol == wanted
            and snap_price is not None and snap_price > 0):
        return {"price": snap_price, "source": "engine_snapshot", "fresh": True}
    live = _fetch_live_mark(cfg, wanted)
    if live is not None:
        return {"price": live, "source": "live_feed", "fresh": True}
    return {"price": None, "source": None, "fresh": False}


def _paper_broker(cfg: LiveConfig):
    """Return only a paper broker; never a live broker."""
    path = Path(cfg.var_dir) / "broker_paper.json"
    if infer_market(cfg.symbol) == "forex":
        from dataclasses import replace
        fx_cfg = replace(cfg, broker="forex_paper", mode="paper")
        return make_broker(fx_cfg, path)
    return PaperBroker(cfg.balance, cfg.maker_fee, cfg.taker_fee, path)


def positions_payload(cfg: LiveConfig) -> dict:
    """Current paper position/account state for GET /api/positions (read-only)."""
    ctx = engine_context(cfg)
    broker = _paper_broker(cfg)
    store = Store(cfg)
    st = store.state
    meta = store._open if isinstance(store._open, dict) else {}
    has_position = abs(broker.qty) > 1e-12
    pos_symbol = normalize_symbol(meta.get("symbol") or cfg.symbol) if has_position else normalize_symbol(cfg.symbol)
    resolved = resolve_mark(cfg, pos_symbol or cfg.symbol, ctx)
    mark = resolved["price"] if resolved["fresh"] else None
    eff_mark = mark if mark is not None else (broker.entry if broker.entry else None)
    spool_halt = ""
    try:
        spool_halt = Spool(cfg).halt_reason()
    except Exception:
        pass
    halted = bool(st.halted or ctx["kill_switch"] or spool_halt)

    positions: list[dict] = []
    if has_position:
        qty = abs(broker.qty)
        side = "buy" if broker.qty > 0 else "sell"
        entry = float(broker.entry or 0.0)
        opened = meta.get("opened") or broker.opened
        opened_at = None
        try:
            if opened:
                opened_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(opened)))
        except (TypeError, ValueError, OSError):
            opened_at = None
        target = meta.get("target")
        target = float(target) if _num(target) and float(target) > 0 else None
        stop = meta.get("stop")
        stop = float(stop) if _num(stop) and float(stop) > 0 else None
        unrealized = broker.unrealized_pnl(eff_mark) if eff_mark else 0.0
        positions.append({
            "symbol": str(meta.get("symbol") or cfg.symbol),
            "side": side,
            "size": qty,
            "qty": qty,
            "entry": entry,
            "stop": stop,
            "target": target,
            "mark": float(eff_mark) if eff_mark else 0.0,
            "unrealized": float(unrealized),
            "opened_at": opened_at,
        })

    equity = broker.equity(mark) if mark is not None else (
        broker.cash if abs(broker.qty) <= 1e-12 else broker.equity_with_mark(eff_mark))
    account = {
        "equity": equity,
        "peak": st.peak_equity,
        "start_of_day": st.start_of_day_equity,
        "halted": halted,
        "day_key": st.day,
        "cash": broker.cash,
        "qty": broker.qty,
        "entry": broker.entry,
        "realized_pnl": broker.realized_pnl,
        "trades": broker.trades,
        "wins": broker.wins,
        "fees": broker.fees,
        "initial_balance": broker.initial_balance,
        "source": "engine",
    }
    return {
        "ok": True,
        "mode": cfg.mode,
        "symbol": pos_symbol or cfg.symbol,
        "mark": mark,
        "mark_fresh": bool(mark is not None),
        "mark_source": resolved["source"],
        "positions": positions,
        "account": account,
    }


def _validate_paper_only(cfg: LiveConfig, body: dict) -> Optional[dict]:
    if str(cfg.mode or "").strip().lower() != "paper":
        return _reject("LIVE_FORBIDDEN", "Core is not in paper mode; trade intents are refused.")
    if body.get("paper_only") is not True:
        return _reject("LIVE_FORBIDDEN", "paper_only must be exactly true.")
    for key in ("live", "live_mode", "is_live", "real", "real_money",
                "allow_live", "live_trading"):
        if key in body and body.get(key) not in (None, False, 0, "", "false", "0"):
            return _reject("LIVE_FORBIDDEN", "Live trade flags are not allowed in paper mode.")
    if "mode" in body and str(body.get("mode") or "").strip().lower() != "paper":
        return _reject("LIVE_FORBIDDEN", "Only paper mode is accepted.")
    return None


def _validate_core_approval(cfg: LiveConfig, body: dict, spool: Spool, *,
                            broker, mark: float, size: float,
                            now: float) -> dict:
    """Require a fresh Constitution proposal plus Beta approval and Gamma veto clearance."""
    proposal_id = str(body.get("proposal_id") or "").strip()
    if not proposal_id or len(proposal_id) > 200:
        return _reject("CORE_APPROVAL_REQUIRED", "A Core proposal_id is required; direct strategy intents are not executable.")
    proposal_data = spool.get("proposals", proposal_id)
    decision = spool.get("decisions", proposal_id)
    verdict = spool.get("verdicts", proposal_id)
    if spool.get("orders", proposal_id) is not None:
        return _reject("PROPOSAL_ALREADY_EXECUTED", "This Core proposal already has an execution record.")
    if not all(isinstance(x, dict) for x in (proposal_data, decision, verdict)):
        return _reject("CORE_APPROVAL_REQUIRED", "The matching Core proposal, Beta decision, and Gamma verdict must all exist.")

    def fresh(record: dict, max_age: float) -> bool:
        ts = _num(record.get("ts"))
        return ts is not None and ts <= now + 5.0 and now - ts <= max_age

    if not fresh(proposal_data, 180.0):
        return _reject("CORE_PROPOSAL_STALE", "The Core proposal is missing a valid timestamp or has expired.")
    if not fresh(decision, 2.0):
        return _reject("CORE_DECISION_STALE", "The Beta decision exceeded Core's 2-second execution window.")
    if not fresh(verdict, 180.0):
        return _reject("CORE_VERDICT_STALE", "The Gamma verdict is missing a valid timestamp or has expired.")
    if str(proposal_data.get("scout") or "") != "constitution":
        return _reject("CONSTITUTION_REQUIRED", "Only proposals produced by ConstitutionEngine may be executed.")
    if decision.get("approved") is not True:
        return _reject("CORE_REJECTED", "Beta did not approve this proposal.")
    if verdict.get("allow") is not True:
        return _reject("CORE_VETO", "Gamma vetoed this proposal.")
    checks = verdict.get("checks")
    if not isinstance(checks, dict) or not checks:
        return _reject("CORE_VETO", "Gamma verdict has no auditable safety checks.")
    if any(not isinstance(item, dict) or item.get("ok") is not True for item in checks.values()):
        return _reject("CORE_VETO", "At least one Gamma safety check is not explicitly green.")

    symbol = normalize_symbol(proposal_data.get("symbol"))
    side_raw = str(proposal_data.get("side") or "").strip().lower()
    side = Side.BUY if side_raw in ("buy", "long") else (Side.SELL if side_raw in ("sell", "short") else None)
    entry, stop, target = (_num(proposal_data.get(k)) for k in ("entry", "stop", "target"))
    if (not symbol or side is None or entry is None or entry <= 0 or stop is None or stop <= 0
            or target is None or target <= 0):
        return _reject("CORE_PROPOSAL_INVALID", "Core proposal has invalid symbol, side, entry, stop, or target.")

    requested_symbol = normalize_symbol(body.get("symbol"))
    requested_side = str(body.get("side") or "").strip().lower()
    requested_strategy = str(body.get("strategy_id") or "").strip()
    proposal_strategy = str(proposal_data.get("strategy") or "").strip()
    if requested_symbol != symbol or requested_side != side.value.lower():
        return _reject("PROPOSAL_MISMATCH", "Intent symbol/side does not match the approved Core proposal.")
    if requested_strategy != proposal_strategy:
        return _reject("PROPOSAL_MISMATCH", "Intent strategy does not match the approved Core proposal.")

    def same_price(request_value, trusted_value) -> bool:
        if request_value is None:
            return True
        value = _num(request_value)
        return value is not None and abs(value - trusted_value) <= max(1e-8, abs(trusted_value) * 1e-8)

    if not same_price(body.get("entry"), entry):
        return _reject("PROPOSAL_MISMATCH", "Intent entry differs from the approved Core proposal.")
    if not same_price(body.get("stop"), stop) or not same_price(body.get("target"), target):
        return _reject("PROPOSAL_MISMATCH", "Intent stop/target differs from the approved Core proposal.")
    if abs(mark - entry) / entry > max(0.0, float(cfg.slip_buffer)) + 1e-12:
        return _reject("CORE_PROPOSAL_STALE", "Market price moved beyond the configured execution buffer.")

    risk_multiplier = _num(decision.get("risk_multiplier"))
    if risk_multiplier is None or not 0.0 <= risk_multiplier <= 1.0:
        return _reject("CORE_DECISION_INVALID", "Beta risk_multiplier must be finite and within [0, 1].")
    try:
        from ..cores.core_alpha import (load_constitution_engine,
                                         constitution_fingerprint)
        base_rules = load_constitution_engine()
        overrides = {}
        if proposal_strategy:
            strategy = StrategyBank(cfg).get(proposal_strategy)
            if strategy is None:
                return _reject("STRATEGY_UNKNOWN", "The strategy attached to the Core proposal is no longer registered.")
            overrides = {k: v for k, v in (strategy.params or {}).items() if k in base_rules.params}
        rules = load_constitution_engine(overrides=overrides)
        if (_num(proposal_data.get("constitution_version")) != rules.constitution_version
                or proposal_data.get("constitution_fingerprint") != constitution_fingerprint(rules)):
            return _reject("CONSTITUTION_CHANGED",
                           "The active Constitution or effective strategy parameters changed after proposal creation.")
        risk_overlay = _num(proposal_data.get("risk_overlay"))
        if risk_overlay is None or not 0.0 < risk_overlay <= 1.0:
            return _reject("CORE_PROPOSAL_INVALID", "Core proposal has no valid risk overlay.")
        risk_multiplier = min(risk_multiplier, risk_overlay)
        prop = Proposal(scout="constitution", side=side, symbol=symbol,
                        entry=float(entry), stop=float(stop), target=float(target),
                        rationale=str(proposal_data.get("rationale") or "Core-approved proposal"),
                        confidence=float(_num(proposal_data.get("confidence")) or 0.5))
        equity = float(broker.equity(mark))
        max_size = float(rules.size(prop, equity, risk_multiplier))
    except Exception as exc:
        return _reject("CONSTITUTION_INVALID", f"Constitution or strategy validation failed closed: {type(exc).__name__}.")
    if max_size <= 0 or size > max_size + max(1e-9, max_size * 1e-9):
        return _reject("CONSTITUTION_SIZE_EXCEEDED",
                       f"Requested size exceeds Constitution-approved maximum ({max_size:.8f}).")
    return {"proposal_id": proposal_id, "proposal": prop, "rules": rules,
            "risk_multiplier": risk_multiplier, "strategy_id": proposal_strategy,
            "max_size": max_size}


def submit_intent(cfg: LiveConfig, body: Any, *, actor: str = "",
                  server_halted: bool = False, now: Optional[float] = None) -> dict:
    """Validate and execute one paper trade intent. Fail closed on every check."""
    if not isinstance(body, dict):
        return _reject("INVALID_INTENT", "Request body must be a JSON object.")
    now = float(now if now is not None else time.time())

    key = body.get("idempotency_key")
    if not isinstance(key, str) or not key.strip() or len(key.strip()) > 200:
        return _reject("INVALID_INTENT", "idempotency_key is required (non-empty string, max 200).")
    key = key.strip()

    with _intent_lock(Path(cfg.var_dir)):
        try:
            intents = _load_intents(cfg)
        except RuntimeError:
            return _reject("IDEMPOTENCY_STATE_CORRUPT",
                           "Trader idempotency ledger is corrupt; no order was submitted.")
        if key in intents:
            prior = intents[key]
            if isinstance(prior, dict):
                out = dict(prior)
                out["duplicate"] = True
                return out
            return _reject("DUPLICATE", "This idempotency_key was already processed.")

        intents[key] = {"ok": False, "accepted": False, "code": "DUPLICATE",
                        "reason": "This idempotency_key was already processed.",
                        "message": "This idempotency_key was already processed."}
        try:
            _save_intents(cfg, intents)
        except OSError:
            return _reject("IDEMPOTENCY_STATE_WRITE_FAILED",
                           "Could not persist the idempotency guard; no order was submitted.")

        response = _process_intent(cfg, body, key=key, actor=actor,
                                   server_halted=server_halted, now=now)
        try:
            intents = _load_intents(cfg)
            intents[key] = dict(response)
            _save_intents(cfg, intents)
        except Exception:
            try:
                from .spool import Spool
                Spool(cfg).set_halt("trader idempotency persistence failed after intent processing")
            except Exception:
                pass
            response = dict(response)
            response["idempotency_persisted"] = False
        return response


def _process_intent(cfg: LiveConfig, body: dict, *, key: str, actor: str,
                    server_halted: bool, now: float) -> dict:
    try:
        cfg.ensure_dirs()
    except Exception:
        pass
    rejected = _validate_paper_only(cfg, body)
    if rejected is not None:
        return rejected

    action = str(body.get("action") or "").strip().lower()
    if action not in ("open", "close"):
        return _reject("INVALID_INTENT", "action must be open or close.")
    side = str(body.get("side") or "").strip().lower()
    if side not in ("buy", "sell"):
        return _reject("INVALID_INTENT", "side must be buy or sell.")
    symbol = normalize_symbol(body.get("symbol"))
    if symbol not in _allowed_symbols(cfg):
        return _reject("SYMBOL_NOT_ALLOWED", f"symbol {symbol or '(empty)'} is not in Core allowed symbols.")
    size = _num(body.get("size"))
    if size is None or size <= 0:
        return _reject("INVALID_INTENT", "size must be a positive number.")
    technique_id = str(body.get("technique_id") or "").strip().upper()
    bank = technique_codes()
    if action == "close":
        if technique_id != "CLOSE" and technique_id not in bank:
            return _reject("TECHNIQUE_UNKNOWN", f"technique_id {technique_id or '(empty)'} is not CLOSE or a known technique.")
    else:
        if technique_id == "CLOSE" or technique_id not in bank:
            return _reject("TECHNIQUE_UNKNOWN", f"technique_id {technique_id or '(empty)'} is not in Core technique bank.")
    strategy_id = str(body.get("strategy_id") or "").strip()
    if strategy_id:
        try:
            if StrategyBank(cfg).get(strategy_id) is None:
                return _reject("STRATEGY_UNKNOWN", f"strategy_id {strategy_id} is not registered in Core.")
        except Exception:
            return _reject("STRATEGY_UNKNOWN", f"strategy_id {strategy_id} could not be verified.")
    reason = str(body.get("reason") or "").strip()[:1000]

    entry_req = _num(body.get("entry")) if body.get("entry") is not None else None
    if body.get("entry") is not None and (entry_req is None or entry_req <= 0):
        return _reject("INVALID_INTENT", "entry must be a positive number when provided.")
    stop = _num(body.get("stop")) if body.get("stop") is not None else None
    target = _num(body.get("target")) if body.get("target") is not None else None
    if body.get("target") is not None and (target is None or target <= 0):
        return _reject("INVALID_INTENT", "target must be a positive number when provided.")
    if action == "open" and (stop is None or stop <= 0):
        return _reject("INVALID_INTENT", "stop is required and must be positive for open.")

    broker = _paper_broker(cfg)
    store = Store(cfg)
    store.roll_day()
    ctx = engine_context(cfg)
    spool = Spool(cfg)
    if not Tracker(cfg, store, broker).reconcile():
        return _reject("STATE_RECONCILIATION_REQUIRED",
                       "Broker and tracker state disagree; execution is halted for manual reconciliation.")
    snapshot_mode = str(ctx.get("mode") or "").strip().lower()
    if snapshot_mode and snapshot_mode != "paper":
        return _reject("LIVE_FORBIDDEN", f"Engine mode is {snapshot_mode}, not paper.")

    if action == "open" and (server_halted or store.state.halted
                             or ctx["kill_switch"] or spool.halt_reason()):
        return _reject("KILL_SWITCH", "Core kill switch or halt is active; new entry refused.")

    meta = store._open if isinstance(store._open, dict) else {}
    if action == "close":
        if abs(broker.qty) <= 1e-12:
            return _reject("NO_POSITION", "No open paper position to close.")
        mark_symbol = normalize_symbol(meta.get("symbol") or cfg.symbol) or normalize_symbol(cfg.symbol)
        if symbol != mark_symbol:
            return _reject("INVALID_INTENT", f"Open position symbol is {mark_symbol}.")
    else:
        mark_symbol = symbol
    resolved = resolve_mark(cfg, mark_symbol, ctx)
    mark = resolved["price"] if resolved["fresh"] else None

    if mark is not None and action == "open":
        from .inspector import IndependentInspector
        audit = IndependentInspector(cfg).inspect(mark)
        if not audit.get("ok"):
            reason = "Independent Inspector blocked entry"
            store.halt(reason)
            spool.set_halt(reason)
            return _reject("INSPECTOR_VETO",
                           "; ".join(audit.get("reasons", [])[:3]) or reason)
        try:
            from ..cores.core_alpha import load_constitution_engine
            guard_rules = load_constitution_engine()
        except Exception as exc:
            return _reject("CONSTITUTION_INVALID",
                           f"Constitution validation failed closed: {type(exc).__name__}.")
        guard_account = Account(
            equity=float(store.state.equity),
            start_of_day_equity=float(store.state.start_of_day_equity),
            peak_equity=float(store.state.peak_equity),
            daily_loss_limit=float(guard_rules.params["daily_loss_limit"]),
            total_loss_limit=float(guard_rules.params["total_loss_limit"]),
            halted=bool(store.state.halted),
        )
        ks = KillSwitch(guard_account)
        ks.update_equity(float(broker.equity(mark)))
        if ks.active:
            reason_halt = (f"trader intent guard: daily_loss={store.state.daily_loss():.2%} "
                           f"drawdown={store.state.total_drawdown():.2%}")
            store.halt(reason_halt)
            spool.set_halt(reason_halt)
            return _reject("KILL_SWITCH", "Core kill switch or halt is active; intent refused.")

    if mark is None or mark <= 0 or not resolved["fresh"]:
        return _reject("STALE_DATA", f"Market data for {mark_symbol} is missing or stale; intent refused.")

    if action == "open":
        authorization = _validate_core_approval(cfg, body, spool, broker=broker,
                                                mark=mark, size=size, now=now)
        if authorization.get("accepted") is False:
            return authorization
        core_prop = authorization["proposal"]
        return _open_position(cfg, body, broker=broker, store=store, spool=spool,
                              ctx=ctx, mark=mark, key=key, actor=actor,
                              symbol=core_prop.symbol, side=core_prop.side.value.lower(),
                              size=size, stop=core_prop.stop, target=core_prop.target,
                              entry_req=core_prop.entry, technique_id=technique_id,
                              strategy_id=authorization["strategy_id"], reason=reason,
                              now=now, authorization=authorization)
    return _close_position(cfg, body, broker=broker, store=store, spool=spool,
                           ctx=ctx, mark=mark, key=key, actor=actor,
                           symbol=symbol, side=side, size=size,
                           technique_id=technique_id, strategy_id=strategy_id,
                           reason=reason, now=now)


def _open_position(cfg: LiveConfig, body: dict, *, broker, store, spool, ctx,
                   mark: float, key: str, actor: str, symbol: str, side: str,
                   size: float, stop: Optional[float], target: Optional[float],
                   entry_req: Optional[float], technique_id: str, strategy_id: str,
                   reason: str, now: float, authorization: dict) -> dict:
    core_prop = authorization["proposal"]
    params = authorization["rules"].params
    if abs(broker.qty) > 1e-12:
        return _reject("POSITION_EXISTS", "A paper position is already open; close it first.")
    if stop is None or stop <= 0:
        return _reject("INVALID_INTENT", "stop is required and must be positive for open.")
    exec_price = float(entry_req if entry_req is not None else mark)
    if exec_price <= 0:
        return _reject("INVALID_INTENT", "entry price is invalid.")
    if side == "buy":
        if stop >= exec_price:
            return _reject("INVALID_INTENT", "For buy, stop must be below entry.")
        if target is not None and target <= exec_price:
            return _reject("INVALID_INTENT", "For buy, target must be above entry.")
    else:
        if stop <= exec_price:
            return _reject("INVALID_INTENT", "For sell, stop must be above entry.")
        if target is not None and target >= exec_price:
            return _reject("INVALID_INTENT", "For sell, target must be below entry.")

    equity = float(broker.equity(mark))
    st = store.state
    rl = RiskLimits()
    if st.trades_today >= int(params["max_trades_day"]):
        return _reject("RISK_LIMIT", f"Daily trade cap reached ({params['max_trades_day']}).")
    if st.last_trade_ts and (now - float(st.last_trade_ts)) < float(params["cooldown_sec"]):
        return _reject("RISK_LIMIT", f"Cooldown active ({params['cooldown_sec']}s after last trade).")
    notional = size * exec_price
    if notional < float(rl.min_notional_usd):
        return _reject("RISK_LIMIT", f"Notional {notional:.2f} is below minimum {rl.min_notional_usd:.2f}.")
    max_symbol_notional = equity * float(params["max_position_fraction"])
    if notional > max_symbol_notional:
        return _reject("RISK_LIMIT", f"Notional {notional:.2f} exceeds max position {max_symbol_notional:.2f}.")
    max_exposure_notional = equity * float(rl.max_symbol_exposure_pct)
    if notional > max_exposure_notional:
        return _reject("RISK_LIMIT", f"Notional {notional:.2f} exceeds symbol exposure cap {max_exposure_notional:.2f}.")
    risk = size * abs(exec_price - stop)
    risk_cap = equity * float(params["risk_per_trade"])
    if risk > risk_cap:
        return _reject("RISK_LIMIT", f"Trade risk {risk:.2f} exceeds per-trade cap {risk_cap:.2f}.")

    order_side = Side.BUY if side == "buy" else Side.SELL
    order = Order(symbol=symbol, side=order_side, quantity=size,
                  price=exec_price, maker=True)
    fees_before = getattr(broker, "fees", None)
    try:
        order = broker.submit(order)
    except (LiveError, ValueError) as exc:
        return _reject("RISK_LIMIT", f"Paper broker rejected the order: {exc}")

    order_id = f"trd-{int(now * 1000)}-{uuid.uuid4().hex[:8]}"
    prop = core_prop
    fees_after = getattr(broker, "fees", None)
    entry_fee = (float(fees_after) - float(fees_before)
                 if fees_before is not None and fees_after is not None else None)
    Tracker(cfg, store, broker).register(
        prop, order, order_id, strategy_id or None, entry_fee=entry_fee,
        proposal_id=str(authorization.get("proposal_id") or ""))
    store.note_trade_opened(now)
    store.mark(broker.equity(mark))
    store.save()
    try:
        spool.put("orders", {
            "id": str(authorization.get("proposal_id") or order_id),
            "proposal_id": str(authorization.get("proposal_id") or ""),
            "symbol": order.symbol, "side": order.side.value,
            "qty": order.quantity, "price": order.price,
            "filled": order.filled, "broker": broker.name,
        })
    except Exception:
        pass
    journal = DiskJournal(cfg, "alpha")
    journal.append("order", {
        "id": order_id, "qty": order.quantity, "price": order.price,
        "broker": broker.name, "strategy": strategy_id or None,
        "symbol": symbol, "side": side, "stop": stop,
        "target": target, "technique_id": technique_id,
        "reason": reason, "idempotency_key": key,
        "actor": actor, "source": "trader_api_core_approved",
        "proposal_id": authorization["proposal_id"],
        "constitution_version": authorization["rules"].constitution_version,
        "risk_multiplier": authorization["risk_multiplier"],
    })
    return {
        "ok": True, "accepted": True, "order_id": order_id,
        "message": "Paper open accepted.",
        "action": "open", "symbol": symbol, "side": side,
        "size": size, "entry": exec_price, "stop": stop, "target": target,
        "technique_id": technique_id, "proposal_id": authorization["proposal_id"],
    }


def _close_position(cfg: LiveConfig, body: dict, *, broker, store, spool, ctx,
                    mark: float, key: str, actor: str, symbol: str, side: str,
                    size: float, technique_id: str, strategy_id: str,
                    reason: str, now: float) -> dict:
    qty_signed = float(broker.qty)
    if abs(qty_signed) <= 1e-12:
        return _reject("NO_POSITION", "No open paper position to close.")
    meta = store._open if isinstance(store._open, dict) else {}
    pos_symbol = str(meta.get("symbol") or cfg.symbol)
    if symbol != normalize_symbol(pos_symbol):
        return _reject("INVALID_INTENT", f"Open position symbol is {pos_symbol}.")
    expected_side = "sell" if qty_signed > 0 else "buy"
    if side != expected_side:
        return _reject("INVALID_INTENT", f"Close side must be {expected_side} for the open position.")
    open_qty = abs(qty_signed)
    tol = max(1e-9, open_qty * 1e-9)
    if size > open_qty + tol:
        return _reject("INVALID_INTENT", f"Close size {size} is larger than open size {open_qty}.")
    if abs(size - open_qty) > tol:
        return _reject("INVALID_INTENT", "Partial close is not supported; close size must equal open size.")
    open_entry = float(broker.entry or meta.get("entry") or 0.0)
    open_opened = meta.get("opened") or broker.opened or now
    open_side = str(meta.get("side") or ("BUY" if qty_signed > 0 else "SELL")).upper()
    stop_val = float(meta.get("stop") or 0.0)
    target_val = float(meta.get("target") or 0.0)
    risk_unit = float(meta.get("risk") or abs(open_entry - stop_val) * open_qty or 1e-9)

    from .accounting import funding_cost_for_close
    fees_before = getattr(broker, "fees", None)
    swaps_before = getattr(broker, "swaps", None)
    try:
        pnl_after_exit_costs = float(broker.close(open_qty, mark, reason or "trader_close"))
    except (LiveError, ValueError) as exc:
        return _reject("RISK_LIMIT", f"Paper broker close failed: {exc}")
    fees_after = getattr(broker, "fees", None)
    swaps_after = getattr(broker, "swaps", None)
    exit_fee = (float(fees_after) - float(fees_before)
                if fees_before is not None and fees_after is not None else None)
    entry_fee = _num(meta.get("entry_fee"))
    funding = funding_cost_for_close(broker, open_opened, now, swaps_before, swaps_after)
    fees_complete = entry_fee is not None and exit_fee is not None
    accounting_complete = fees_complete and funding is not None
    pnl = pnl_after_exit_costs - entry_fee if accounting_complete else None
    fee_total = entry_fee + exit_fee if fees_complete else None
    if hasattr(broker, "record_trade"):
        broker.record_trade(pnl)
    trade = ClosedTrade(
        id=str(meta.get("id") or f"close-{int(now * 1000)}"),
        symbol=pos_symbol, side=open_side, qty=open_qty,
        entry=open_entry, exit=float(mark), stop=stop_val, target=target_val,
        opened=float(open_opened), closed=now,
        r_multiple=round(pnl / max(1e-9, risk_unit), 4) if pnl is not None else None,
        pnl=round(pnl, 6) if pnl is not None else None,
        fee=round(fee_total, 8) if fee_total is not None else None,
        reason=reason or "trader_close",
        funding=round(funding, 8) if funding is not None else None,
        accounting_complete=accounting_complete,
    )
    store.add_closed(trade)
    store.set_open(None)
    store.mark(broker.equity(mark))
    store.save()
    order_id = f"trd-close-{int(now * 1000)}-{uuid.uuid4().hex[:8]}"
    if accounting_complete:
        try:
            spool.put("outcomes", {
                "scout": "trader_api", "correct": pnl > 0, "pnl": pnl,
                "r": trade.r_multiple, "reason": trade.reason,
                "strategy": meta.get("strategy") or (strategy_id or None),
            })
        except Exception:
            pass
    else:
        reason_text = ("funding settlement crossed but rate is unavailable"
                       if funding is None else
                       "trade accounting incomplete: entry or exit fee unavailable")
        store.halt(reason_text)
        spool.set_halt(reason_text)
    journal = DiskJournal(cfg, "alpha")
    journal.append("closed", {
        "id": trade.id, "reason": trade.reason, "pnl": pnl,
        "r": trade.r_multiple, "strategy": meta.get("strategy") or (strategy_id or None),
        "symbol": pos_symbol, "side": open_side, "qty": open_qty,
        "entry": open_entry, "exit": float(mark),
        "fee": trade.fee, "funding": trade.funding,
        "accounting_complete": trade.accounting_complete,
        "technique_id": technique_id, "idempotency_key": key,
        "actor": actor, "source": "trader_api",
    })
    return {
        "ok": True, "accepted": True, "order_id": order_id,
        "message": "Paper close accepted.",
        "action": "close", "symbol": pos_symbol, "side": side,
        "size": open_qty, "exit": float(mark), "pnl": pnl,
        "fee": trade.fee, "funding": trade.funding,
        "accounting_complete": trade.accounting_complete,
        "technique_id": technique_id,
    }
