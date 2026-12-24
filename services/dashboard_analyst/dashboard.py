"""Build the server-2 dashboard data tree from the log stream + analysis.

The dashboard on server 2 reads only this store (the received single-line
stream plus persisted interpretations).  Missing values stay ``None`` (the UI
shows «نامشخص»); nothing is invented.  Semantic keys are fixed and validated
by ``blackbird.live.semantic``; raw colours never go to the browser.
"""
from __future__ import annotations

import time
from typing import Any, Optional

from . import analyst as svc

try:  # repo layout (run from repo root / module)
    from blackbird.live import semantic
except Exception:  # pragma: no cover - standalone folder fallback
    semantic = None  # type: ignore

_FALLBACK_KEYS = ("profit", "loss", "risk", "onduty", "veto", "error", "quiet", "unknown")


def _key(value: Any) -> str:
    if semantic is not None:
        return semantic.sanitize_key(value, "unknown")
    return value if isinstance(value, str) and value in _FALLBACK_KEYS else "unknown"


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and abs(out) != float("inf") else None


def _overall(**kw) -> str:
    if semantic is not None:
        return semantic.overall_meaning(**kw)
    if kw.get("halted"):
        return "risk"
    if int(kw.get("errors") or 0) > 0:
        return "error"
    if int(kw.get("closed_trades") or 0) > 0:
        pnl = _num(kw.get("realized_pnl"))
        if pnl is not None and pnl > 0:
            return "profit"
        if pnl is not None and pnl < 0:
            return "loss"
    if int(kw.get("vetoes") or 0) > 0:
        return "veto"
    if int(kw.get("active_lanes") or 0) > 0 or int(kw.get("lines") or 0) > 0:
        return "onduty"
    return "quiet"


def _label(meaning: str) -> dict:
    if semantic is not None:
        entry = semantic.resolve(meaning) or semantic.resolve("unknown")
        assert entry is not None
        return {"meaning": entry["key"], "label_fa": entry["label_fa"],
                "symbol": entry["symbol"], "glyph": entry["glyph"], "cls": entry["cls"]}
    return {"meaning": _key(meaning), "label_fa": "", "symbol": "", "glyph": "dot", "cls": "sem-unknown"}


def _risk_block(lines: list[dict]) -> dict:
    latest: dict = {}
    for rec in reversed(lines):
        if rec.get("kind") == "risk" and isinstance(rec.get("data"), dict):
            latest = rec["data"]
            break
    halted = bool(latest.get("halted")) if "halted" in latest else None
    drawdown = _num(latest.get("drawdown_pct"))
    drawdown_limit = _num(latest.get("drawdown_limit_pct"))
    daily = _num(latest.get("daily_loss_pct"))
    daily_limit = _num(latest.get("daily_limit_pct"))
    ratio = None
    for used, lim in ((drawdown, drawdown_limit), (daily, daily_limit)):
        if used is not None and lim is not None and lim > 0:
            r = used / lim
            ratio = r if ratio is None else max(ratio, r)
    if semantic is not None:
        meaning = semantic.meaning_for_risk(latest) if latest else "quiet"
    else:
        meaning = "risk" if halted else ("onduty" if latest else "quiet")
    if ratio is None:
        level = "risk-high" if halted else "risk-low"
    elif ratio >= 0.75 or halted:
        level = "risk-high"
    elif ratio >= 0.4:
        level = "risk-mid"
    else:
        level = "risk-low"
    return {
        "available": bool(latest),
        "equity": _num(latest.get("equity")),
        "drawdown_pct": drawdown,
        "drawdown_limit_pct": drawdown_limit,
        "daily_loss_pct": daily,
        "daily_limit_pct": daily_limit,
        "halted": halted,
        "usage_ratio": round(ratio, 4) if ratio is not None else None,
        "level": level,
        "meaning": _key(meaning),
        "ts": next((r.get("ts") for r in reversed(lines) if r.get("kind") == "risk"), None),
    }


def _lane_meaning(active: bool, events: int, errors: int) -> str:
    if active:
        return "error" if errors > 0 else "onduty"
    if events > 0:
        return "quiet"
    return "quiet"


def build_dashboard(store: svc.Store, *, limit: int = 200,
                    now: Optional[float] = None) -> dict:
    now = time.time() if now is None else float(now)
    try:
        lim = max(1, min(500, int(limit)))
    except (TypeError, ValueError):
        lim = 200
    stream = getattr(store, "stream", None)
    lines = stream.read_lines(limit=None) if stream is not None else []
    tree = stream.tree() if stream is not None else {"total": 0, "sources": {}, "kinds": {}}
    recent = lines[-lim:] if lim else lines

    closed: list[dict] = []
    opened: list[dict] = []
    realized = 0.0
    has_realized = False
    errors = 0
    vetoes = 0
    allows = 0
    watches_note = 0
    watches_quiet = 0
    advisor_calls = 0
    free_outcomes = 0
    gemini_events = 0
    last_ts: Optional[float] = None
    last_onduty_change: Optional[dict] = None

    for rec in lines:
        ts = _num(rec.get("ts"))
        if ts is not None:
            last_ts = ts if last_ts is None else max(last_ts, ts)
        kind = rec.get("kind")
        data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
        if kind == "trade_closed":
            pnl = _num(data.get("pnl"))
            raw_meaning = rec.get("meaning")
            if (raw_meaning is None or raw_meaning == "unknown") and semantic is not None:
                raw_meaning = semantic.meaning_for_pnl(pnl)
            row = {"ts": rec.get("ts"), "time": rec.get("time"),
                   "symbol": data.get("symbol"), "side": data.get("side"),
                   "pnl": pnl, "reason": data.get("reason"),
                   "meaning": _key(raw_meaning)}
            closed.append(row)
            if pnl is not None:
                realized += pnl
                has_realized = True
        elif kind == "trade_opened":
            opened.append({"ts": rec.get("ts"), "time": rec.get("time"),
                           "symbol": data.get("symbol"), "side": data.get("side"),
                           "entry": _num(data.get("entry")), "meaning": "onduty"})
        elif kind == "engine_error" or kind == "error":
            errors += 1
        elif kind == "watch_error":
            errors += 1
            gemini_events += 1
        elif kind == "proposal_vetoed":
            vetoes += 1
            gemini_events += 1
        elif kind == "proposal_allowed":
            allows += 1
            gemini_events += 1
        elif kind == "watch_note":
            watches_note += 1
            gemini_events += 1
        elif kind == "watch_quiet":
            watches_quiet += 1
            gemini_events += 1
        elif kind == "advisor_call":
            advisor_calls += 1
        elif kind == "model_free_outcome":
            free_outcomes += 1
        elif kind == "onduty_state":
            last_onduty_change = {"ts": rec.get("ts"), "data": data}

    wins = sum(1 for t in closed if isinstance(t.get("pnl"), (int, float)) and t["pnl"] > 0)
    losses = sum(1 for t in closed if isinstance(t.get("pnl"), (int, float)) and t["pnl"] < 0)
    risk = _risk_block(lines)
    open_positions = max(0, len(opened) - len(closed))
    active_lanes = sum(1 for on in (
        watches_note + watches_quiet + vetoes + allows > 0 and errors == 0,
        advisor_calls > 0,
    ) if on)

    overall_key = _overall(
        errors=errors, halted=bool(risk.get("halted")),
        realized_pnl=realized if has_realized else None,
        closed_trades=len(closed), vetoes=vetoes,
        lines=len(lines), active_lanes=active_lanes,
    )

    analyst_block = svc.dashboard_payload(store, limit=5, now=now)
    interps = []
    for item in analyst_block.get("interpretations") or []:
        rec = dict(item)
        rec["meaning"] = _key(rec.get("meaning"))
        interps.append(rec)

    ai = {
        "gemini": {
            "watch_note": watches_note, "watch_quiet": watches_quiet,
            "watch_errors": sum(1 for r in lines if r.get("kind") == "watch_error"),
            "veto_allow": allows, "veto_veto": vetoes,
            "meaning": _key(_lane_meaning(watches_note + watches_quiet + vetoes + allows > 0,
                                          gemini_events, sum(1 for r in lines if r.get("kind") == "watch_error"))),
        },
        "advisor": {
            "calls": advisor_calls,
            "meaning": _key(_lane_meaning(advisor_calls > 0, advisor_calls, 0)),
        },
        "model_free": {
            "outcomes": free_outcomes,
            "meaning": _key(_lane_meaning(free_outcomes > 0, free_outcomes, 0)),
        },
    }

    log_rows = []
    for rec in recent:
        log_rows.append({
            "id": rec.get("id"), "ts": rec.get("ts"), "time": rec.get("time"),
            "source": rec.get("source"), "kind": rec.get("kind"),
            "level": rec.get("level"), "meaning": _key(rec.get("meaning")),
            "data": rec.get("data") if isinstance(rec.get("data"), dict) else {},
        })

    latest_risk_ts = None
    for rec in reversed(lines):
        if rec.get("kind") == "risk":
            latest_risk_ts = rec.get("ts")
            break
    risk["ts"] = latest_risk_ts

    return {
        "ok": True,
        "available": bool(lines or interps),
        "generated_at": now,
        "source": "stream_store",
        "stream": {
            "stored": int(tree.get("total", len(lines))),
            "retained": len(lines),
            "shown": len(log_rows),
            "last_ts": last_ts,
        },
        "overall": _label(overall_key),
        "semantic_keys": list(_FALLBACK_KEYS),
        "summary": {
            "closed_trades": len(closed), "wins": wins, "losses": losses,
            "realized_pnl": round(realized, 4) if has_realized else None,
            "open_positions": open_positions,
            "errors": errors, "vetoes": vetoes, "allows": allows,
        },
        "risk": risk,
        "ai": ai,
        "onduty_change": last_onduty_change,
        "trades": {"closed": closed[-50:], "opened": opened[-20:]},
        "tree": tree,
        "log": log_rows,
        "interpretations": interps,
        "layout": analyst_block.get("layout"),
        "events_stored": analyst_block.get("events_stored", 0),
        "cursor": analyst_block.get("cursor", 0),
    }


__all__ = ["build_dashboard"]
