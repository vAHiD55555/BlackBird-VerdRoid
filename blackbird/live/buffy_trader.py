"""Buffy trader — slow-timeframe external decisions for BlackBird (paper only).

Buffy (the assistant) writes trade intents to a JSON file after a closed 1H/4H
candle.  The engine applies them with the same hard checks as the rest of the
system and places entry + stop + target together, so a late reply can never
leave a position unprotected.  Exactly one use per intent.

File (env BLACKBIRD_BUFFY_INTENTS, default <var_dir>/buffy_intents.json):
  {"intents": [{"id", "created", "expire", "symbol", "side", "entry",
                "stop", "target", "note"}]}

Flag: BLACKBIRD_BUFFY_TRADER=1
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Optional

from .costs import DEFAULT_MAKER_FEE, DEFAULT_SLIPPAGE, DEFAULT_TAKER_FEE

MAX_ENTRY_DEV = 0.01      # entry must be within 1% of the live price
HARD_MAX_RISK_PCT = 1.0   # price distance entry->stop, percent (sanity only)


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or "").strip() or default


def enabled(cfg: Any = None) -> bool:
    """Explicit flag wins. With no flag, active only while an intents file exists."""
    flag = _env("BLACKBIRD_BUFFY_TRADER").lower()
    if flag in ("1", "true", "yes", "y", "on"):
        return True
    if flag in ("0", "false", "no", "off", "n"):
        return False
    if cfg is None:
        return False
    try:
        return intents_path(cfg).exists()
    except OSError:
        return False


def intents_path(cfg: Any) -> Path:
    raw = _env("BLACKBIRD_BUFFY_INTENTS")
    if raw:
        return Path(raw).expanduser()
    var_dir = getattr(cfg, "var_dir", None)
    base = Path(var_dir) if var_dir else Path("var")
    return base / "buffy_intents.json"


def journal_path(cfg: Any) -> Path:
    var_dir = getattr(cfg, "var_dir", None)
    base = Path(var_dir) if var_dir else Path("var")
    return base / "journal" / "buffy_trader.jsonl"


def _log(cfg: Any, record: dict) -> None:
    try:
        target = journal_path(cfg)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **record},
                                ensure_ascii=False) + "\n")
    except OSError:
        pass


def _load(cfg: Any) -> dict:
    try:
        raw = json.loads(intents_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"intents": []}
    if not isinstance(raw, dict) or not isinstance(raw.get("intents"), list):
        return {"intents": []}
    return raw


def _save(doc: dict, cfg: Any) -> None:
    try:
        target = intents_path(cfg)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        pass


def _num(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out > 0 else None


def net_target_pct(side: str, entry: float, target: float) -> float:
    """Profit at target after real costs, as a fraction of entry notional."""
    entry_cost = DEFAULT_TAKER_FEE + DEFAULT_SLIPPAGE
    exit_cost = DEFAULT_MAKER_FEE
    if side.upper() == "BUY":
        gross = (target - entry) / entry
    else:
        gross = (entry - target) / entry
    return gross - entry_cost - exit_cost


def check(intent: dict, cfg: Any, price: float, now: float,
          stock: list[str]) -> tuple[bool, str]:
    """Hard checks only. Returns (ok, reason)."""
    symbols = [str(s) for s in (getattr(cfg, "symbols", None) or [getattr(cfg, "symbol", "")])]
    symbol = str(intent.get("symbol") or "")
    side = str(intent.get("side") or "").upper()
    entry = _num(intent.get("entry"))
    stop = _num(intent.get("stop"))
    target = _num(intent.get("target"))
    try:
        expire = float(intent.get("expire") or 0)
    except (TypeError, ValueError):
        expire = 0.0
    if intent.get("used_at"):
        return False, "already_used"
    if not expire or now > expire:
        return False, "expired"
    if symbol not in symbols:
        return False, "symbol_not_allowed"
    if side not in ("BUY", "SELL"):
        return False, "bad_side"
    if entry is None or stop is None or target is None:
        return False, "bad_numbers"
    if side == "BUY" and not (stop < entry < target):
        return False, "bad_sides"
    if side == "SELL" and not (target < entry < stop):
        return False, "bad_sides"
    if price <= 0:
        return False, "no_price"
    if abs(price - entry) / price > MAX_ENTRY_DEV:
        return False, "far_from_price"
    risk_pct = abs(entry - stop) / entry * 100.0
    if risk_pct > HARD_MAX_RISK_PCT:
        return False, "stop_too_wide"
    if net_target_pct(side, entry, target) <= 0:
        return False, "fees_eat_profit"
    if symbol in stock:
        return False, "symbol_open"
    return True, ""


def propose(cfg: Any, feed: Any, *, equity: float = 0.0):
    """Return (Proposal or None, reason). Applies at most one intent per call."""
    from ..models import Proposal, Side

    doc = _load(cfg)
    intents = doc.get("intents") or []
    if not intents:
        return None, "buffy_no_intent"
    now = time.time()
    chosen = None
    reason = "buffy_no_intent"
    for intent in list(intents):
        # each engine pass handles one symbol: only its own intent.
        if str(intent.get("symbol") or "") != str(getattr(cfg, "symbol", "")):
            continue
        try:
            price = float(feed.market(cfg.symbol).price)
        except Exception:
            price = 0.0
        ok, why = check(intent, cfg, price, now, [])
        if ok:
            chosen = (intent, price)
            break
        reason = why or reason
    if chosen is None:
        _log(cfg, {"kind": "skip", "reason": reason})
        return None, reason
    intent, price = chosen
    side = Side.BUY if str(intent["side"]).upper() == "BUY" else Side.SELL
    entry = _num(intent.get("entry")) or price
    stop = _num(intent.get("stop"))
    target = _num(intent.get("target"))
    note = str(intent.get("note") or "")[:200]
    intent_id = str(intent.get("id") or "")
    prop = Proposal(
        scout="buffy", side=side, symbol=str(intent["symbol"]),
        entry=round(float(entry), 6), stop=round(float(stop), 6),
        target=round(float(target), 6),
        rationale=f"Buffy slow-timeframe intent {intent_id}: {note}",
        confidence=float(intent.get("confidence") or 0.6))
    intent["used_at"] = now
    _save(doc, cfg)
    _log(cfg, {"kind": "accept", "id": intent_id, "symbol": prop.symbol,
               "side": str(prop.side), "entry": prop.entry, "stop": prop.stop,
               "target": prop.target, "price": price, "equity": equity})
    return prop, ""
