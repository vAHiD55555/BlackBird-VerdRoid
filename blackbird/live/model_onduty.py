"""Model-on-duty state and last-session results from AI Router + Core files.

All numbers come from real router records and engine trade files. Missing
values stay ``None`` so the dashboard can show «نامشخص» instead of guessing.
"""
from __future__ import annotations

import time
from typing import Any, Optional

from .performance_data import (
    _num,
    _parse_ts,
    _iso,
    _var_dir,
    _load_trades,
    _engine_live,
)
from .performance_ai import fetch_ai_router, _stats_seconds


def _advisor_live_calls() -> list[dict]:
    """Live advisor calls (separate from replay). Returns [] on any error."""
    try:
        from . import event_advisor
        return list(event_advisor.load_calls(path=event_advisor.live_log_path(), limit=None) or [])
    except Exception:
        return []


def _advisor_enabled() -> bool:
    try:
        from . import event_advisor
        return bool(event_advisor.advisor_enabled())
    except Exception:
        return False
from .model_onduty_parse import (
    _collect_entries,
    _collect_interval_sessions,
    _build_sessions,
    _resolve_completed,
    _first_str,
    _first_num,
)

_PROVIDER_ROUTE_FA = "Workers AI از طریق AI Router"


# ---------- stats / quality ----------
def _stats_summary(stats_payload: Any, completed: list[dict],
                   open_session: Optional[dict], now: float) -> dict:
    out = {"on_duty_hours": None, "ai_on_duty_sessions": None, "total_requests": None}
    if isinstance(stats_payload, dict):
        candidates = [stats_payload]
        for key in ("stats", "data", "summary", "totals", "on_duty", "duty", "model_on_duty"):
            sub = stats_payload.get(key)
            if isinstance(sub, dict):
                candidates.append(sub)
        for obj in candidates:
            if out["ai_on_duty_sessions"] is None:
                val = _first_num(obj, ("ai_on_duty_sessions", "on_duty_sessions",
                                       "duty_sessions", "sessions"))
                if val is not None:
                    out["ai_on_duty_sessions"] = int(val)
            if out["total_requests"] is None:
                val = _first_num(obj, ("total_requests", "requests_total", "requests",
                                       "total_requests_count", "total_answers", "answers"))
                if val is not None:
                    out["total_requests"] = int(val)
    seconds = _stats_seconds(stats_payload)
    if seconds is not None:
        out["on_duty_hours"] = round(max(0.0, seconds) / 3600.0, 4)
    elif completed or open_session:
        total = sum(float(s["end"]) - float(s["start"]) for s in completed)
        if open_session:
            total += max(0.0, now - float(open_session["start"]))
        out["on_duty_hours"] = round(total / 3600.0, 4)
        if out["ai_on_duty_sessions"] is None:
            out["ai_on_duty_sessions"] = len(completed) + (1 if open_session else 0)
    return out


def _collect_quality_records(obj: Any, depth: int = 0) -> list[dict]:
    if depth > 4:
        return []
    out: list[dict] = []
    if isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict):
                out.append(item)
                out.extend(_collect_quality_records(item, depth + 1))
            elif isinstance(item, list):
                out.extend(_collect_quality_records(item, depth + 1))
    elif isinstance(obj, dict):
        record_keys = ("quality_type", "quality", "tags", "today_neurons",
                       "neurons_today", "daily_neurons", "budget", "neurons")
        if any(k in obj for k in ("model", "model_id", "model_name")) or any(k in obj for k in record_keys):
            out.append(obj)
        container_keys = ("models", "history", "data", "items", "records",
                          "per_model", "model_history", "leaderboard", "entries")
        for key in container_keys:
            if key in obj:
                out.extend(_collect_quality_records(obj[key], depth + 1))
        for key, val in obj.items():
            if key in container_keys:
                continue
            if isinstance(val, dict) and any(k in val for k in record_keys):
                rec = dict(val)
                if not rec.get("model"):
                    rec["model"] = key
                out.append(rec)
    return out


def _quality_model_name(rec: dict) -> str:
    return str(rec.get("model") or rec.get("model_id") or rec.get("model_name")
               or rec.get("name") or rec.get("id") or "").strip().lower()


def _quality_latest(records: list[dict]) -> dict:
    def sort_key(rec: dict) -> float:
        for key in ("ts", "timestamp", "time", "at", "date", "updated_at"):
            val = _parse_ts(rec.get(key))
            if val is not None:
                return val
        return 0.0
    return sorted(records, key=sort_key)[-1]


def _quality_info(payload: Any, model: Optional[str]) -> dict:
    out = {
        "available": False, "model": model, "quality_type": None,
        "tags": None, "today_neurons": None, "budget": None, "provider": None,
    }
    if not model or payload is None:
        return out
    records = _collect_quality_records(payload)
    target = model.strip().lower()
    matches = [r for r in records if _quality_model_name(r) == target]
    if not matches:
        return out
    rec = _quality_latest(matches)
    for key in ("quality_type", "quality", "tier", "class", "level", "type"):
        val = rec.get(key)
        if isinstance(val, str) and val.strip():
            out["quality_type"] = val.strip()
            break
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            out["quality_type"] = val
            break
        if isinstance(val, dict):
            qv = _first_str(val, ("type", "quality", "quality_type", "label", "name"))
            if qv:
                out["quality_type"] = qv
                break
    for key in ("tags", "labels", "badges"):
        val = rec.get(key)
        if isinstance(val, list):
            out["tags"] = [str(x) for x in val if isinstance(x, (str, int, float))]
            break
        if isinstance(val, str) and val.strip():
            out["tags"] = [x.strip() for x in val.split(",") if x.strip()]
            break
    today = _first_num(rec, ("today_neurons", "neurons_today", "daily_neurons",
                             "neurons_today_used", "today_neuron_count"))
    if today is None:
        for container in ("usage", "today", "neurons_usage", "daily"):
            sub = rec.get(container)
            if isinstance(sub, dict):
                today = _first_num(sub, ("neurons", "today_neurons", "used", "count", "total"))
                if today is not None:
                    break
    out["today_neurons"] = today
    for key in ("budget", "daily_budget", "neuron_budget", "neurons_budget",
                "budget_today", "daily_neuron_budget", "limit", "quota"):
        val = rec.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            out["budget"] = float(val)
            break
        if isinstance(val, str) and val.strip():
            out["budget"] = val.strip()
            break
        if isinstance(val, dict):
            picked = {k: float(val[k]) for k in ("limit", "total", "budget", "used", "remaining", "left")
                      if _num(val.get(k)) is not None}
            if picked:
                out["budget"] = picked
                break
    if out["budget"] is None and isinstance(rec.get("usage"), dict):
        usage = rec["usage"]
        for key in ("budget", "limit", "quota"):
            val = _num(usage.get(key))
            if val is not None:
                out["budget"] = val
                break
    out["provider"] = _first_str(rec, ("provider", "route", "backend"))
    out["available"] = True
    return out


# ---------- window results ----------
def _trade_result(trades: list[dict], start: Optional[float], end: Optional[float],
                  source_known: bool) -> dict:
    empty = {"realized_pnl": None, "trades": None, "wins": None, "losses": None,
             "win_rate_pct": None}
    if not source_known or start is None or end is None:
        return empty
    rows = []
    for t in trades:
        ts = t.get("closed") if t.get("closed") is not None else t.get("opened")
        if ts is None:
            continue
        ts_val = float(ts)
        if start - 1e-6 <= ts_val <= end + 1e-6:
            rows.append(t)
    pnl = sum(float(t.get("pnl") or 0.0) for t in rows)
    wins = sum(1 for t in rows if float(t.get("pnl") or 0.0) > 0)
    losses = sum(1 for t in rows if float(t.get("pnl") or 0.0) < 0)
    return {
        "realized_pnl": round(pnl, 6),
        "trades": len(rows),
        "wins": wins,
        "losses": losses,
        "win_rate_pct": round(wins / len(rows) * 100.0, 2) if rows else None,
    }


def _requests_in(requests: list[dict], start: float, end: float) -> list[dict]:
    return [r for r in requests if start - 1e-6 <= r["ts"] <= end + 1e-6]


def _last_reply(requests: list[dict]) -> Optional[dict]:
    if not requests:
        return None
    rec = sorted(requests, key=lambda r: r["ts"])[-1]
    return {
        "ts": rec["ts"], "time": rec["time"], "ok": rec.get("ok"),
        "tokens": rec.get("tokens"), "latency_ms": rec.get("latency_ms"),
        "model": rec.get("model"), "text": rec.get("text"), "error": rec.get("error"),
    }


def _last_event(events: list[dict], start: Optional[float], end: Optional[float],
                fallback_event: Optional[str], fallback_ts: Optional[float],
                model: Optional[str]) -> Optional[dict]:
    if start is not None and end is not None:
        in_window = [e for e in events if start - 1e-6 <= e["ts"] <= end + 1e-6]
        if in_window:
            rec = sorted(in_window, key=lambda e: e["ts"])[-1]
            return {
                "ts": rec["ts"], "time": _iso(rec["ts"]),
                "event": rec.get("event") or fallback_event,
                "model": rec.get("model") or model, "text": rec.get("text"),
            }
    if fallback_event is not None and fallback_ts is not None:
        return {
            "ts": fallback_ts, "time": _iso(fallback_ts), "event": fallback_event,
            "model": model, "text": None,
        }
    return None


def _resolve_provider(session: Optional[dict], session_requests: list[dict],
                      quality: dict) -> tuple[Optional[str], Optional[str], Optional[str]]:
    raw = None
    if session and session.get("provider"):
        raw = str(session["provider"]).strip()
    if not raw:
        providers = [r.get("provider") for r in session_requests if r.get("provider")]
        if providers:
            raw = str(providers[-1]).strip()
    if not raw and quality.get("provider"):
        raw = str(quality["provider"]).strip()
    provider = None
    if raw:
        low = raw.lower()
        if "workers" in low or "cloudflare" in low or "cf" == low:
            provider = raw
        elif "router" not in low:
            provider = raw
    if not provider and quality.get("provider") and "router" not in str(quality["provider"]).lower():
        provider = str(quality["provider"])
    if not provider:
        provider = "Workers AI"
    route = "AI Router"
    if raw and "router" in raw.lower():
        route = raw
    label = _PROVIDER_ROUTE_FA
    if provider.strip() != "Workers AI" or route.strip() != "AI Router":
        label = f"{provider} از طریق {route}"
    return provider, route, label


def _missing_fields(state: str, model: Optional[str], decisions: Optional[int],
                    tr: dict, last_reply: Optional[dict], quality: dict) -> list[str]:
    missing: list[str] = []
    if not model:
        missing.append("model")
    if decisions is None:
        missing.append("decisions")
    for key in ("realized_pnl", "trades", "wins", "losses"):
        if tr.get(key) is None:
            missing.append(key)
    if last_reply is None:
        missing.append("last_reply")
    if not quality.get("available"):
        missing.append("quality")
    if state == "unknown":
        missing.append("state")
    return missing


def build_on_duty(cfg: Any = None, *, now: Optional[float] = None,
                  router: Optional[dict] = None, trades: Optional[list[dict]] = None,
                  live: Optional[dict] = None) -> dict:
    now = time.time() if now is None else float(now)
    if router is None:
        router = fetch_ai_router()
    router = router if isinstance(router, dict) else {}
    logs_payload = router.get("logs")
    stats_payload = router.get("stats")
    quality_payload = router.get("quality")
    errors = router.get("errors") if isinstance(router.get("errors"), dict) else {}
    logs_ok = isinstance(logs_payload, (dict, list))
    stats_ok = isinstance(stats_payload, (dict, list))
    router_ok = bool(router.get("ok")) and (logs_ok or stats_ok or quality_payload is not None)

    if trades is None:
        live_data = live if live is not None else _engine_live(cfg, now)
        trades = _load_trades(cfg, live_data.get("live") or None)
    else:
        live_data = live or {}
    var = _var_dir(cfg)
    source_known = bool(trades) or bool(live_data.get("has_live")) or bool(live_data.get("has_broker")) or any(
        (var / name).exists() for name in ("trades.jsonl", "live_state.json", "broker_paper.json")
    )

    entries = _collect_entries(router) if router_ok else []
    explicit = _collect_interval_sessions(router) if router_ok else []
    completed, open_session, requests, events = _build_sessions(entries, explicit)
    completed = _resolve_completed(completed, requests)
    stats = _stats_summary(stats_payload, completed, open_session, now)

    state = "unknown"
    reason: Optional[str] = None
    active_session: Optional[dict] = None
    last_session: Optional[dict] = None
    if not router_ok:
        reason = "دادهٔ روتر هوش مصنوعی در دسترس نیست."
    elif open_session is not None:
        state = "active"
        active_session = open_session
    elif completed:
        state = "stopped"
        last_session = completed[-1]
    elif (stats.get("ai_on_duty_sessions") == 0) or (
        stats.get("on_duty_hours") is not None and stats.get("on_duty_hours") <= 0
    ):
        state = "never"
        reason = "هنوز مدلی در روتر کشیک نشده است."
    else:
        state = "unknown"
        if stats.get("on_duty_hours") is not None:
            reason = "بازه‌های حضور مدل در روتر موجود نیست."
        else:
            reason = "دادهٔ حضور مدل در روتر ثبت نشده است."

    model: Optional[str] = None
    start: Optional[float] = None
    end: Optional[float] = None
    last_reply: Optional[dict] = None
    last_event: Optional[dict] = None
    session_requests: list[dict] = []
    decisions: Optional[int] = None
    active_flag: Optional[bool] = None
    if state in ("active", "stopped"):
        active_flag = state == "active"
        if state == "active":
            session = active_session or {}
            start = float(session["start"])
            end = max(now, start)
            stop_ts = None
        else:
            session = last_session or {}
            start = float(session["start"])
            end = float(session["end"])
            stop_ts = end
        session_requests = _requests_in(requests, start, end)
        model = session.get("model") or None
        if not model:
            models = [r["model"] for r in session_requests if r.get("model")]
            if models:
                model = models[-1]
        if not model:
            in_events = [e.get("model") for e in events if e.get("model")
                         and start - 1e-6 <= e["ts"] <= end + 1e-6]
            if in_events:
                model = in_events[-1]
        if state == "active":
            last_reply = _last_reply(session_requests)
            last_event = _last_event(events, start, end, "on_duty", start, model)
            stopped_at = None
        else:
            last_reply = _last_reply(session_requests)
            last_event = _last_event(events, start, end, "off_duty", stop_ts, model)
            stopped_at = stop_ts
        decisions = len(session_requests) if logs_ok else None
        quality = _quality_info(quality_payload, model)
        provider, route, provider_route_fa = _resolve_provider(session, session_requests, quality)
        tr = _trade_result(trades, start, end, source_known)
        hours = round(max(0.0, end - start) / 3600.0, 4)
        window = {
            "start": start, "start_iso": _iso(start),
            "end": end, "end_iso": _iso(end),
            "hours": hours, **tr,
            "decisions": decisions, "requests": decisions,
        }
    else:
        stop_ts = None
        if state == "never":
            active_flag = False
        quality = _quality_info(quality_payload, None)
        provider = route = provider_route_fa = None
        tr = {"realized_pnl": None, "trades": None, "wins": None, "losses": None,
              "win_rate_pct": None}
        window = {
            "start": None, "start_iso": None, "end": None, "end_iso": None,
            "hours": None, **tr, "decisions": None, "requests": None,
        }

    # Advisor fallback: when the AI router has no duty records but the event
    # advisor (paper mode) has made live calls, surface the advisor model and
    # its last result so the on-duty card is not empty.
    advisor_calls = _advisor_live_calls() if _advisor_enabled() else []
    if advisor_calls and state not in ("active", "stopped"):
        state = "stopped"
        active_flag = False
        last_live = advisor_calls[-1]
        advisor_ts = _parse_ts(last_live.get("ts"))
        model = last_live.get("model") or model
        last_reply = {
            "ts": advisor_ts,
            "time": _iso(advisor_ts),
            "ok": True,
            "tokens": last_live.get("tokens"),
            "latency_ms": last_live.get("latency_ms"),
            "model": last_live.get("model"),
            "text": (last_live.get("proposal") or {}).get("reason"),
            "error": last_live.get("error"),
        }
        last_event = {
            "ts": advisor_ts,
            "time": _iso(advisor_ts),
            "event": (last_live.get("event") or {}).get("kind"),
            "model": last_live.get("model"),
            "text": (last_live.get("proposal") or {}).get("reason"),
        }
        quality = _quality_info(quality_payload, model)
        provider, route, provider_route_fa = ("Workers AI", "AI Router",
                                             "Workers AI از طریق AI Router")
        tr = {"realized_pnl": None, "trades": None, "wins": None,
              "losses": None, "win_rate_pct": None}
        start = advisor_ts
        end = advisor_ts
        stop_ts = advisor_ts
        decisions = len(advisor_calls)
        window = {
            "start": start, "start_iso": _iso(start),
            "end": end, "end_iso": _iso(end),
            "hours": 0, **tr,
            "decisions": decisions, "requests": decisions,
        }
        reason = None

    # Always expose every AI worker that is actually calling: Gemini watchman,
    # Workers AI advisor and the (off) free-rein trader.  When the router has
    # no open duty session but a live lane is calling, the card must be active
    # instead of a forever "stopped" card.
    ai_gemini = advisor_block = free_block = None
    lanes: list[dict] = []
    try:
        from . import ai_activity
        ai_gemini = ai_activity.gemini_dashboard_status(cfg, now=now)
        advisor_block = ai_activity.advisor_dashboard_status(cfg, now=now)
        free_block = ai_activity.model_free_dashboard_status(cfg, now=now)
        lanes = ai_activity.lanes(cfg, gemini=ai_gemini, advisor=advisor_block, free=free_block)
        live_lanes = [lane for lane in lanes if lane.get("open")]
        if live_lanes and state != "active":
            state = "active"
            active_flag = True
            reason = None
            if decisions is None:
                decisions = 0
            if last_reply is None:
                lane = live_lanes[0]
                if lane.get("id") == "gemini_onduty":
                    rec = ai_gemini.get("last_veto") or ai_gemini.get("last_watch")
                    if isinstance(rec, dict):
                        ts = rec.get("ts") or _parse_ts(rec.get("time"))
                        last_event = {
                            "ts": ts, "time": _iso(ts),
                            "event": "gemini_onduty", "model": rec.get("model"),
                            "text": rec.get("reason") or rec.get("watch"),
                        }
                        last_reply = {
                            "ts": ts, "time": _iso(ts), "ok": True,
                            "tokens": None, "latency_ms": rec.get("latency_ms"),
                            "model": rec.get("model"),
                            "text": rec.get("reason") or rec.get("watch"), "error": None,
                        }
                elif lane.get("id") == "model_advisor" and isinstance(advisor_block.get("last_call"), dict):
                    rec = advisor_block["last_call"]
                    ts = advisor_block.get("last_call_ts")
                    last_event = {
                        "ts": ts, "time": _iso(ts),
                        "event": (rec.get("event") or {}).get("kind") if isinstance(rec.get("event"), dict) else "advisor_call",
                        "model": rec.get("model"),
                        "text": (rec.get("proposal") or {}).get("reason") if isinstance(rec.get("proposal"), dict) else None,
                    }
                    last_reply = {
                        "ts": ts, "time": _iso(ts), "ok": True,
                        "tokens": rec.get("tokens"), "latency_ms": rec.get("latency_ms"),
                        "model": rec.get("model"), "text": last_event["text"], "error": rec.get("error"),
                    }
            if model is None:
                model = (ai_gemini.get("model") if ai_gemini else None) or (advisor_block.get("active_model") if advisor_block else None)
            if provider is None:
                provider, route, provider_route_fa = ("Gemini", "Gemini API", "Gemini (دیده‌بان کشیک)")
    except Exception:  # noqa: BLE001 - keep the router card even if extras fail
        lanes = []

    buffy_block = None
    try:
        from . import buffy_trader
        buffy_block = buffy_trader.status_payload(cfg, now=now)
    except Exception:  # noqa: BLE001 - Buffy card must never break the duty card
        buffy_block = None

    missing = _missing_fields(state, model, decisions, tr, last_reply, quality)
    active_model = model if state == "active" else None
    last_model = model if state == "stopped" else None
    live_lane_ids = [lane.get("id") for lane in lanes if lane.get("open")]
    return {
        "ok": True,
        "generated_at": now,
        "source": "ai_router+engine_files+gemini_onduty+model_advisor",
        "available": state in ("active", "stopped", "never") or bool(live_lane_ids),
        "state": state,
        "active": active_flag,
        "reason_fa": reason,
        "model": model,
        "active_model": active_model,
        "last_model": last_model,
        "provider": provider,
        "route": route,
        "provider_route_fa": provider_route_fa,
        "on_duty_since": start if state == "active" else None,
        "on_duty_since_iso": _iso(start) if state == "active" else None,
        "stopped_at": stop_ts,
        "stopped_at_iso": _iso(stop_ts),
        "duty_start": start,
        "duty_end": end if state == "stopped" else None,
        "window": window,
        "realized_pnl": tr["realized_pnl"],
        "trades_count": tr["trades"],
        "wins": tr["wins"],
        "losses": tr["losses"],
        "decisions": decisions,
        "last_reply": last_reply,
        "last_event": last_event,
        "quality": quality,
        "stats": stats,
        "router": {
            "ok": bool(router.get("ok")),
            "errors": errors,
            "logs_available": logs_ok,
            "quality_available": quality_payload is not None or quality.get("available", False),
        },
        "missing": missing,
        "lanes": lanes,
        "live_lanes": live_lane_ids,
        "gemini_onduty": ai_gemini,
        "model_advisor": advisor_block,
        "model_free": free_block,
        "buffy_trader": buffy_block,
        "notes_fa": "داده‌ها از روتر هوش مصنوعی، دیده‌بان جمنای، مشاور Workers AI و پرونده‌های معاملات Core خوانده می‌شوند؛ مقدار ناموجود نامشخص است.",
    }
