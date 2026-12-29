"""Read-only Forex paper dashboard data.

This module reads only the separate Forex paper files and never touches the
crypto account, ledger, broker, journal or spool:

  var/live_state_forex.json      Forex ledger (Store for Forex symbols)
  var/broker_forex_paper.json    Forex paper broker state
  var/trades_forex.jsonl         Forex closed trades (fallback source)
  var/spool_forex/               Forex spool: HALT, proposals, events
  var/journal/*_forex.jsonl      Forex journal: fx_quote records

Missing files are reported as None/empty lists. No number is invented.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, List, Optional
from urllib.parse import urlparse

from .config import LiveConfig
from .instruments import infer_market, normalize_symbol

_ENV_FLAG = "BLACKBIRD_FOREX_ENABLED"
_ENV_BALANCE = "BLACKBIRD_FOREX_BALANCE"
_TRUTHY = ("1", "true", "yes", "y", "on")


def _read_json(path: Path) -> Optional[dict]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _read_jsonl(path: Path) -> List[dict]:
    if not path.exists():
        return []
    out: List[dict] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except (ValueError, json.JSONDecodeError):
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def _as_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _round(value: Optional[float], digits: int = 4) -> Optional[float]:
    return round(float(value), digits) if value is not None else None


def forex_enabled(cfg: LiveConfig) -> bool:
    """Enable flag from BLACKBIRD_FOREX_ENABLED, then config value."""
    raw = os.environ.get(_ENV_FLAG)
    if raw not in (None, ""):
        return str(raw).strip().lower() in _TRUTHY
    return bool(getattr(cfg, "forex_enabled", False))


def forex_budget(cfg: LiveConfig) -> float:
    """Forex paper budget in USD; independent from the main balance."""
    raw = os.environ.get(_ENV_BALANCE)
    if raw not in (None, ""):
        value = _as_float(raw)
        if value is not None and value > 0:
            return value
    return float(getattr(cfg, "forex_balance", 100.0))


def _configured_forex_symbols(cfg: LiveConfig) -> List[str]:
    symbols: List[str] = []
    try:
        raw_symbols = cfg.normalized_symbols()
    except Exception:
        raw_symbols = [getattr(cfg, "symbol", "")]
    for item in raw_symbols or []:
        symbol = normalize_symbol(item)
        if symbol and infer_market(symbol) == "forex" and symbol not in symbols:
            symbols.append(symbol)
    return symbols


def _today_utc(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


def _closed_day(trade: dict) -> str:
    ts = _as_float(trade.get("closed"))
    if not ts or ts <= 0:
        return ""
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def _normalize_trade(trade: dict) -> dict:
    return {
        "id": str(trade.get("id") or ""),
        "symbol": str(trade.get("symbol") or ""),
        "side": str(trade.get("side") or ""),
        "qty": _as_float(trade.get("qty")),
        "entry": _as_float(trade.get("entry")),
        "exit": _as_float(trade.get("exit")),
        "stop": _as_float(trade.get("stop")),
        "target": _as_float(trade.get("target")),
        "opened": _as_float(trade.get("opened")),
        "closed": _as_float(trade.get("closed")),
        "r_multiple": _as_float(trade.get("r_multiple")),
        "pnl": _as_float(trade.get("pnl")),
        "fee": _as_float(trade.get("fee")),
        "reason": str(trade.get("reason") or ""),
    }


def _proposal_levels(spool_root: Path, symbol: str, side: str,
                     entry: Optional[float]) -> dict:
    """Find stop/target from the newest Forex proposal matching the position."""
    proposals_dir = spool_root / "proposals"
    if not proposals_dir.exists():
        return {}
    rows: List[dict] = []
    for path in proposals_dir.glob("*.json"):
        item = _read_json(path)
        if not item:
            continue
        rows.append(item)
    rows.sort(key=lambda x: _as_float(x.get("ts")) or 0.0, reverse=True)
    want_symbol = normalize_symbol(symbol)
    want_side = str(side or "").upper()
    fallback: dict = {}
    for item in rows:
        item_symbol = normalize_symbol(item.get("symbol"))
        item_side = str(item.get("side") or "").upper()
        if want_symbol and item_symbol and item_symbol != want_symbol:
            continue
        if want_side and item_side and item_side != want_side:
            continue
        stop = _as_float(item.get("stop"))
        target = _as_float(item.get("target"))
        if not fallback:
            fallback = {"stop": stop, "target": target}
        item_entry = _as_float(item.get("entry"))
        if (entry is not None and item_entry is not None
                and abs(item_entry - entry) <= max(1e-9, abs(entry) * 1e-4)):
            return {"stop": stop, "target": target}
    return fallback


def _fx_quote_payloads(var_dir: Path):
    """Yield fx_quote payload dicts from Forex journals only (*_forex.jsonl)."""
    journal_dir = var_dir / "journal"
    if not journal_dir.exists():
        return
    files = sorted(
        (p for p in journal_dir.glob("*_forex.jsonl") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
    )
    for path in files:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except (ValueError, json.JSONDecodeError):
                continue
            if not isinstance(entry, dict) or entry.get("kind") != "fx_quote":
                continue
            payload = entry.get("payload")
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except (ValueError, json.JSONDecodeError):
                    continue
            if isinstance(payload, dict):
                yield payload


def _quote_from_payload(payload: dict) -> dict:
    return {
        "symbol": str(payload.get("symbol") or ""),
        "bid": _as_float(payload.get("bid")),
        "ask": _as_float(payload.get("ask")),
        "mid": _as_float(payload.get("mid")),
        "spread_bps": _as_float(payload.get("spread_bps")),
        "source": payload.get("source"),
        "quality": payload.get("quality"),
        "timestamp": payload.get("timestamp"),
        "age_seconds": _as_float(payload.get("age_seconds")),
        "commission_model": payload.get("commission_model"),
    }


def _last_fx_quote(var_dir: Path) -> Optional[dict]:
    """Newest fx_quote payload from Forex journals only (*_forex.jsonl)."""
    quote: Optional[dict] = None
    for payload in _fx_quote_payloads(var_dir):
        quote = _quote_from_payload(payload)
    return quote


def _latest_fx_quotes(var_dir: Path) -> List[dict]:
    """Latest fx_quote per symbol, in first-seen order, from Forex journals."""
    by_symbol: dict = {}
    order: List[str] = []
    for payload in _fx_quote_payloads(var_dir):
        quote = _quote_from_payload(payload)
        symbol = normalize_symbol(quote["symbol"])
        if not symbol:
            continue
        if symbol not in by_symbol:
            order.append(symbol)
        by_symbol[symbol] = quote
    return [by_symbol[s] for s in order]


def _journal_fx_symbols(var_dir: Path) -> List[str]:
    """Forex symbols seen in fx_quote records of Forex journals only."""
    journal_dir = var_dir / "journal"
    if not journal_dir.exists():
        return []
    out: List[str] = []
    for path in sorted(journal_dir.glob("*_forex.jsonl")):
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except (ValueError, json.JSONDecodeError):
                continue
            if not isinstance(entry, dict) or entry.get("kind") != "fx_quote":
                continue
            payload = entry.get("payload")
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except (ValueError, json.JSONDecodeError):
                    continue
            if not isinstance(payload, dict):
                continue
            symbol = normalize_symbol(payload.get("symbol"))
            if symbol and infer_market(symbol) == "forex" and symbol not in out:
                out.append(symbol)
    return out


def _spool_symbols(spool_root: Path) -> List[str]:
    out: List[str] = []
    proposals_dir = spool_root / "proposals"
    if proposals_dir.exists():
        for path in proposals_dir.glob("*.json"):
            item = _read_json(path)
            if not item:
                continue
            symbol = normalize_symbol(item.get("symbol"))
            if symbol and infer_market(symbol) == "forex" and symbol not in out:
                out.append(symbol)
    return out


def build_forex_overview(cfg: Optional[LiveConfig] = None,
                         var_dir: Optional[Path] = None,
                         now: Optional[float] = None) -> dict:
    """Build the read-only Forex tab payload from Forex-only files."""
    cfg = cfg or LiveConfig.from_env()
    var_dir = Path(var_dir) if var_dir is not None else Path(cfg.var_dir)
    now = float(now if now is not None else time.time())

    state_path = var_dir / "live_state_forex.json"
    broker_path = var_dir / "broker_forex_paper.json"
    trades_path = var_dir / "trades_forex.jsonl"
    spool_root = var_dir / "spool_forex"

    state = _read_json(state_path)
    broker = _read_json(broker_path)
    state_present = state is not None
    broker_present = broker is not None
    state = state or {}
    broker = broker or {}

    enabled = forex_enabled(cfg)
    budget = forex_budget(cfg)

    configured_symbols = _configured_forex_symbols(cfg)
    observed_symbols: List[str] = []
    broker_symbol = normalize_symbol(broker.get("symbol"))
    if broker_symbol and infer_market(broker_symbol) == "forex":
        observed_symbols.append(broker_symbol)
    for symbol in _spool_symbols(spool_root):
        if symbol not in observed_symbols:
            observed_symbols.append(symbol)
    for symbol in _journal_fx_symbols(var_dir):
        if symbol not in observed_symbols:
            observed_symbols.append(symbol)
    symbols = list(configured_symbols)
    for symbol in observed_symbols:
        if symbol not in symbols:
            symbols.append(symbol)

    # Forex ledger (separate file live_state_forex.json).
    equity = _as_float(state.get("equity")) if state_present else None
    start_of_day = (_as_float(state.get("start_of_day_equity"))
                    if state_present else None)
    peak = _as_float(state.get("peak_equity")) if state_present else None
    daily_loss: Optional[float] = None
    if equity is not None and start_of_day and start_of_day > 0:
        daily_loss = max(0.0, (start_of_day - equity) / start_of_day)
    drawdown: Optional[float] = None
    if equity is not None and peak and peak > 0:
        drawdown = max(0.0, (peak - equity) / peak)

    # Forex broker file (separate file broker_forex_paper.json).
    cash = _as_float(broker.get("cash")) if broker_present else None
    fees_total = _as_float(broker.get("fees")) if broker_present else None
    swaps_total = _as_float(broker.get("swaps")) if broker_present else None

    # Closed Forex trades: ledger list first, then trades_forex.jsonl fallback.
    closed_raw: List[dict] = []
    if isinstance(state.get("closed"), list):
        closed_raw = [t for t in state["closed"] if isinstance(t, dict)]
    if not closed_raw:
        closed_raw = _read_jsonl(trades_path)
    closed = [_normalize_trade(t) for t in closed_raw]
    closed.sort(key=lambda t: t.get("closed") or 0.0, reverse=True)

    today = _today_utc(now)
    today_trades = [t for t in closed if _closed_day(t) == today]
    realized_pnl_today = sum((t.get("pnl") or 0.0) for t in today_trades)
    fees_today = sum((t.get("fee") or 0.0) for t in today_trades)
    trades_today = _as_float(state.get("trades_today")) if state_present else None
    if trades_today is None:
        trades_today = float(len(today_trades))

    # Forex halt: state ledger and separate spool_forex/HALT.
    spool_halt = ""
    halt_file = spool_root / "HALT"
    if halt_file.exists():
        try:
            spool_halt = halt_file.read_text(encoding="utf-8").strip()
        except OSError:
            spool_halt = ""
    state_halted = bool(state.get("halted", False)) if state_present else False
    state_halt_reason = str(state.get("halt_reason") or "") if state_present else ""
    halted = bool(spool_halt) or state_halted
    halt_reason = spool_halt or state_halt_reason

    # Open Forex position: broker qty/entry plus proposal stop/target.
    open_position: Optional[dict] = None
    broker_qty = _as_float(broker.get("qty")) if broker_present else None
    if broker_qty is not None and abs(broker_qty) > 0:
        side = "BUY" if broker_qty > 0 else "SELL"
        symbol = broker_symbol or (symbols[0] if symbols else "")
        entry = _as_float(broker.get("entry"))
        levels = _proposal_levels(spool_root, symbol, side, entry)
        state_open = state.get("open") if isinstance(state.get("open"), dict) else {}
        stop = _as_float(state_open.get("stop"))
        target = _as_float(state_open.get("target"))
        if stop is None:
            stop = levels.get("stop")
        if target is None:
            target = levels.get("target")
        open_position = {
            "symbol": symbol,
            "side": side,
            "qty": _round(abs(broker_qty), 6),
            "entry": _round(entry, 6),
            "stop": _round(stop, 6),
            "target": _round(target, 6),
            "opened": _as_float(broker.get("opened")),
        }

    last_quote = _last_fx_quote(var_dir)
    latest_quotes = _latest_fx_quotes(var_dir)
    # Feed freshness is read from the Forex engine status, then the shared
    # price-feed status; the quote timestamp is the final fallback.
    fx_status_path = var_dir / "engine_status_forex.json"
    engine_status = _read_json(fx_status_path) if fx_status_path.exists() else {}
    prices_status_path = (var_dir / "feed_prices_status.json")
    prices_status = _read_json(prices_status_path) if prices_status_path.exists() else {}
    feed_last_update = (engine_status.get("feed_last_update_time")
                        or (prices_status.get("last_update") if prices_status else None)
                        or (last_quote.get("timestamp") if last_quote else None))
    feed_stale = engine_status.get("feed_stale")
    if feed_stale is None and prices_status:
        feed_stale = prices_status.get("stale")
    if feed_stale is None and feed_last_update:
        try:
            from datetime import datetime
            ts = datetime.fromisoformat(
                str(feed_last_update).replace("Z", "+00:00")).timestamp()
            feed_stale = (now - ts) > float(prices_status.get("stale_after_sec") or 600)
        except ValueError:
            feed_stale = None
    feed_source = (engine_status.get("feed_source")
                   or (last_quote.get("source") if last_quote else None))

    if not enabled:
        waiting_reason = "forex_disabled"
    elif not symbols:
        waiting_reason = "waiting_for_forex_symbol"
    elif last_quote is None:
        waiting_reason = "waiting_for_live_quote"
    else:
        waiting_reason = None

    recent_trades = []
    for trade in closed[:20]:
        item = dict(trade)
        item["reason"] = trade.get("reason") or ""
        recent_trades.append(item)

    return {
        "ok": True,
        "paper_only": True,
        "source": "forex-paper",
        "generated_at": now,
        "enabled": bool(enabled),
        "enabled_env": _ENV_FLAG,
        "enabled_raw": os.environ.get(_ENV_FLAG, "1" if enabled else "0"),
        "budget": _round(budget, 2),
        "budget_env": _ENV_BALANCE,
        "equity": _round(equity, 4),
        "cash": _round(cash, 4),
        "start_of_day_equity": _round(start_of_day, 4),
        "peak_equity": _round(peak, 4),
        "daily_loss": _round(daily_loss, 6),
        "drawdown": _round(drawdown, 6),
        "limits": {
            "daily_loss_limit": float(getattr(cfg, "daily_loss_limit", 0.04)),
            "total_loss_limit": float(getattr(cfg, "total_loss_limit", 0.12)),
            "max_trades_day": int(getattr(cfg, "max_trades_day", 30)),
            "risk_per_trade": float(getattr(cfg, "risk_per_trade", 0.005)),
            "max_position_fraction": float(getattr(cfg, "max_position_fraction", 0.20)),
            "forex_leverage": float(getattr(cfg, "forex_leverage", 50.0)),
            "forex_spread_bps": float(getattr(cfg, "forex_spread_bps", 8.0)),
            "commission_model": getattr(cfg, "forex_commission_model", ""),
        },
        "trades_today": int(trades_today) if trades_today is not None else 0,
        "realized_pnl_today": _round(realized_pnl_today, 6),
        "fees_today": _round(fees_today, 6),
        "fees_total": _round(fees_total, 6),
        "swaps_total": _round(swaps_total, 6),
        "halted": bool(halted),
        "halt_reason": halt_reason,
        "halt_sources": {
            "ledger_halted": bool(state_halted),
            "ledger_reason": state_halt_reason,
            "spool_halted": bool(spool_halt),
            "spool_reason": spool_halt,
        },
        "open_position": open_position,
        "recent_trades": recent_trades,
        "symbols": symbols,
        "configured_symbols": configured_symbols,
        "observed_symbols": observed_symbols,
        "last_quote": last_quote,
        "quotes": latest_quotes,
        "feed_source": feed_source,
        "feed_last_update_time": feed_last_update,
        "feed_stale": feed_stale,
        "feed_last_error": engine_status.get("feed_last_error"),
        "feed_status": {
            "flavor": engine_status.get("feed") or (prices_status.get("timeframe") if prices_status else None),
            "source": feed_source,
            "last_update_time": feed_last_update,
            "stale": feed_stale,
            "last_error": engine_status.get("feed_last_error"),
            "sources": engine_status.get("feed_sources"),
        },
        "waiting_reason": waiting_reason,
        "data_available": bool(
            state_present or broker_present or closed or last_quote),
        "paths": {
            "ledger": "live_state_forex.json",
            "broker": "broker_forex_paper.json",
            "trades": "trades_forex.jsonl",
            "spool": "spool_forex",
            "journal": "journal/*_forex.jsonl",
        },
    }


def install_dashboard_patch() -> None:
    """Add GET /api/forex and /api/forex/overview to the existing handler.

    Called once when the server imports blackbird.orgs (after Handler is
    defined). It uses the same session/auth checks as the other data APIs and
    only returns the separate Forex paper payload.
    """
    from .. import server as _server

    handler_cls = _server.Handler
    if getattr(handler_cls, "_forex_dashboard_patched", False):
        return
    orig_get = handler_cls._get

    def _forex_get(self):  # noqa: N802 - handler method replacement
        try:
            path = urlparse(getattr(self, "path", "") or "").path
        except Exception:
            path = ""
        if path not in ("/api/forex", "/api/forex/overview"):
            return orig_get(self)
        try:
            token = self._access_login(self._cookie_token())
            decision = _server.ACCESS.decide(
                self._remote_addr(), self.headers, path, token=token)
            if not decision.allowed:
                self._json({"ok": False, "error": decision.reason},
                           decision.status_code)
                return
            session = _server.ACCESS.get_session(token)
            if not session:
                self._json({"ok": False, "error": "احراز هویت سازمانی لازم است"}, 401)
                return
            self._json(build_forex_overview(cfg=_server.CFG))
        except Exception:
            self._json({"ok": False, "error": "خطای داخلی سرور"}, 500)

    handler_cls._get = _forex_get
    handler_cls._forex_dashboard_patched = True
