"""Shadow advisor (paper, log-only).

Once per new bar for each symbol the on-duty Workers AI model is asked for a
direction on the current market state.  Its answer is written to
``reports/model_advisor/live_calls.jsonl`` (and a small shadow log) and is
NEVER used to open, block or change a trade.  It exists so we can see what
the model would have said next to the engine's own decision.

Enabled with ``BLACKBIRD_ADVISOR_SHADOW=1`` (default on when the advisor is
enabled).  Disable with ``BLACKBIRD_ADVISOR_SHADOW=0``.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from . import event_advisor as ea
from .feeds import AutoFeed, Candle

SHADOW_PROMPT = (
    "You are the shadow advisor for BlackBird (paper only). "
    "Given one market snapshot, reply with JSON only, no prose: "
    '{"side":"BUY|SELL|HOLD","reason":"max 15 words"}. '
    "No prices, stops, targets, size or leverage. "
    "If the picture is unclear, answer HOLD."
)
MIN_CANDLES = 50
WARMUP_CANDLES = 80

_RUN_LOCK = threading.Lock()


def shadow_enabled() -> bool:
    raw = (os.environ.get("BLACKBIRD_ADVISOR_SHADOW") or "1").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    return ea.advisor_enabled()


def state_path(cfg: Any) -> Path:
    var_dir = getattr(cfg, "var_dir", None) or (ea.ROOT / "var")
    return Path(var_dir) / "advisor_shadow_state.json"


def shadow_log_path(cfg: Any) -> Path:
    var_dir = getattr(cfg, "var_dir", None) or (ea.ROOT / "var")
    return Path(var_dir) / "advisor_shadow.jsonl"


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _atr(candles: Sequence[Candle], period: int = 14) -> float:
    if len(candles) < 2:
        return 0.0
    lo = max(1, len(candles) - period)
    trs = []
    for j in range(lo, len(candles)):
        c, p = candles[j], candles[j - 1]
        trs.append(max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close)))
    return sum(trs) / len(trs) if trs else 0.0


def market_trend(candles: Sequence[Candle]) -> str:
    """Simple 50-bar average comparison: up, down or flat."""
    if len(candles) < MIN_CANDLES:
        return "flat"
    last = candles[-1].close
    avg = sum(c.close for c in candles[-MIN_CANDLES:]) / MIN_CANDLES
    if avg <= 0:
        return "flat"
    diff = (last / avg - 1.0) * 100.0
    if diff > 0.2:
        return "up"
    if diff < -0.2:
        return "down"
    return "flat"


def build_messages(symbol: str, interval: str, candles: Sequence[Candle]) -> list[dict]:
    bar = candles[-1]
    atr = _atr(candles)
    lo = min(c.low for c in candles[-MIN_CANDLES:])
    hi = max(c.high for c in candles[-MIN_CANDLES:])
    trend = market_trend(candles)
    change = 0.0
    if len(candles) > MIN_CANDLES and candles[-MIN_CANDLES - 1].close > 0:
        change = (bar.close / candles[-MIN_CANDLES - 1].close - 1.0) * 100.0
    user = (
        f"symbol={symbol} tf={interval} close={bar.close:.6f} atr={atr:.6f} "
        f"change_50bars={change:.2f}% range_50bars_low={lo:.6f} "
        f"range_50bars_high={hi:.6f} trend={trend} "
        f"bar_range_atr={(bar.high - bar.low) / atr if atr > 0 else 0:.2f}. "
        "Return the JSON now."
    )
    return [
        {"role": "system", "content": SHADOW_PROMPT},
        {"role": "user", "content": user},
    ]


def shadow_answer(symbol: str, interval: str, candles: Sequence[Candle], *,
                  transport: Optional[Callable[[str, dict], dict]] = None,
                  now: Optional[float] = None) -> dict:
    """Ask the model once (no trading side effects) and return a record."""
    if len(candles) < MIN_CANDLES:
        raise ValueError(f"not enough candles: {len(candles)}")
    model_name = ea.validate_model(ea.active_model())
    ts_now = time.time() if now is None else float(now)
    messages = build_messages(symbol, interval, candles)
    try:
        reply = ea.call_workers_ai(model_name, messages, transport=transport)
    except Exception as exc:  # noqa: BLE001 - shadow must never raise
        reply = {"ok": False, "text": "", "latency_ms": 0.0, "tokens": {},
                 "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    if reply.get("ok"):
        proposal = ea.parse_proposal(reply.get("text", ""))
    else:
        proposal = {"side": "HOLD", "reason": "model unavailable",
                    "ignored_fields": [], "parsed_json": False}
    bar = candles[-1]
    return {
        "ts": ea._iso(ts_now),
        "ts_epoch": round(ts_now, 3),
        "mode": "paper",
        "source": "shadow",
        "model": model_name,
        "free_model": model_name in ea.FREE_MODELS,
        "latency_ms": reply.get("latency_ms", 0.0),
        "tokens": reply.get("tokens", {}),
        "error": reply.get("error", ""),
        "symbol": symbol,
        "timeframe": interval,
        "bar_ts": bar.ts,
        "bar_time": ea._iso(bar.ts),
        "price": bar.close,
        "atr": round(_atr(candles), 8),
        "trend": market_trend(candles),
        "proposal": {
            "side": proposal["side"],
            "reason": proposal["reason"],
            "ignored_fields": proposal.get("ignored_fields", []),
            "parsed_json": bool(proposal.get("parsed_json")),
            "text": str(reply.get("text", ""))[:400],
        },
        "accepted": False,
        "decision": "SHADOW_ONLY",
        "reason_code": "shadow_only",
    }


def record_shadow(cfg: Any, symbol: str, candles: Sequence[Candle], *,
                  transport: Optional[Callable[[str, dict], dict]] = None,
                  now: Optional[float] = None) -> dict:
    """Make the call and write it to the live calls log and the shadow log."""
    rec = shadow_answer(symbol, str(getattr(cfg, "interval", "60")), candles,
                        transport=transport, now=now)
    ea.append_call(rec, ea.live_log_path())
    try:
        from . import analyst_forward
        analyst_forward.forward_event("advisor_call", {
            "model": rec.get("model"), "symbol": rec.get("symbol"),
            "decision": rec.get("decision"), "reason_code": rec.get("reason_code"),
            "source": rec.get("source"), "free_model": rec.get("free_model"),
            "error": rec.get("error"),
        }, ts=rec.get("ts_epoch"))
    except Exception:  # noqa: BLE001 - forwarding is best effort
        pass
    try:
        target = shadow_log_path(cfg)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": rec["ts"], "symbol": symbol, "bar_ts": rec["bar_ts"],
                "model": rec["model"], "side": rec["proposal"]["side"],
                "reason": rec["proposal"]["reason"], "error": rec["error"],
                "latency_ms": rec["latency_ms"],
            }, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return rec


def maybe_shadow_call(cfg: Any, feed: Any = None) -> bool:
    """Spawn one background shadow call for the current symbol if its bar
    has not been checked yet.  Never blocks the trading cycle."""
    if not shadow_enabled():
        return False
    symbol = str(getattr(cfg, "symbol", "") or "")
    if not symbol:
        return False
    if not _RUN_LOCK.acquire(blocking=False):
        return False
    interval = str(getattr(cfg, "interval", "60"))

    def run() -> None:
        try:
            target = state_path(cfg)
            f = feed or AutoFeed(getattr(cfg, "feed", "auto"))
            candles = f.candles(symbol, interval, WARMUP_CANDLES)
            if len(candles) < MIN_CANDLES:
                return
            bar_ts = candles[-1].ts
            state = _load_state(target)
            if state.get(symbol) == bar_ts:
                return  # this bar was already checked
            state[symbol] = bar_ts
            _save_state(target, state)
            record_shadow(cfg, symbol, candles)
        except Exception:  # noqa: BLE001 - shadow must never break the engine
            pass
        finally:
            _RUN_LOCK.release()

    threading.Thread(target=run, name=f"advisor-shadow-{symbol}",
                     daemon=True).start()
    return True
