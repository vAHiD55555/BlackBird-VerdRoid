"""Event-triggered model advisor for paper trading (free Workers AI only).

The model is called ONLY when a market event fires, never on every candle.
The event set is explicit:

  * ``level_breakout``      close breaks the prior N-bar high or low
  * ``abnormal_volatility`` true range / move is several ATR above normal
  * ``abnormal_volume``     volume is several times its recent average

The model output is advisory and tiny: ``{"side": "BUY|SELL|HOLD",
"reason": "..."}``.  Everything about risk is LOCKED IN CODE here:

  * stop loss  = price -/+ atr_mult * ATR
  * target     = price +/- rr * stop distance
  * size       = min(risk_per_trade * equity / stop distance,
                     max_position_fraction * equity / price)

The model cannot change stop, target, size or the risk cap.  Any stop/target/
qty fields the model writes in its reply are ignored and recorded as ignored.

A proposal is accepted only if it also passes the cost gate:
expected profit per unit > round-trip fee + slippage (the shared
``blackbird.live.costs.CostModel``).  If the gate fails, the decision is
NO_TRADE with the gate reason.

Every call is written as one JSONL line with time, model name, latency, token
usage, event, proposal, gate result and (when known) the next outcome.

Paper only. No exchange keys, no orders, no deploy.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

from .config import LiveConfig
from .costs import CostModel
from .feeds import Candle
from .rulebook import RuleConfig
from .performance_ai import _router_base_url, _router_token, fetch_ai_router

ROOT = Path(__file__).resolve().parents[2]

# ---------------------------------------------------------------------------
# Free Workers AI models only.
# Each entry is priced at $0 in the Workers AI model catalogue (no price field,
# no ``require_workers_paid`` flag).  Paid-only models are refused in code.
# ---------------------------------------------------------------------------
FREE_MODELS: dict[str, dict] = {
    "@cf/ibm-granite/granite-4.0-h-micro": {
        "label": "IBM Granite 4.0 H Micro",
        "why": "free, small instruction model, fast, publishes token usage",
    },
    "@cf/daily-co/phonellm-mini-alpha-2": {
        "label": "Daily PhoneLLM Mini Alpha 2",
        "why": "free, very small and low latency",
    },
    "@cf/mistral/mistral-7b-instruct-v0.2-lora": {
        "label": "Mistral 7B Instruct v0.2 LoRA",
        "why": "free, 7B general instruction model",
    },
}
DEFAULT_MODEL = "@cf/ibm-granite/granite-4.0-h-micro"

# ---------------------------------------------------------------------------
# Event definition (all thresholds in one place).
# ---------------------------------------------------------------------------
BREAKOUT_LOOKBACK = 20
VOL_ATR_MULT = 2.0          # range or move >= 2 ATR => abnormal volatility
VOLUME_LOOKBACK = 20
VOLUME_MULT = 2.0           # volume >= 2x average => abnormal volume
EVENT_COOLDOWN_BARS = 6     # no second call for N bars after an event
MAX_HOLD_BARS = 12          # same time exit as the paper tracker

EVENT_BREAKOUT = "level_breakout"
EVENT_VOLATILITY = "abnormal_volatility"
EVENT_VOLUME = "abnormal_volume"
EVENT_KINDS = (EVENT_BREAKOUT, EVENT_VOLATILITY, EVENT_VOLUME)

# Assumed win rate for the expected-profit gate.  This is a conservative prior,
# not a model claim; the geometry (rr) comes from locked code.
GATE_WIN_RATE = 0.50

SYSTEM_PROMPT = (
    "You advise BlackBird on ONE market event. Reply with JSON only, no prose: "
    '{"side":"BUY|SELL|HOLD","reason":"max 15 words"}. '
    "Do not give prices, stops, targets, size or leverage. "
    "If the event is unclear or weak, answer HOLD. Paper only."
)
MAX_REPLY_TOKENS = 96
DEFAULT_TIMEOUT = 20.0

_APPEND_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _num(value: Any, default: float = 0.0) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts)))
    except (OSError, OverflowError, ValueError):
        return None


def advisor_enabled() -> bool:
    """Whether the event advisor is wired into the paper cycle."""
    v = (os.environ.get("BLACKBIRD_MODEL_ADVISOR") or "").strip().lower()
    return v in ("1", "true", "yes", "on")


def router_disabled() -> bool:
    """Whether the BotKeep AI router (and thus advisor calls) is disabled."""
    v = (os.environ.get("BLACKBIRD_AI_ROUTER_DISABLE") or "").strip().lower()
    return v in ("1", "true", "yes", "on")


def default_log_path() -> Path:
    raw = (os.environ.get("BLACKBIRD_MODEL_ADVISOR_LOG") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return ROOT / "reports" / "model_advisor" / "calls.jsonl"


def live_log_path() -> Path:
    """Separate log for LIVE advisor calls (distinct from historical replay)."""
    raw = (os.environ.get("BLACKBIRD_MODEL_ADVISOR_LIVE_LOG") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return ROOT / "reports" / "model_advisor" / "live_calls.jsonl"


def selection_path() -> Path:
    raw = (os.environ.get("BLACKBIRD_MODEL_ADVISOR_SELECTION") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return ROOT / "reports" / "model_advisor" / "model_selection.json"


def replay_path() -> Path:
    return ROOT / "reports" / "model_advisor" / "replay.json"


def candles_from_rows(rows: Iterable[Sequence[Any]], *, ts_in_ms: bool = True) -> list[Candle]:
    """Convert cached OHLCV rows ``[ts, open, high, low, close, volume]``."""
    out: list[Candle] = []
    for r in rows:
        try:
            ts = float(r[0])
            if ts_in_ms or ts > 1e11:
                ts /= 1000.0
            out.append(Candle(ts=ts, open=float(r[1]), high=float(r[2]),
                              low=float(r[3]), close=float(r[4]),
                              volume=float(r[5]) if len(r) > 5 else 0.0))
        except (TypeError, ValueError, IndexError):
            continue
    return out


# ---------------------------------------------------------------------------
# event detection
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Event:
    symbol: str
    timeframe: str
    index: int
    ts: float
    kind: str
    rule_side: str          # BUY | SELL  (rule-based baseline direction)
    price: float
    atr: float
    details: dict

    def as_dict(self) -> dict:
        return {
            "kind": self.kind, "rule_side": self.rule_side,
            "price": round(self.price, 6), "atr": round(self.atr, 6),
            "index": self.index, "bar_ts": self.ts, "bar_time": _iso(self.ts),
            **self.details,
        }


def _atr_at(candles: Sequence[Candle], i: int, period: int) -> float:
    if i < 1:
        return 0.0
    lo = max(1, i - period + 1)
    trs = []
    for j in range(lo, i + 1):
        c, p = candles[j], candles[j - 1]
        trs.append(max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close)))
    return sum(trs) / len(trs) if trs else 0.0


def detect_event_at(candles: Sequence[Candle], i: int, *, symbol: str = "",
                    timeframe: str = "", breakout_lookback: int = BREAKOUT_LOOKBACK,
                    vol_atr_mult: float = VOL_ATR_MULT,
                    volume_lookback: int = VOLUME_LOOKBACK,
                    volume_mult: float = VOLUME_MULT) -> Optional[Event]:
    """Return the event at bar ``i`` using bars ``0..i`` only, or None."""
    need = max(breakout_lookback, volume_lookback, 15) + 1
    if i < need or i >= len(candles):
        return None
    bar = candles[i]
    if bar.close <= 0 or bar.high < bar.low:
        return None
    atr = _atr_at(candles, i, 14)
    if atr <= 0:
        return None

    details: dict = {"atr": round(atr, 6)}
    # 1) level breakout: close breaks prior N-bar high / low.
    hi = max(c.high for c in candles[i - breakout_lookback:i])
    lo = min(c.low for c in candles[i - breakout_lookback:i])
    if bar.close > hi:
        return Event(symbol, timeframe, i, bar.ts, EVENT_BREAKOUT, "BUY",
                     bar.close, atr, {**details, "level": round(hi, 6),
                                      "break_pct": round((bar.close / hi - 1) * 100, 4)})
    if bar.close < lo:
        return Event(symbol, timeframe, i, bar.ts, EVENT_BREAKOUT, "SELL",
                     bar.close, atr, {**details, "level": round(lo, 6),
                                      "break_pct": round((bar.close / lo - 1) * 100, 4)})

    # 2) abnormal volatility: bar range or bar move >= mult * ATR.
    bar_range = bar.high - bar.low
    move = abs(bar.close - candles[i - 1].close)
    if bar_range >= vol_atr_mult * atr or move >= vol_atr_mult * atr:
        side = "BUY" if bar.close >= bar.open else "SELL"
        return Event(symbol, timeframe, i, bar.ts, EVENT_VOLATILITY, side,
                     bar.close, atr, {**details,
                                      "range_atr": round(bar_range / atr, 3),
                                      "move_atr": round(move / atr, 3)})

    # 3) abnormal volume: volume >= mult * recent average.
    vols = [max(0.0, c.volume) for c in candles[i - volume_lookback:i]]
    avg_vol = sum(vols) / len(vols) if vols else 0.0
    if avg_vol > 0 and bar.volume >= volume_mult * avg_vol:
        side = "BUY" if bar.close >= bar.open else "SELL"
        return Event(symbol, timeframe, i, bar.ts, EVENT_VOLUME, side,
                     bar.close, atr, {**details,
                                      "volume_ratio": round(bar.volume / avg_vol, 3)})
    return None


def scan_events(candles: Sequence[Candle], *, symbol: str = "", timeframe: str = "",
                cooldown_bars: int = EVENT_COOLDOWN_BARS, **kwargs: Any) -> list[Event]:
    """All events in order, with a cooldown so calls stay rare."""
    events: list[Event] = []
    next_allowed = 0
    for i in range(len(candles)):
        if i < next_allowed:
            continue
        ev = detect_event_at(candles, i, symbol=symbol, timeframe=timeframe, **kwargs)
        if ev is None:
            continue
        events.append(ev)
        next_allowed = i + max(1, int(cooldown_bars)) + 1
    return events


# ---------------------------------------------------------------------------
# locked risk geometry (the model cannot touch any of this)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class LockedPlan:
    side: str
    entry: float
    stop: float
    target: float
    qty: float
    risk_amount: float
    risk_per_unit: float
    stop_distance: float
    rr: float

    def as_dict(self) -> dict:
        return {
            "side": self.side, "entry": round(self.entry, 6),
            "stop": round(self.stop, 6), "target": round(self.target, 6),
            "qty": round(self.qty, 8), "risk_amount": round(self.risk_amount, 6),
            "risk_per_unit": round(self.risk_per_unit, 6),
            "stop_distance": round(self.stop_distance, 6),
            "rr": self.rr, "locked_by": "code",
        }


def locked_plan(side: str, price: float, atr: float, cfg: LiveConfig,
                rules: RuleConfig, equity: Optional[float] = None) -> LockedPlan:
    """Stop, target and size from code only.  Raises on an invalid side."""
    s = str(side).upper()
    if s not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    eq = float(cfg.balance if equity is None else equity)
    entry = float(price)
    stop_dist = float(rules.atr_mult) * float(atr)
    if stop_dist <= 0 or entry <= 0 or eq <= 0:
        raise ValueError("invalid geometry")
    reward_dist = float(rules.rr) * stop_dist
    if s == "BUY":
        stop = entry - stop_dist
        target = entry + reward_dist
    else:
        stop = entry + stop_dist
        target = entry - reward_dist
    risk_amount = eq * float(cfg.risk_per_trade)
    qty = min(risk_amount / stop_dist, eq * float(cfg.max_position_fraction) / entry)
    return LockedPlan(side=s, entry=entry, stop=stop, target=target,
                      qty=max(0.0, qty), risk_amount=max(0.0, risk_amount),
                      risk_per_unit=stop_dist, stop_distance=stop_dist,
                      rr=reward_dist / stop_dist)


def cost_gate(plan: LockedPlan, costs: CostModel,
              win_rate: float = GATE_WIN_RATE) -> dict:
    """Accept only if expected profit per unit > fee + slippage."""
    wr = min(1.0, max(0.0, float(win_rate)))
    reward = abs(plan.target - plan.entry)
    risk = abs(plan.entry - plan.stop)
    expected_profit = wr * reward - (1.0 - wr) * risk
    round_trip_cost = plan.entry * costs.round_trip_cost()
    stop_frac = risk / plan.entry if plan.entry > 0 else 0.0
    expected_r = costs.expected_profit_per_trade(plan.rr, wr, stop_frac=stop_frac)
    passed = bool(expected_profit > round_trip_cost and expected_r.get("viable"))
    return {
        "passed": passed,
        "win_rate_assumed": wr,
        "expected_profit": round(expected_profit, 8),
        "round_trip_cost": round(round_trip_cost, 8),
        "edge_over_cost": round(expected_profit - round_trip_cost, 8),
        "expected_r": None if expected_r.get("net_r") is None else round(expected_r["net_r"], 6),
        "cost_r": None if expected_r.get("cost_r") is None else round(expected_r["cost_r"], 6),
        "round_trip_cost_pct": round(costs.round_trip_cost() * 100, 4),
    }


# ---------------------------------------------------------------------------
# Workers AI client (free models only)
# ---------------------------------------------------------------------------
def validate_model(model: str) -> str:
    name = str(model or "").strip()
    if name not in FREE_MODELS:
        raise ValueError(f"model_not_in_free_allowlist: {name}")
    return name


def build_prompt(event: Event, trend: str = "flat") -> list[dict]:
    """Short prompt, a few hundred tokens at most."""
    d = event.details
    extra = ""
    if event.kind == EVENT_BREAKOUT:
        extra = f"break={d.get('break_pct')}% level={d.get('level')}"
    elif event.kind == EVENT_VOLATILITY:
        extra = f"range_atr={d.get('range_atr')} move_atr={d.get('move_atr')}"
    elif event.kind == EVENT_VOLUME:
        extra = f"volume_ratio={d.get('volume_ratio')}"
    user = (
        f"symbol={event.symbol} tf={event.timeframe} event={event.kind} "
        f"close={event.price:.4f} atr={event.atr:.4f} {extra} trend={trend}. "
        "Return the JSON now."
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def _extract_text(result: Any) -> str:
    if isinstance(result, str):
        return result
    if not isinstance(result, dict):
        return ""
    if isinstance(result.get("response"), str):
        return result["response"]
    choices = result.get("choices")
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            return msg["content"]
    if isinstance(result.get("text"), str):
        return result["text"]
    return ""


def _extract_usage(payload: dict, result: Any) -> dict:
    usage: Any = None
    if isinstance(result, dict):
        usage = result.get("usage") or result.get("usage_info")
    if usage is None and isinstance(payload, dict):
        usage = payload.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    prompt = int(_num(usage.get("prompt_tokens") or usage.get("input_tokens"), 0))
    completion = int(_num(usage.get("completion_tokens") or usage.get("output_tokens"), 0))
    total = int(_num(usage.get("total_tokens"), 0))
    if total <= 0:
        total = prompt + completion
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": total}


def call_workers_ai(model: str, messages: list[dict], *,
                    timeout: float = DEFAULT_TIMEOUT,
                    max_tokens: int = MAX_REPLY_TOKENS,
                    temperature: float = 0.1,
                    transport: Optional[Callable[[str, dict], dict]] = None,
                    account_id: Optional[str] = None,
                    api_token: Optional[str] = None) -> dict:
    """One small Workers AI call.  Returns a result dict, never raises for
    network errors.  ``transport`` is an injection point for tests."""
    name = validate_model(model)
    started = time.time()
    payload = {"messages": messages, "max_tokens": int(max_tokens),
               "temperature": float(temperature)}
    try:
        if transport is not None:
            data = transport(name, payload)
        else:
            acc = account_id or (os.environ.get("CLOUDFLARE_ACCOUNT_ID") or "").strip()
            tok = api_token or (os.environ.get("CLOUDFLARE_API_TOKEN") or "").strip()
            if not acc or not tok:
                return {"ok": False, "model": name, "latency_ms": 0.0, "text": "",
                        "tokens": {"prompt_tokens": 0, "completion_tokens": 0,
                                   "total_tokens": 0},
                        "error": "missing_cloudflare_credentials", "raw": None}
            url = f"https://api.cloudflare.com/client/v4/accounts/{acc}/ai/run/{name}"
            req = urllib.request.Request(
                url, data=json.dumps(payload).encode("utf-8"),
                headers={"Authorization": f"Bearer {tok}",
                         "Content-Type": "application/json",
                         "User-Agent": "BlackBird-Core/event-advisor"},
                method="POST")
            with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
                data = json.loads(resp.read(1_000_000).decode("utf-8"))
        latency_ms = round((time.time() - started) * 1000.0, 1)
        if not isinstance(data, dict):
            return {"ok": False, "model": name, "latency_ms": latency_ms, "text": "",
                    "tokens": {"prompt_tokens": 0, "completion_tokens": 0,
                               "total_tokens": 0},
                    "error": "invalid_response", "raw": None}
        result = data.get("result")
        if isinstance(result, dict) and isinstance(result.get("result"), dict):
            result = result.get("result")
        text = _extract_text(result)
        tokens = _extract_usage(data, result)
        if not tokens["total_tokens"] and text:
            # honest estimate only when the API does not return usage
            est_in = sum(len(str(m.get("content", ""))) for m in messages) // 4
            tokens = {"prompt_tokens": est_in,
                      "completion_tokens": max(1, len(text) // 4),
                      "total_tokens": est_in + max(1, len(text) // 4),
                      "estimated": True}
        ok = bool(text.strip()) and (data.get("success", True) is not False)
        error = "" if ok else str(data.get("error") or data.get("errors") or "empty_reply")
        return {"ok": ok, "model": name, "latency_ms": latency_ms,
                "text": text.strip(), "tokens": tokens,
                "error": "" if ok else error, "raw": result}
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(500).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        return {"ok": False, "model": name,
                "latency_ms": round((time.time() - started) * 1000.0, 1),
                "text": "", "tokens": {"prompt_tokens": 0, "completion_tokens": 0,
                                       "total_tokens": 0},
                "error": f"HTTP {exc.code}: {body[:200]}", "raw": None}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {"ok": False, "model": name,
                "latency_ms": round((time.time() - started) * 1000.0, 1),
                "text": "", "tokens": {"prompt_tokens": 0, "completion_tokens": 0,
                                       "total_tokens": 0},
                "error": f"{type(exc).__name__}: {str(exc)[:160]}", "raw": None}


# ---------------------------------------------------------------------------
# proposal parsing (direction + short reason only)
# ---------------------------------------------------------------------------
_IGNORED_RISK_KEYS = ("stop", "stop_loss", "sl", "target", "tp", "take_profit",
                      "qty", "size", "leverage", "risk", "risk_amount")


def parse_proposal(text: str) -> dict:
    """Parse model text into side + reason.  Never accepts risk fields."""
    raw = str(text or "").strip()
    obj: Optional[dict] = None
    m = re.search(r"\{[\s\S]*?\}", raw)
    if m:
        try:
            candidate = json.loads(m.group(0))
            if isinstance(candidate, dict):
                obj = candidate
        except (json.JSONDecodeError, ValueError):
            obj = None
    side = ""
    reason = ""
    ignored: list[str] = []
    if obj is not None:
        side = str(obj.get("side") or obj.get("direction") or "").strip().upper()
        reason = str(obj.get("reason") or obj.get("rationale") or "").strip()
        ignored = [k for k in _IGNORED_RISK_KEYS if k in obj]
    if side not in ("BUY", "SELL", "HOLD"):
        found = re.search(r"\b(BUY|SELL|HOLD)\b", raw.upper())
        side = found.group(1) if found else "HOLD"
        if not reason:
            reason = raw[:160]
    reason = re.sub(r"\s+", " ", reason).strip()[:200]
    if not reason:
        reason = "no reason given"
    return {"side": side, "reason": reason, "ignored_fields": ignored,
            "parsed_json": obj is not None}


# ---------------------------------------------------------------------------
# advice for one event
# ---------------------------------------------------------------------------
def _trend_label(candles: Sequence[Candle], i: int, lookback: int = 50) -> str:
    if i < lookback:
        return "flat"
    prev = candles[i - lookback].close
    if prev <= 0:
        return "flat"
    change = candles[i].close / prev - 1.0
    if change > 0.01:
        return "up"
    if change < -0.01:
        return "down"
    return "flat"


def advise_event(event: Event, candles: Sequence[Candle], *,
                 cfg: Optional[LiveConfig] = None,
                 costs: Optional[CostModel] = None,
                 rules: Optional[RuleConfig] = None,
                 model: Optional[str] = None,
                 transport: Optional[Callable[[str, dict], dict]] = None,
                 log_path: Optional[Path] = None,
                 equity: Optional[float] = None,
                 write_log: bool = True,
                 now: Optional[float] = None,
                 source: str = "live") -> dict:
    """Call the model for one event and return the full JSONL-ready record."""
    cfg = cfg or LiveConfig()
    costs = costs or CostModel.from_config(cfg)
    rules = rules or RuleConfig()
    model_name = validate_model(model or active_model())
    ts_now = time.time() if now is None else float(now)

    # Rule-based baseline geometry (always locked in code).
    rule_plan = locked_plan(event.rule_side, event.price, event.atr, cfg, rules, equity)
    rule_gate = cost_gate(rule_plan, costs)

    messages = build_prompt(event, _trend_label(candles, event.index))
    reply = call_workers_ai(model_name, messages, transport=transport)

    if reply.get("ok"):
        proposal = parse_proposal(reply.get("text", ""))
    else:
        proposal = {"side": "HOLD", "reason": "model unavailable",
                    "ignored_fields": [], "parsed_json": False}

    side = proposal["side"]
    accepted = False
    decision = "NO_TRADE"
    reason_code = ""
    plan_dict: Optional[dict] = None
    gate: Optional[dict] = None
    if not reply.get("ok"):
        reason_code = "model_error"
    elif side == "HOLD":
        reason_code = "model_hold"
    else:
        plan = locked_plan(side, event.price, event.atr, cfg, rules, equity)
        gate = cost_gate(plan, costs)
        plan_dict = plan.as_dict()
        if gate["passed"]:
            accepted = True
            decision = side
            reason_code = "accepted"
        else:
            reason_code = "cost_gate"

    record = {
        "ts": _iso(ts_now),
        "ts_epoch": round(ts_now, 3),
        "mode": "paper",
        "source": str(source or "live"),
        "model": model_name,
        "free_model": model_name in FREE_MODELS,
        "latency_ms": reply.get("latency_ms", 0.0),
        "tokens": reply.get("tokens", {}),
        "error": reply.get("error", ""),
        "symbol": event.symbol,
        "timeframe": event.timeframe,
        "event": event.as_dict(),
        "proposal": {
            "side": side,
            "reason": proposal["reason"],
            "ignored_fields": proposal.get("ignored_fields", []),
            "parsed_json": bool(proposal.get("parsed_json")),
            "text": str(reply.get("text", ""))[:400],
        },
        "locked": plan_dict,
        "gate": gate,
        "rule": {
            "side": event.rule_side,
            "plan": rule_plan.as_dict(),
            "gate": rule_gate,
            "accepted": bool(rule_gate["passed"]),
        },
        "accepted": accepted,
        "decision": decision,
        "reason_code": reason_code,
        "outcome": None,
    }
    if write_log:
        append_call(record, log_path)
    return record


def append_call(record: dict, path: Optional[Path] = None) -> bool:
    target = Path(path) if path is not None else default_log_path()
    try:
        with _APPEND_LOCK:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        return True
    except OSError:
        return False


def load_calls(path: Optional[Path] = None, limit: Optional[int] = None) -> list[dict]:
    target = Path(path) if path is not None else default_log_path()
    out: list[dict] = []
    try:
        if not target.exists():
            return out
        with target.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if isinstance(item, dict):
                    out.append(item)
    except OSError:
        return out
    return out[-limit:] if limit else out


# ---------------------------------------------------------------------------
# active model / selection record
# ---------------------------------------------------------------------------
def load_selection() -> dict:
    try:
        path = selection_path()
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def active_model() -> str:
    """Env override > tested selection file > default.  Always a free model."""
    env = (os.environ.get("BLACKBIRD_MODEL_ADVISOR_MODEL") or "").strip()
    if env in FREE_MODELS:
        return env
    sel = load_selection()
    chosen = str(sel.get("active_model") or "").strip()
    if chosen in FREE_MODELS:
        return chosen
    return DEFAULT_MODEL


def model_selection_payload() -> dict:
    sel = load_selection()
    active = active_model()
    return {
        "ok": True,
        "active_model": active,
        "active_label": FREE_MODELS[active]["label"],
        "free_only": True,
        "free_models": list(FREE_MODELS.keys()),
        "selected_by_test": bool(sel.get("active_model")),
        "reason_fa": sel.get("reason_fa") or "مدل پیش‌فرض رایگان؛ تست انتخاب مدل هنوز اجرا نشده است.",
        "reason_en": sel.get("reason_en") or "",
        "selected_at": sel.get("selected_at"),
        "candidates": sel.get("candidates") or [],
        "tested_events": sel.get("tested_events"),
        "prompt_tokens_avg": sel.get("prompt_tokens_avg"),
    }


def advisor_payload(cfg: Any = None, *, limit: int = 20) -> dict:
    """Dashboard payload: active model, selection reason, recent calls, replay."""
    base = model_selection_payload()
    # Live calls are kept in a separate log from historical replay.
    calls = load_calls(path=live_log_path(), limit=None)
    last = calls[-1] if calls else None
    tokens_total = sum(int((c.get("tokens") or {}).get("total_tokens") or 0) for c in calls)
    lat = [float(c.get("latency_ms") or 0.0) for c in calls if c.get("latency_ms")]
    try:
        rp = replay_path()
        replay = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else {}
    except (OSError, json.JSONDecodeError, ValueError):
        replay = {}
    summary = {}
    if isinstance(replay, dict) and replay:
        summary = {
            "available": True,
            "model_name": replay.get("model"),
            "events": replay.get("events"),
            "jsonl": replay.get("jsonl"),
            "model_strategy": replay.get("model_strategy"),
            "rule_strategy": replay.get("rule_strategy"),
            "difference": replay.get("difference"),
            "better": replay.get("better"),
            "data": replay.get("data"),
        }
    else:
        summary = {"available": False}
    return {
        **base,
        "calls": len(calls),
        "tokens_total": tokens_total,
        "latency_ms_avg": round(sum(lat) / len(lat), 1) if lat else None,
        "last_call": last,
        "recent_calls": calls[-max(1, int(limit)):],
        "replay": summary,
        "log_path": str(live_log_path().relative_to(ROOT)) if str(live_log_path()).startswith(str(ROOT)) else str(live_log_path()),
    }


# ---------------------------------------------------------------------------
# outcome simulation + replay on real historical candles
# ---------------------------------------------------------------------------
def simulate_exit(candles: Sequence[Candle], index: int, side: str,
                  stop: float, target: float,
                  max_hold: int = MAX_HOLD_BARS) -> Optional[dict]:
    """Exit at stop/target/time on later bars.  Conservative: stop first."""
    is_long = str(side).upper() == "BUY"
    end = min(len(candles) - 1, index + int(max_hold))
    if index + 1 > end:
        return None
    for j in range(index + 1, end + 1):
        bar = candles[j]
        if is_long:
            if bar.low <= stop:
                return {"exit_index": j, "exit_ts": bar.ts, "exit_price": stop,
                        "exit_reason": "stop", "bars_held": j - index}
            if bar.high >= target:
                return {"exit_index": j, "exit_ts": bar.ts, "exit_price": target,
                        "exit_reason": "target", "bars_held": j - index}
        else:
            if bar.high >= stop:
                return {"exit_index": j, "exit_ts": bar.ts, "exit_price": stop,
                        "exit_reason": "stop", "bars_held": j - index}
            if bar.low <= target:
                return {"exit_index": j, "exit_ts": bar.ts, "exit_price": target,
                        "exit_reason": "target", "bars_held": j - index}
    bar = candles[end]
    return {"exit_index": end, "exit_ts": bar.ts, "exit_price": bar.close,
            "exit_reason": "time", "bars_held": end - index}


def trade_result(plan: LockedPlan, exit_info: dict, costs: CostModel) -> dict:
    money = costs.net_pnl(plan.side == "BUY", plan.entry, exit_info["exit_price"],
                          plan.qty, maker_entry=False, maker_exit=False)
    r_mult = None
    if plan.stop_distance > 0:
        move = (exit_info["exit_price"] - plan.entry)
        if plan.side == "SELL":
            move = -move
        r_mult = round(move / plan.stop_distance, 4)
    return {
        "exit_price": round(exit_info["exit_price"], 6),
        "exit_reason": exit_info["exit_reason"],
        "exit_time": _iso(exit_info["exit_ts"]),
        "bars_held": exit_info["bars_held"],
        "gross": round(money["gross"], 6),
        "fees": round(money["fees"], 6),
        "slippage": round(money["slippage"], 6),
        "net": round(money["net"], 6),
        "win": bool(money["net"] > 0),
        "r_multiple": r_mult,
    }


def _next_move_outcome(candles: Sequence[Candle], index: int,
                       max_hold: int = MAX_HOLD_BARS) -> dict:
    end = min(len(candles) - 1, index + int(max_hold))
    entry = candles[index].close
    nxt = candles[end].close if end > index else entry
    return {
        "bars": end - index,
        "next_close": round(nxt, 6),
        "move_pct": round((nxt / entry - 1.0) * 100.0, 4) if entry > 0 else None,
    }


def _empty_stats() -> dict:
    return {"events": 0, "accepted": 0, "trades": 0, "wins": 0, "losses": 0,
            "win_rate_pct": None, "gross": 0.0, "fees": 0.0, "slippage": 0.0,
            "net": 0.0, "final_equity": None}


def _finish_stats(stats: dict, start_equity: float) -> dict:
    for k in ("gross", "fees", "slippage", "net"):
        stats[k] = round(stats[k], 6)
    stats["final_equity"] = round(start_equity + stats["net"], 6)
    stats["win_rate_pct"] = (round(stats["wins"] / stats["trades"] * 100.0, 2)
                             if stats["trades"] else None)
    return stats


def run_replay(candles_by_symbol: dict[str, list[Candle]], *,
               timeframe: str = "",
               model: Optional[str] = None,
               cfg: Optional[LiveConfig] = None,
               costs: Optional[CostModel] = None,
               rules: Optional[RuleConfig] = None,
               max_events: int = 48,
               max_hold_bars: int = MAX_HOLD_BARS,
               cooldown_bars: int = EVENT_COOLDOWN_BARS,
               transport: Optional[Callable[[str, dict], dict]] = None,
               log_path: Optional[Path] = None,
               write_log: bool = True,
               only_kinds: Optional[Sequence[str]] = None,
               now: Optional[float] = None) -> dict:
    """Replay events on real candles: model-gated vs rule-based signals.

    Both sides use the SAME locked stop/target/size rules and the SAME cost
    model and cost gate.  The only difference is direction: rule event side
    versus the model proposal.  No look-ahead: an event at bar ``i`` is known
    at close of bar ``i``; exits use bars ``i+1`` onward.
    """
    cfg = cfg or LiveConfig()
    costs = costs or CostModel.from_config(cfg)
    rules = rules or RuleConfig()
    model_name = validate_model(model or active_model())
    start_equity = float(cfg.balance)
    model_eq = start_equity
    rule_eq = start_equity
    model_stats = _empty_stats()
    rule_stats = _empty_stats()
    calls: list[dict] = []
    model_busy_until = {s: -1 for s in candles_by_symbol}
    rule_busy_until = {s: -1 for s in candles_by_symbol}
    symbols_info: dict[str, dict] = {}
    token_sum = 0
    latency_sum = 0.0
    latency_n = 0
    event_total = 0

    queues: dict[str, list[Event]] = {}
    for symbol, candles in candles_by_symbol.items():
        events = scan_events(candles, symbol=symbol, timeframe=timeframe,
                             cooldown_bars=cooldown_bars)
        if only_kinds:
            wanted = set(only_kinds)
            events = [e for e in events if e.kind in wanted]
        queues[symbol] = events
        symbols_info[symbol] = {
            "bars": len(candles), "events": len(events),
            "first": _iso(candles[0].ts) if candles else None,
            "last": _iso(candles[-1].ts) if candles else None,
        }
    # Round-robin across symbols so the replay covers the whole panel fairly.
    order = list(candles_by_symbol.keys())
    cursor = {s: 0 for s in order}
    work: list[tuple[str, Event]] = []
    while len(work) < max_events:
        added = False
        for symbol in order:
            q = queues.get(symbol) or []
            idx = cursor[symbol]
            if idx < len(q):
                work.append((symbol, q[idx]))
                cursor[symbol] = idx + 1
                added = True
                if len(work) >= max_events:
                    break
        if not added:
            break
    for symbol, ev in work:
            candles = candles_by_symbol[symbol]
            event_total += 1
            # ---- model call (event-driven, once per event) ----
            rec = advise_event(
                ev, candles, cfg=cfg, costs=costs, rules=rules, model=model_name,
                transport=transport, write_log=False, equity=model_eq, now=now,
                source="replay")
            calls.append(rec)
            token_sum += int((rec.get("tokens") or {}).get("total_tokens") or 0)
            if rec.get("latency_ms"):
                latency_sum += float(rec["latency_ms"])
                latency_n += 1
            model_stats["events"] += 1
            rule_stats["events"] += 1

            # ---- model strategy ----
            outcome = _next_move_outcome(candles, ev.index, max_hold_bars)
            trade = None
            accepted = bool(rec.get("accepted"))
            if accepted and ev.index > model_busy_until.get(symbol, -1):
                side = rec["decision"]
                plan = locked_plan(side, ev.price, ev.atr, cfg, rules, model_eq)
                gate = cost_gate(plan, costs)
                if gate["passed"]:
                    exit_info = simulate_exit(candles, ev.index, side, plan.stop,
                                              plan.target, max_hold_bars)
                    if exit_info is not None:
                        tr = trade_result(plan, exit_info, costs)
                        trade = tr
                        model_eq += tr["net"]
                        model_stats["accepted"] += 1
                        model_stats["trades"] += 1
                        model_stats["gross"] += tr["gross"]
                        model_stats["fees"] += tr["fees"]
                        model_stats["slippage"] += tr["slippage"]
                        model_stats["net"] += tr["net"]
                        if tr["win"]:
                            model_stats["wins"] += 1
                        else:
                            model_stats["losses"] += 1
                        model_busy_until[symbol] = exit_info["exit_index"]
            outcome["model_trade"] = trade

            # ---- rule-based strategy ----
            rule_trade = None
            rule_plan = rec["rule"]["plan"]
            rule_gate = rec["rule"]["gate"]
            if rule_gate.get("passed") and ev.index > rule_busy_until.get(symbol, -1):
                plan = locked_plan(ev.rule_side, ev.price, ev.atr, cfg, rules, rule_eq)
                exit_info = simulate_exit(candles, ev.index, ev.rule_side, plan.stop,
                                          plan.target, max_hold_bars)
                if exit_info is not None:
                    tr = trade_result(plan, exit_info, costs)
                    rule_trade = tr
                    rule_eq += tr["net"]
                    rule_stats["accepted"] += 1
                    rule_stats["trades"] += 1
                    rule_stats["gross"] += tr["gross"]
                    rule_stats["fees"] += tr["fees"]
                    rule_stats["slippage"] += tr["slippage"]
                    rule_stats["net"] += tr["net"]
                    if tr["win"]:
                        rule_stats["wins"] += 1
                    else:
                        rule_stats["losses"] += 1
                    rule_busy_until[symbol] = exit_info["exit_index"]
            outcome["rule_trade"] = rule_trade
            rec["outcome"] = outcome
            if write_log:
                append_call(rec, log_path)

    model_stats = _finish_stats(model_stats, start_equity)
    rule_stats = _finish_stats(rule_stats, start_equity)
    diff = {
        "net": round(model_stats["net"] - rule_stats["net"], 6),
        "fees": round(model_stats["fees"] - rule_stats["fees"], 6),
        "trades": model_stats["trades"] - rule_stats["trades"],
        "win_rate_pct": (None if model_stats["win_rate_pct"] is None
                         or rule_stats["win_rate_pct"] is None
                         else round(model_stats["win_rate_pct"] - rule_stats["win_rate_pct"], 2)),
    }
    if diff["net"] > 0:
        better = "model"
    elif diff["net"] < 0:
        better = "rule"
    else:
        better = "tie"

    # data span from candles
    all_first = None
    all_last = None
    for candles in candles_by_symbol.values():
        if not candles:
            continue
        f, l = candles[0].ts, candles[-1].ts
        all_first = f if all_first is None else min(all_first, f)
        all_last = l if all_last is None else max(all_last, l)

    report = {
        "mode": "paper",
        "version": "model-event-advisor-1.0",
        "model": model_name,
        "model_label": FREE_MODELS[model_name]["label"],
        "free_only": True,
        "timeframe": timeframe,
        "data": {
            "source": "cached OKX public candles in data/pack_v3 (real, no key)",
            "symbols": symbols_info,
            "bars_total": sum(v["bars"] for v in symbols_info.values()),
            "first": _iso(all_first),
            "last": _iso(all_last),
        },
        "event_definition": {
            "level_breakout": f"close breaks prior {BREAKOUT_LOOKBACK}-bar high/low",
            "abnormal_volatility": f"bar range or move >= {VOL_ATR_MULT} x ATR(14)",
            "abnormal_volume": f"volume >= {VOLUME_MULT} x average({VOLUME_LOOKBACK})",
            "cooldown_bars": cooldown_bars,
            "max_hold_bars": max_hold_bars,
            "gate_win_rate_assumed": GATE_WIN_RATE,
        },
        "events": event_total,
        "calls": len(calls),
        "tokens": {"total": token_sum,
                   "avg_per_call": round(token_sum / len(calls), 1) if calls else 0},
        "latency_ms_avg": round(latency_sum / latency_n, 1) if latency_n else None,
        "cost_model": costs.as_dict(),
        "locked_rules": {
            "atr_mult": rules.atr_mult, "rr": rules.rr,
            "risk_per_trade": cfg.risk_per_trade,
            "max_position_fraction": cfg.max_position_fraction,
            "risk_cap_note": "stop, target and size come only from code; model cannot change them",
        },
        "model_strategy": model_stats,
        "rule_strategy": rule_stats,
        "difference": diff,
        "better": better,
        "jsonl": str(Path(log_path or default_log_path()).relative_to(ROOT))
        if str(Path(log_path or default_log_path())).startswith(str(ROOT))
        else str(log_path or default_log_path()),
    }
    return report


__all__ = [
    "FREE_MODELS", "DEFAULT_MODEL", "EVENT_BREAKOUT", "EVENT_VOLATILITY",
    "EVENT_VOLUME", "EVENT_KINDS", "Event", "LockedPlan", "advise_event",
    "active_model", "advisor_payload", "append_call", "build_prompt",
    "call_workers_ai", "candles_from_rows", "cost_gate", "detect_event_at",
    "load_calls", "load_selection", "locked_plan", "model_selection_payload",
    "live_log_path", "parse_proposal", "run_replay", "scan_events", "simulate_exit",
    "trade_result", "validate_model",
]
