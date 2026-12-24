"""Free-rein mode: the model trades on its own judgment (paper only).

vAHiD, 2026-12-23: suspend the sub-rules for a while; tell the model only the
principles and the goal; let it work until it makes 3 calculation errors.
After 3 errors stop trading and let the Workers AI advisor tell it its
weaknesses; from then on it trades together with the advisor until it has 3
wins in a row.  Hard safety checks (real price sanity, stop/target sides,
cost covered, risk cap, one position, paper only) always stay outside the
model.  Flag: BLACKBIRD_FREE_REIN=1.  Separate state per account (crypto /
forex); the forex account ($100) never mixes with crypto ($1000).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Optional

from . import gemini_onduty as go

ERROR_LIMIT = 3
WINS_NEEDED = 3
MAX_ENTRY_DEV = 0.02      # entry must be within 2% of the live price
MAX_RISK_PCT = 0.5        # risk cap per trade (percent of equity)
ROUND_TRIP_COST = 0.0022  # Bybit VIP0 taker + slip
MAX_HISTORY = 30          # closed trades kept for the learning loop
MAX_LESSONS = 6           # short lessons fed back into the prompt
LESSON_EVERY = 5          # refresh lessons after this many closed trades


def _env(key: str, default: str = "") -> str:
    return (os.environ.get(key) or "").strip() or default


def enabled() -> bool:
    return _env("BLACKBIRD_FREE_REIN").lower() in ("1", "true", "yes", "y", "on")


def error_limit() -> int:
    try:
        return max(1, int(_env("BLACKBIRD_FREE_REIN_ERROR_LIMIT", str(ERROR_LIMIT))))
    except ValueError:
        return ERROR_LIMIT


def wins_needed() -> int:
    try:
        return max(1, int(_env("BLACKBIRD_FREE_REIN_WINS", str(WINS_NEEDED))))
    except ValueError:
        return WINS_NEEDED


def training_enabled() -> bool:
    """Learn from closed trades (off with BLACKBIRD_MODEL_TRAINING=0)."""
    return _env("BLACKBIRD_MODEL_TRAINING", "1").lower() not in (
        "0", "false", "no", "off", "n")


def market_of(cfg: Any) -> str:
    bro = str(getattr(cfg, "broker", "") or "").lower()
    return "forex" if bro == "forex_paper" else "crypto"


def _base_dir(cfg: Any) -> Path:
    var_dir = getattr(cfg, "var_dir", None)
    base = Path(var_dir) if var_dir else Path("var")
    return base / "journal"


def state_path(cfg: Any) -> Path:
    raw = _env("BLACKBIRD_FREE_REIN_STATE")
    if raw:
        return Path(raw).expanduser()
    return _base_dir(cfg) / f"model_free_{market_of(cfg)}.json"


def journal_path(cfg: Any) -> Path:
    raw = _env("BLACKBIRD_FREE_REIN_JOURNAL")
    if raw:
        return Path(raw).expanduser()
    return _base_dir(cfg) / f"model_free_{market_of(cfg)}.jsonl"


def _default_state() -> dict:
    return {
        "mode": "free_rein", "errors": 0, "consecutive_wins": 0,
        "advisor_feedback": "", "last_errors": [], "advisor_reviews": 0,
        "advisor_rejects": 0, "opened": 0, "updated": 0,
        "history": [], "lessons": [], "lessons_at": 0,
        "closed_trades": 0, "loss_streak": 0, "pending_trade": None,
    }


def _load(cfg: Any) -> dict:
    state = _default_state()
    try:
        raw = json.loads(state_path(cfg).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            state.update(raw)
    except (OSError, ValueError):
        pass
    if state.get("mode") not in ("free_rein", "advisor_supervised", "stopped"):
        state["mode"] = "free_rein"
    return state


def _save(state: dict, cfg: Any) -> None:
    state["updated"] = time.time()
    try:
        target = state_path(cfg)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        pass


def _journal(record: dict, cfg: Any) -> None:
    try:
        target = journal_path(cfg)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass


PROMPT = """You are the trader of BlackBird in free-rein mode (paper money only).
You decide alone, using your own knowledge of the market. Only the principles below are binding; the small strategy rules are suspended for now.

PRINCIPLES (never break):
- Paper only. Never invent prices, positions or news.
- Markets: {market_text}. Long and short.
- One position per account at a time.
- Every trade must have an entry, a stop and a target.
- Risk at most 0.5% of equity per trade.
- Expected profit must be bigger than the round-trip cost (about 0.22%).
- Do not trade if data looks stale or wrong.
GOAL: make the most profit with the fewest errors, using what you know about how this market moves.
{training}
You keep your own notebook of lessons (shown below when you have any). Use it. You may add one short lesson to it in the "memory" field.

Answer with ONE strict JSON object and nothing else:
{{"action":"TRADE" or "NO_TRADE","symbol":"<one allowed symbol>","side":"BUY" or "SELL","entry":number,"stop":number,"target":number,"risk_pct":number,"reason":"<short>","memory":"<new lesson to self, or empty>"}}

MARKET:
{summary}
"""


def build_summary(cfg: Any, feed: Any, *, equity: float = 0.0,
                  halted: bool = False, open_position: Any = None) -> dict:
    """Compact market state for the free-rein prompt (never raises)."""
    symbols = list(getattr(cfg, "symbols", None) or []) or [getattr(cfg, "symbol", "")]
    rows = []
    for sym in symbols:
        row: dict = {"symbol": sym}
        try:
            closes = []
            try:
                candles = feed.candles(sym, cfg.interval, min(int(getattr(cfg, "klines", 100) or 100), 100))
                closes = [float(c.close) for c in candles]
            except Exception:
                closes = []
            price = float(feed.ticker(sym)) if feed is not None else (closes[-1] if closes else 0.0)
            if price > 0:
                row["price"] = round(price, 6)
            if len(closes) >= 20:
                k = 2.0 / 21.0
                e = closes[0]
                for v in closes[1:int(20) + 1]:
                    e = v * k + e * (1 - k)
                row["ema20"] = round(e, 6)
                row["trend_up"] = bool(closes[-1] > e)
            if len(closes) >= 73 and closes[-73] > 0:
                row["mom72h_pct"] = round((closes[-1] / closes[-73] - 1.0) * 100.0, 2)
        except Exception:
            pass
        rows.append(row)
    pos = None
    if isinstance(open_position, dict) and open_position:
        pos = {k: open_position.get(k) for k in ("symbol", "side", "entry", "stop", "target")
               if open_position.get(k) is not None}
    return {
        "market": market_of(cfg), "mode": "paper",
        "allowed_symbols": symbols,
        "equity": round(float(equity or 0.0), 2),
        "halted": bool(halted), "open_position": pos, "symbols": rows,
        "time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def _num(value: Any) -> Optional[float]:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f != f or f <= 0:
        return None
    return f


def validate(proposal: dict, summary: dict) -> tuple[Optional[dict], str]:
    """Hard safety checks.  Returns (clean, error_code)."""
    allowed = list(summary.get("allowed_symbols") or [])
    sym = str(proposal.get("symbol") or "").strip().upper()
    if sym not in allowed:
        return None, "unknown_symbol"
    side = str(proposal.get("side") or "").strip().upper()
    if side not in ("BUY", "SELL"):
        return None, "invalid_side"
    entry = _num(proposal.get("entry"))
    stop = _num(proposal.get("stop"))
    target = _num(proposal.get("target"))
    if entry is None or stop is None or target is None:
        return None, "invalid_numbers"
    rows = {r.get("symbol"): r for r in summary.get("symbols") or []}
    price = _num((rows.get(sym) or {}).get("price"))
    if price is None:
        return None, "no_price"
    if abs(entry / price - 1.0) > MAX_ENTRY_DEV:
        return None, "entry_far_from_price"
    if side == "BUY":
        if stop >= entry or target <= entry:
            return None, "wrong_side_stop_or_target"
        gain = target - entry
    else:
        if stop <= entry or target >= entry:
            return None, "wrong_side_stop_or_target"
        gain = entry - target
    if gain <= entry * ROUND_TRIP_COST:
        return None, "target_below_cost"
    risk_pct = _num(proposal.get("risk_pct"))
    if risk_pct is None or risk_pct <= 0 or risk_pct > MAX_RISK_PCT:
        return None, "risk_above_cap"
    return {"symbol": sym, "side": side, "entry": entry, "stop": stop,
            "target": target, "risk_pct": risk_pct,
            "reason": str(proposal.get("reason") or "")[:200]}, ""


def _record_stats(history: list) -> dict:
    hist = [h for h in (history or []) if isinstance(h, dict)]
    last10 = hist[-10:]
    wins = sum(1 for h in last10 if h.get("win"))
    losses = len(last10) - wins
    net = sum(float(h.get("pnl") or 0.0) for h in hist)
    by_side: dict = {}
    by_symbol: dict = {}
    for h in hist:
        pnl = float(h.get("pnl") or 0.0)
        # A closed trade without a side is kept under UNKNOWN so by_side sums
        # to n instead of silently dropping one trade.
        side = str(h.get("side") or "").strip().upper() or "UNKNOWN"
        sym = str(h.get("symbol") or "").strip().upper() or "UNKNOWN"
        s = by_side.setdefault(side, {"n": 0, "pnl": 0.0})
        s["n"] += 1
        s["pnl"] += pnl
        s = by_symbol.setdefault(sym, {"n": 0, "pnl": 0.0})
        s["n"] += 1
        s["pnl"] += pnl
    for group in (by_side, by_symbol):
        for s in group.values():
            s["pnl"] = round(s["pnl"], 4)
    return {"n": len(hist), "last10_wins": wins, "last10_losses": losses,
            "net": round(net, 4), "by_side": by_side, "by_symbol": by_symbol,
            "by_side_sum": sum(int(v["n"]) for v in by_side.values()),
            "by_symbol_sum": sum(int(v["n"]) for v in by_symbol.values())}


def _advisor_lessons(cfg: Any, history: list, old_lessons: list,
                     market: str) -> list:
    """Ask the Workers AI advisor to turn recent outcomes into short lessons."""
    from . import event_advisor as ea
    compact = [{k: h.get(k) for k in ("symbol", "side", "win", "pnl", "reason")
                if h.get(k) is not None} for h in history[-12:]]
    messages = [
        {"role": "system", "content": "You coach a paper trader. Be short and concrete."},
        {"role": "user", "content": (
            f"Market: {market}. Recent closed paper trades, oldest first: "
            + json.dumps(compact, ensure_ascii=False)
            + ". Old lessons: " + json.dumps(old_lessons or [], ensure_ascii=False)
            + ". Write up to 3 short lessons (max 14 words each) that fit this "
            "evidence; keep an old lesson only if the recent trades still "
            "support it, drop the rest. "
            "Answer as a JSON array of strings only.")},
    ]
    try:
        res = ea.call_workers_ai(ea.active_model(), messages, max_tokens=200)
    except Exception:
        res = {}
    text = str((res or {}).get("text") or "").strip()
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        raw = json.loads(text[start:end + 1])
    except ValueError:
        return []
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        s = str(item or "").strip()
        if s:
            out.append(s[:120])
    return out[:3]


def _fallback_lessons(history: list, state: dict) -> list:
    """Rule-based lessons when the advisor is unavailable."""
    st = _record_stats(history)
    out: list = []
    if int(state.get("loss_streak", 0)) >= 2:
        out.append(f"Last {int(state['loss_streak'])} trades lost. "
                   "Wait for a clearer setup and trade less.")
    for side, s in st["by_side"].items():
        if s["n"] >= 2 and s["pnl"] < 0:
            out.append(f"{side} trades lost {abs(s['pnl']):.2f} over {s['n']} "
                       f"trades. Be stricter on {side}.")
    for sym, s in st["by_symbol"].items():
        if s["n"] >= 2 and s["pnl"] < 0:
            out.append(f"{sym} lost {abs(s['pnl']):.2f} over {s['n']} trades. "
                       f"Avoid weak setups on {sym}.")
    if st["n"] >= 3 and st["net"] < 0:
        out.append(f"Net result is {st['net']:.2f} over {st['n']} trades. "
                   "Only take trades with a clear edge.")
    for side, s in st["by_side"].items():
        if s["n"] >= 2 and s["pnl"] > 0:
            out.append(f"{side} trades made +{s['pnl']:.2f} over {s['n']} "
                       f"trades. Keep taking that kind of setup.")
    for sym, s in st["by_symbol"].items():
        if s["n"] >= 2 and s["pnl"] > 0:
            out.append(f"{sym} made +{s['pnl']:.2f} over {s['n']} trades. "
                       f"Its setups suit you.")
    return out[:4]


def build_training_text(state: dict) -> str:
    """Prompt section: own record and lessons learned so far."""
    if not training_enabled():
        return ""
    history = list(state.get("history") or [])[-MAX_HISTORY:]
    if not history:
        return ""
    st = _record_stats(history)
    lines = ["", "YOUR OWN RECORD SO FAR (paper trades you decided):"]
    lines.append(f"- closed trades: {st['n']}, net pnl: {st['net']:+.2f}")
    lines.append(f"- last {min(10, st['n'])} trades: {st['last10_wins']} wins / "
                 f"{st['last10_losses']} losses")
    recent = []
    for h in history[-8:]:
        side = str(h.get("side") or "?").upper()
        sym = str(h.get("symbol") or "?")
        res = "WIN" if h.get("win") else "LOSS"
        reason = str(h.get("reason") or "")[:40]
        recent.append(f"{side} {sym} {res} {float(h.get('pnl') or 0.0):+.2f}"
                      + (f" ({reason})" if reason else ""))
    lines.append("- recent: " + "; ".join(recent))
    lessons = [str(x) for x in (state.get("lessons") or []) if str(x).strip()]
    if lessons:
        lines.append("LESSONS FROM YOUR OWN TRADES (learn from these and do not "
                     "repeat the mistakes):")
        for item in lessons[-MAX_LESSONS:]:
            lines.append("- " + item)
    lines.append("")
    return "\n".join(lines)


def _refresh_lessons(cfg: Any, state: dict, market: str) -> None:
    history = list(state.get("history") or [])[-MAX_HISTORY:]
    old = [str(x) for x in (state.get("lessons") or []) if str(x).strip()]
    lessons: list = []
    # First the model writes its own notebook; the advisor and the rule-based
    # fallback only cover outages or too little evidence.
    try:
        lessons = _self_lessons(cfg, history, old, market)
    except Exception:
        lessons = []
    source = "self"
    if not lessons and len(history) >= 5:
        lessons = _advisor_lessons(cfg, history, old, market)
        source = "advisor"
    if not lessons:
        lessons = _fallback_lessons(history, state)
        source = "fallback"
    if not lessons:
        lessons = old
        source = "kept"
    state["lessons"] = lessons[-MAX_LESSONS:]
    state["lessons_at"] = int(state.get("closed_trades", 0))
    state["lessons_source"] = source
    _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "kind": "lessons", "source": source,
              "lessons": state["lessons"], "market": market}, cfg)


SELF_MEMORY_PROMPT = """You are the trader of BlackBird (paper money only). You keep a personal notebook of trading lessons to yourself so that you trade better over time.
Recent closed paper trades you made (oldest first):
{history}
Your current notebook:
{old}
Rewrite your notebook from this evidence. Keep only lessons the trades support, drop weak ones, and add at most one new lesson from the latest trade. Use max {cap} short lessons, each under 14 words. Write in English.
Answer with ONE strict JSON object only: {{"lessons":["..."]}}"""


def _self_lessons(cfg: Any, history: list, old_lessons: list,
                  market: str, *, transport: Any = None,
                  key: Optional[str] = None,
                  models: Optional[list[str]] = None,
                  sleep: Any = None) -> list:
    """Let the model itself rewrite its own lesson notebook."""
    compact = [{k: h.get(k) for k in ("symbol", "side", "win", "pnl", "reason")
                if h.get(k) is not None} for h in history[-12:]]
    prompt = SELF_MEMORY_PROMPT.format(
        history=json.dumps(compact, ensure_ascii=False),
        old=json.dumps(old_lessons or [], ensure_ascii=False),
        cap=MAX_LESSONS,
    )
    data, meta = go.call_gemini_meta(prompt, transport=transport, key=key,
                                     models=models, sleep=sleep)
    if not isinstance(data, dict):
        return []
    raw = data.get("lessons")
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        s = str(item or "").strip()
        if s and s not in out:
            out.append(s[:120])
    return out[:MAX_LESSONS]


def _advisor_feedback(cfg: Any, state: dict, transport: Any = None) -> str:
    """Ask the Workers AI advisor to name the model's weaknesses."""
    from . import event_advisor as ea
    errors = state.get("last_errors") or []
    messages = [
        {"role": "system", "content": "You are a trading risk advisor. Be short and direct."},
        {"role": "user", "content": (
            "The free model trader of a paper account made 3 calculation errors: "
            + ", ".join(errors[-3:]) + ". Name its weaknesses in 3 short points and say how to avoid them. "
            "Plain text, max 80 words.")},
    ]
    try:
        res = ea.call_workers_ai(ea.active_model(), messages, max_tokens=220)
    except Exception:
        res = {}
    text = str((res or {}).get("text") or "").strip()[:400]
    return text


def _advisor_review(cfg: Any, clean: dict, summary: dict, transport: Any = None) -> tuple[bool, str]:
    from . import event_advisor as ea
    messages = [
        {"role": "system", "content": "You are a trading risk advisor. Approve only sound paper trades."},
        {"role": "user", "content": (
            "Review this paper trade and answer exactly AGREE or REJECT on the first line, then one short reason. "
            f"Trade: {json.dumps(clean, ensure_ascii=False)} "
            f"State: {json.dumps({k: summary.get(k) for k in ('market','equity','open_position')}, ensure_ascii=False)}")},
    ]
    try:
        res = ea.call_workers_ai(ea.active_model(), messages, max_tokens=80)
    except Exception:
        res = {}
    text = str((res or {}).get("text") or "").strip()
    head = text.splitlines()[0].strip().upper() if text else ""
    if head.startswith("AGREE"):
        return True, text[:200]
    return False, text[:200] or "advisor_unavailable"


def _want_side(side: str):
    from ..models import Side
    return Side.BUY if side == "BUY" else Side.SELL


def _count_error(state: dict, code: str, cfg: Any, model: str, summary: dict) -> None:
    state["errors"] = int(state.get("errors", 0)) + 1
    errs = list(state.get("last_errors") or [])
    errs.append(code)
    state["last_errors"] = errs[-10:]
    _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "kind": "error", "code": code, "errors": state["errors"],
              "limit": error_limit(), "model": model,
              "market": summary.get("market")}, cfg)
    if state["errors"] >= error_limit():
        state["mode"] = "stopped"
        _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                  "kind": "stopped", "errors": state["errors"],
                  "market": summary.get("market")}, cfg)
        fb = _advisor_feedback(cfg, state)
        state["advisor_feedback"] = fb or "advisor_feedback_unavailable"
        if fb:
            state["mode"] = "advisor_supervised"
            state["consecutive_wins"] = 0
            _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                      "kind": "advisor_feedback", "text": fb,
                      "market": summary.get("market")}, cfg)
    _save(state, cfg)


def propose(cfg: Any, summary: dict, *, transport: Any = None,
            key: Optional[str] = None, models: Optional[list[str]] = None,
            sleep: Any = None, now: Optional[float] = None) -> tuple[Optional[Any], str]:
    """Ask the model for one trade.  Returns (Proposal or None, reason)."""
    if not enabled():
        return None, "free_disabled"
    now_ts = time.time() if now is None else float(now)
    state = _load(cfg)
    market = summary.get("market") or market_of(cfg)
    if summary.get("halted"):
        return None, "free_halted"
    if summary.get("open_position"):
        return None, "free_position_open"
    # A stopped model waits for advisor feedback first.
    if state.get("mode") == "stopped":
        fb = _advisor_feedback(cfg, state)
        if not fb:
            _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
                      "kind": "stopped_waiting_advisor", "market": market}, cfg)
            return None, "free_stopped_awaiting_advisor"
        state["advisor_feedback"] = fb
        state["mode"] = "advisor_supervised"
        state["consecutive_wins"] = 0
        _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
                  "kind": "advisor_feedback", "text": fb, "market": market}, cfg)
        _save(state, cfg)

    market_text = ("USDT perpetual futures: " + ", ".join(summary.get("allowed_symbols") or [])
                   if market == "crypto" else
                   "Forex and gold: " + ", ".join(summary.get("allowed_symbols") or []))
    prompt = PROMPT.format(
        market_text=market_text,
        summary=go._compact(summary, 3500),
        training=build_training_text(state),
    )
    data, meta = go.call_gemini_meta(prompt, transport=transport, key=key,
                                     models=models, sleep=sleep)
    model_name = str(meta.get("model") or "")
    latency = float(meta.get("latency_ms") or 0.0)
    if not isinstance(data, dict):
        # Network/quota problem, not a model calculation error.
        _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
                  "kind": "unavailable", "error": str(meta.get("error") or "")[:160],
                  "model": model_name, "latency_ms": latency, "market": market}, cfg)
        return None, "free_model_unavailable"
    action = str(data.get("action") or "").strip().upper()
    if action == "NO_TRADE":
        _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
                  "kind": "decision", "action": "NO_TRADE",
                  "reason": str(data.get("reason") or "")[:160],
                  "model": model_name, "latency_ms": latency, "market": market}, cfg)
        return None, "free_no_trade"
    if action != "TRADE":
        _count_error(state, "invalid_action", cfg, model_name, summary)
        return None, "free_error:invalid_action"
    clean, code = validate(data, summary)
    if clean is None:
        _count_error(state, code, cfg, model_name, summary)
        return None, f"free_error:{code}"

    if state.get("mode") == "advisor_supervised":
        ok, note = _advisor_review(cfg, clean, summary)
        state = _load(cfg)
        state["advisor_reviews"] = int(state.get("advisor_reviews", 0)) + 1
        if not ok:
            state["advisor_rejects"] = int(state.get("advisor_rejects", 0)) + 1
            _save(state, cfg)
            _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
                      "kind": "advisor_review", "agree": False, "reason": note,
                      "trade": clean, "market": market}, cfg)
            return None, "advisor_rejected"
        _save(state, cfg)
        _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
                  "kind": "advisor_review", "agree": True, "reason": note,
                  "trade": clean, "market": market}, cfg)

    from ..models import Proposal
    prop = Proposal(scout="model-free", side=_want_side(clean["side"]),
                    symbol=clean["symbol"], entry=float(clean["entry"]),
                    stop=float(clean["stop"]), target=float(clean["target"]),
                    rationale=clean["reason"] or "model free-rein",
                    confidence=0.6)
    pending = dict(clean)
    pending["time"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts))
    pending["mode"] = state.get("mode")
    memory_note = str(data.get("memory") or "").strip()[:120]
    state = _load(cfg)
    state["pending_trade"] = pending
    if training_enabled() and memory_note:
        notes = [str(x) for x in (state.get("lessons") or []) if str(x).strip()]
        if memory_note not in notes:
            notes.append(memory_note)
        state["lessons"] = notes[-MAX_LESSONS:]
        state["lessons_source"] = "self_note"
        _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
                  "kind": "memory_note", "note": memory_note, "market": market}, cfg)
    _save(state, cfg)
    _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
              "kind": "decision", "action": "TRADE", "trade": clean,
              "mode": state.get("mode"), "model": model_name,
              "latency_ms": latency, "market": market}, cfg)
    return prop, ""


def record_outcome(cfg: Any, pnl: float, trade: Optional[dict] = None) -> dict:
    """Update win streak and the learning record after a closed trade."""
    if not enabled():
        return _default_state()
    state = _load(cfg)
    market = market_of(cfg)
    pnl = float(pnl)
    if not isinstance(trade, dict) or not trade:
        trade = state.get("pending_trade") or {}
    entry: dict = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "pnl": round(pnl, 4), "win": pnl > 0}
    for key in ("symbol", "side", "entry", "stop", "target", "reason"):
        if trade.get(key) is not None:
            entry[key] = trade[key]
    hist = list(state.get("history") or []) + [entry]
    state["history"] = hist[-MAX_HISTORY:]
    state["pending_trade"] = None
    state["closed_trades"] = int(state.get("closed_trades", 0)) + 1
    state["loss_streak"] = 0 if pnl > 0 else int(state.get("loss_streak", 0)) + 1
    _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "kind": "outcome", "pnl": round(pnl, 4), "trade": entry,
              "loss_streak": state["loss_streak"], "market": market}, cfg)
    try:
        from . import analyst_forward
        analyst_forward.forward_event("model_free_outcome", dict(entry))
    except Exception:  # noqa: BLE001
        pass
    if training_enabled():
        due = (state["closed_trades"] % LESSON_EVERY == 0
               or state["loss_streak"] >= 2
               or not state.get("lessons"))
        if due:
            try:
                _refresh_lessons(cfg, state, market)
            except Exception as exc:  # never block exit handling
                _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                          "kind": "lessons_error", "error": repr(exc)[:160],
                          "market": market}, cfg)
    if state.get("mode") == "advisor_supervised":
        if pnl > 0:
            state["consecutive_wins"] = int(state.get("consecutive_wins", 0)) + 1
        else:
            state["consecutive_wins"] = 0
        if state["consecutive_wins"] >= wins_needed():
            state["mode"] = "free_rein"
            state["errors"] = 0
            state["consecutive_wins"] = 0
            state["last_errors"] = []
            _journal({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                      "kind": "back_to_free", "market": market}, cfg)
    _save(state, cfg)
    return state


def status_payload(cfg: Any = None) -> dict:
    state = _load(cfg) if cfg is not None else _default_state()
    return {
        "enabled": enabled(),
        "market": market_of(cfg) if cfg is not None else "",
        "mode": state.get("mode"),
        "errors": int(state.get("errors", 0)),
        "error_limit": error_limit(),
        "consecutive_wins": int(state.get("consecutive_wins", 0)),
        "wins_needed": wins_needed(),
        "advisor_feedback": state.get("advisor_feedback") or "",
        "last_errors": state.get("last_errors") or [],
        "advisor_reviews": int(state.get("advisor_reviews", 0)),
        "advisor_rejects": int(state.get("advisor_rejects", 0)),
        "closed_trades": int(state.get("closed_trades", 0)),
        "loss_streak": int(state.get("loss_streak", 0)),
        "lessons": list(state.get("lessons") or []),
        "lessons_source": state.get("lessons_source") or "",
        "history_count": len(state.get("history") or []),
        "record": _record_stats(state.get("history") or []),
    }


__all__ = ["enabled", "market_of", "state_path", "journal_path", "build_summary",
           "validate", "propose", "record_outcome", "status_payload",
           "error_limit", "wins_needed", "training_enabled",
           "build_training_text"]
