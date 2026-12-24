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
from .state import ClosedTrade, Store, max_positions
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
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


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


def _broker_open_rows(broker) -> dict:
    if hasattr(broker, "open_positions"):
        try:
            rows = broker.open_positions()
            return rows if isinstance(rows, dict) else {}
        except Exception:
            pass
    if hasattr(broker, "positions") and isinstance(getattr(broker, "positions"), dict):
        return {k: dict(v) for k, v in broker.positions.items()
                if isinstance(v, dict)}
    pos = broker.position() if hasattr(broker, "position") else None
    if isinstance(pos, dict) and pos:
        return {str(pos.get("symbol") or ""): pos}
    return {}


def _store_meta_for(store: Store, key: str, open_map: dict) -> dict:
    meta = store.get_open(key)
    if isinstance(meta, dict):
        return meta
    if key == "" and len(open_map) == 1:
        only = next(iter(open_map.values()))
        return only if isinstance(only, dict) else {}
    return {}


def _equity_after(broker, store: Store, marks: Optional[dict] = None,
                  default_mark: Optional[float] = None) -> float:
    if hasattr(broker, "equity_with_marks"):
        try:
            return float(broker.equity_with_marks(marks or {}, default_mark))
        except Exception:
            pass
    if default_mark is not None:
        return float(broker.equity(default_mark))
    return float(getattr(broker, "cash", 0.0))


def positions_payload(cfg: LiveConfig) -> dict:
    """Current paper position/account state for GET /api/positions (read-only)."""
    ctx = engine_context(cfg)
    broker = _paper_broker(cfg)
    store = Store(cfg)
    st = store.state
    open_map = store.open_positions()
    broker_rows = _broker_open_rows(broker)
    spool_halt = ""
    try:
        spool_halt = Spool(cfg).halt_reason()
    except Exception:
        pass
    halted = bool(st.halted or ctx["kill_switch"] or spool_halt)

    positions: list[dict] = []
    marks: dict[str, float] = {}
    seen: set[str] = set()
    for key, bpos in broker_rows.items():
        meta = _store_meta_for(store, str(key), open_map)
        qty_signed = float(bpos.get("qty", 0.0))
        if abs(qty_signed) <= 1e-12:
            continue
        raw_symbol = (meta.get("symbol") or bpos.get("symbol") or key
                      or cfg.symbol)
        sym = normalize_symbol(raw_symbol) or normalize_symbol(cfg.symbol)
        if sym in seen:
            continue
        seen.add(sym)
        resolved = resolve_mark(cfg, sym, ctx)
        mark = resolved["price"] if resolved["fresh"] else None
        if mark is not None:
            marks[sym] = float(mark)
        entry = float(bpos.get("entry") or meta.get("entry") or 0.0)
        opened = meta.get("opened") or bpos.get("opened")
        opened_at = None
        try:
            if opened:
                opened_at = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                          time.gmtime(float(opened)))
        except (TypeError, ValueError, OSError):
            opened_at = None
        target = meta.get("target")
        target = float(target) if _num(target) and float(target) > 0 else None
        stop = meta.get("stop")
        stop = float(stop) if _num(stop) and float(stop) > 0 else None
        eff_mark = mark if mark is not None else entry
        unrealized = (eff_mark - entry) * qty_signed if eff_mark else 0.0
        positions.append({
            "symbol": str(meta.get("symbol") or bpos.get("symbol") or sym),
            "side": "buy" if qty_signed > 0 else "sell",
            "size": abs(qty_signed),
            "qty": abs(qty_signed),
            "entry": entry,
            "stop": stop,
            "target": target,
            "mark": float(eff_mark) if eff_mark else 0.0,
            "unrealized": float(unrealized),
            "opened_at": opened_at,
        })

    if positions:
        primary_symbol = normalize_symbol(positions[0]["symbol"]) or normalize_symbol(cfg.symbol)
        if primary_symbol in marks:
            mark = marks[primary_symbol]
            resolved = {"price": mark, "source": "engine_snapshot", "fresh": True}
        else:
            resolved = resolve_mark(cfg, primary_symbol, ctx)
            mark = resolved["price"] if resolved["fresh"] else None
        pos_symbol = primary_symbol
    else:
        pos_symbol = normalize_symbol(cfg.symbol)
        resolved = resolve_mark(cfg, pos_symbol or cfg.symbol, ctx)
        mark = resolved["price"] if resolved["fresh"] else None

    equity = _equity_after(broker, store, marks,
                           default_mark=mark if mark is not None else None)
    qty_total = sum(float(p["qty"] * (1 if p["side"] == "buy" else -1))
                    for p in positions)
    account = {
        "equity": equity,
        "peak": st.peak_equity,
        "start_of_day": st.start_of_day_equity,
        "halted": halted,
        "day_key": st.day,
        "cash": broker.cash,
        "qty": qty_total,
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
        intents = _load_intents(cfg)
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
        _save_intents(cfg, intents)

        response = _process_intent(cfg, body, key=key, actor=actor,
                                   server_halted=server_halted, now=now)
        intents = _load_intents(cfg)
        intents[key] = dict(response)
        _save_intents(cfg, intents)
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

    broker = _paper_broker(cfg)
    store = Store(cfg)
    store.roll_day()
    ctx = engine_context(cfg)
    spool = Spool(cfg)
    snapshot_mode = str(ctx.get("mode") or "").strip().lower()
    if snapshot_mode and snapshot_mode != "paper":
        return _reject("LIVE_FORBIDDEN", f"Engine mode is {snapshot_mode}, not paper.")

    if server_halted or store.state.halted or ctx["kill_switch"] or spool.halt_reason():
        return _reject("KILL_SWITCH", "Core kill switch or halt is active; intent refused.")

    open_map = store.open_positions()
    broker_rows = _broker_open_rows(broker)
    if action == "close":
        if not open_map and not broker_rows:
            return _reject("NO_POSITION", "No open paper position to close.")
        meta_for_symbol = store.get_open(symbol)
        broker_pos = broker.position(symbol) if hasattr(broker, "position") else None
        if meta_for_symbol is None and broker_pos is None:
            available = []
            for k, m in open_map.items():
                available.append(str((m or {}).get("symbol") or k))
            for k, p in broker_rows.items():
                available.append(str((p or {}).get("symbol") or k))
            avail = ", ".join(sorted({x for x in available if x})) or "unknown"
            return _reject("INVALID_INTENT", f"Open position symbol is {avail}.")
        mark_symbol = symbol
    else:
        mark_symbol = symbol
    resolved = resolve_mark(cfg, mark_symbol, ctx)
    mark = resolved["price"] if resolved["fresh"] else None

    if mark is not None:
        guard_account = Account(
            equity=float(store.state.equity),
            start_of_day_equity=float(store.state.start_of_day_equity),
            peak_equity=float(store.state.peak_equity),
            daily_loss_limit=float(cfg.daily_loss_limit),
            total_loss_limit=float(cfg.total_loss_limit),
            halted=bool(store.state.halted),
        )
        ks = KillSwitch(guard_account)
        ks.update_equity(float(_equity_after(
            broker, store, {mark_symbol: mark})))
        if ks.active:
            reason_halt = (f"trader intent guard: daily_loss={store.state.daily_loss():.2%} "
                           f"drawdown={store.state.total_drawdown():.2%}")
            store.halt(reason_halt)
            spool.set_halt(reason_halt)
            return _reject("KILL_SWITCH", "Core kill switch or halt is active; intent refused.")

    if mark is None or mark <= 0 or not resolved["fresh"]:
        return _reject("STALE_DATA", f"Market data for {mark_symbol} is missing or stale; intent refused.")

    if action == "open":
        return _open_position(cfg, body, broker=broker, store=store, spool=spool,
                              ctx=ctx, mark=mark, key=key, actor=actor,
                              symbol=symbol, side=side, size=size, stop=stop,
                              target=target, entry_req=entry_req, technique_id=technique_id,
                              strategy_id=strategy_id, reason=reason, now=now)
    return _close_position(cfg, body, broker=broker, store=store, spool=spool,
                           ctx=ctx, mark=mark, key=key, actor=actor,
                           symbol=symbol, side=side, size=size,
                           technique_id=technique_id, strategy_id=strategy_id,
                           reason=reason, now=now)


def _open_position(cfg: LiveConfig, body: dict, *, broker, store, spool, ctx,
                   mark: float, key: str, actor: str, symbol: str, side: str,
                   size: float, stop: Optional[float], target: Optional[float],
                   entry_req: Optional[float], technique_id: str, strategy_id: str,
                   reason: str, now: float) -> dict:
    open_map = store.open_positions()
    broker_rows = _broker_open_rows(broker)
    if store.get_open(symbol) is not None or symbol in broker_rows:
        return _reject("POSITION_EXISTS",
                       f"Symbol {symbol} already has an open position; close it first.")
    pos_for_symbol = broker.position(symbol) if hasattr(broker, "position") else None
    if pos_for_symbol is not None:
        return _reject("POSITION_EXISTS",
                       f"Symbol {symbol} already has an open position; close it first.")
    if max(len(open_map), len(broker_rows)) >= max_positions():
        return _reject("MAX_POSITIONS",
                       f"max_positions_reached: maximum open positions ({max_positions()}) reached.")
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

    equity = _equity_after(broker, store, {symbol: mark})
    st = store.state
    rl = RiskLimits()
    if st.trades_today >= int(cfg.max_trades_day):
        return _reject("RISK_LIMIT", f"Daily trade cap reached ({cfg.max_trades_day}).")
    if st.last_trade_ts and (now - float(st.last_trade_ts)) < float(cfg.cooldown_sec):
        return _reject("RISK_LIMIT", f"Cooldown active ({cfg.cooldown_sec}s after last trade).")
    notional = size * exec_price
    if notional < float(rl.min_notional_usd):
        return _reject("RISK_LIMIT", f"Notional {notional:.2f} is below minimum {rl.min_notional_usd:.2f}.")
    max_symbol_notional = equity * float(cfg.max_position_fraction)
    if notional > max_symbol_notional:
        return _reject("RISK_LIMIT", f"Notional {notional:.2f} exceeds max position {max_symbol_notional:.2f}.")
    max_exposure_notional = equity * float(rl.max_symbol_exposure_pct)
    if notional > max_exposure_notional:
        return _reject("RISK_LIMIT", f"Notional {notional:.2f} exceeds symbol exposure cap {max_exposure_notional:.2f}.")
    risk = size * abs(exec_price - stop)
    risk_cap = equity * float(cfg.risk_per_trade)
    if risk > risk_cap:
        return _reject("RISK_LIMIT", f"Trade risk {risk:.2f} exceeds per-trade cap {risk_cap:.2f}.")

    order_side = Side.BUY if side == "buy" else Side.SELL
    order = Order(symbol=symbol, side=order_side, quantity=size,
                  price=exec_price, maker=True)
    try:
        order = broker.submit(order)
    except (LiveError, ValueError) as exc:
        return _reject("RISK_LIMIT", f"Paper broker rejected the order: {exc}")

    order_id = f"trd-{int(now * 1000)}-{uuid.uuid4().hex[:8]}"
    prop = Proposal(scout="trader_api", side=order_side, symbol=symbol,
                    entry=exec_price, stop=stop,
                    target=float(target) if target is not None else 0.0,
                    rationale=reason or "trader intent", confidence=0.5)
    Tracker(cfg, store, broker).register(prop, order, order_id, strategy_id or None,
                                              technique=technique_id or None)
    store.note_trade_opened(now)
    store.mark(_equity_after(broker, store, {symbol: mark}))
    store.save()
    try:
        spool.put("orders", {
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
        "actor": actor, "source": "trader_api",
    })
    return {
        "ok": True, "accepted": True, "order_id": order_id,
        "message": "Paper open accepted.",
        "action": "open", "symbol": symbol, "side": side,
        "size": size, "entry": exec_price, "stop": stop, "target": target,
        "technique_id": technique_id,
    }


def _close_position(cfg: LiveConfig, body: dict, *, broker, store, spool, ctx,
                    mark: float, key: str, actor: str, symbol: str, side: str,
                    size: float, technique_id: str, strategy_id: str,
                    reason: str, now: float) -> dict:
    meta = store.get_open(symbol) or {}
    bpos = broker.position(symbol) if hasattr(broker, "position") else None
    if bpos is None:
        if abs(broker.qty) <= 1e-12:
            return _reject("NO_POSITION", "No open paper position to close.")
        bpos = broker.position()
    if bpos is None or abs(float(bpos.get("qty", 0.0))) <= 1e-12:
        return _reject("NO_POSITION", "No open paper position to close.")
    qty_signed = float(bpos.get("qty", 0.0))
    pos_symbol = str(meta.get("symbol") or bpos.get("symbol") or symbol or cfg.symbol)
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
    open_entry = float(bpos.get("entry") or meta.get("entry") or 0.0)
    open_opened = meta.get("opened") or bpos.get("opened") or now
    open_side = str(meta.get("side") or ("BUY" if qty_signed > 0 else "SELL")).upper()
    stop_val = float(meta.get("stop") or 0.0)
    target_val = float(meta.get("target") or 0.0)
    risk_unit = float(meta.get("risk") or abs(open_entry - stop_val) * open_qty or 1e-9)

    try:
        try:
            pnl = float(broker.close(open_qty, mark, reason or "trader_close",
                                     symbol=pos_symbol))
        except TypeError:
            pnl = float(broker.close(open_qty, mark, reason or "trader_close"))
    except (LiveError, ValueError) as exc:
        return _reject("RISK_LIMIT", f"Paper broker close failed: {exc}")
    broker.record_trade(pnl)
    trade = ClosedTrade(
        id=str(meta.get("id") or f"close-{int(now * 1000)}"),
        symbol=pos_symbol, side=open_side, qty=open_qty,
        entry=open_entry, exit=float(mark), stop=stop_val, target=target_val,
        opened=float(open_opened), closed=now,
        r_multiple=round(pnl / max(1e-9, risk_unit), 4),
        pnl=round(pnl, 6), fee=0.0,
        reason=reason or "trader_close",
    )
    store.add_closed(trade)
    store.remove_open(pos_symbol)
    store.mark(_equity_after(broker, store))
    store.save()
    order_id = f"trd-close-{int(now * 1000)}-{uuid.uuid4().hex[:8]}"
    try:
        spool.put("outcomes", {
            "scout": "trader_api", "correct": pnl > 0, "pnl": pnl,
            "r": trade.r_multiple, "reason": trade.reason,
            "strategy": meta.get("strategy") or (strategy_id or None),
        })
    except Exception:
        pass
    journal = DiskJournal(cfg, "alpha")
    journal.append("closed", {
        "id": trade.id, "reason": trade.reason, "pnl": pnl,
        "r": trade.r_multiple, "strategy": meta.get("strategy") or (strategy_id or None),
        "symbol": pos_symbol, "side": open_side, "qty": open_qty,
        "entry": open_entry, "exit": float(mark),
        "technique_id": technique_id, "idempotency_key": key,
        "actor": actor, "source": "trader_api",
    })
    return {
        "ok": True, "accepted": True, "order_id": order_id,
        "message": "Paper close accepted.",
        "action": "close", "symbol": pos_symbol, "side": side,
        "size": open_qty, "exit": float(mark), "pnl": pnl,
        "technique_id": technique_id,
    }
