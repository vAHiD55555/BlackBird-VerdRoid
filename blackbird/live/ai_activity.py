"""Unified AI activity blocks for the dashboard APIs.

Shows every AI worker that is actually calling, with clear labels, counts and
the window of each counter:

* Gemini watchman (``gemini_onduty``) — counters come from the journal.
* Workers AI advisor (``model_advisor``) — live call log, fresh every read.
* Gemini free-rein trader (``model_free``) — on/off plus its closed record.

Missing data stays ``None`` (the UI shows «نامشخص»); nothing is invented.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Optional

from .performance_data import _num, _parse_ts, _iso, _var_dir

ACTIVE_WINDOW_GEMINI_SEC = 1200.0
ACTIVE_WINDOW_ADVISOR_SEC = 3600.0

WINDOW_LABELS_FA = {
    "calls_today": "امروز (ریست ۰۰:۰۰ UTC = ۰۳:۳۰ تهران)",
    "watch_quiet": "کل دوره (ژورنال)",
    "watch_note": "کل دوره (ژورنال)",
    "watch_errors": "کل دوره (ژورنال)",
    "veto_allow": "کل دوره (ژورنال)",
    "veto_veto": "کل دوره (ژورنال)",
    "watch_skipped": "کل دوره (پرونده وضعیت)",
    "advisor_calls": "کل دوره (ژورنال فراخوانی‌ها)",
    "model_free_record": "کل دوره (سابقه معاملات مدل آزاد)",
}


def _env_float(key: str, default: float) -> float:
    try:
        return float(os.environ.get(key) or default)
    except (TypeError, ValueError):
        return default


def _engine_status(cfg: Any = None) -> dict:
    try:
        path = _var_dir(cfg) / "engine_status.json"
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def _with_ts(rec: Any) -> Optional[dict]:
    if not isinstance(rec, dict):
        return None
    out = dict(rec)
    ts = _parse_ts(out.get("ts"))
    if ts is None:
        ts = _parse_ts(out.get("time") or out.get("at"))
    if ts is not None:
        out["ts"] = ts
        out["time_iso"] = _iso(ts)
    return out


def gemini_dashboard_status(cfg: Any = None, *, now: Optional[float] = None) -> dict:
    """Fresh Gemini watchman block (engine_status + state + journal counts)."""
    now = time.time() if now is None else float(now)
    try:
        from . import gemini_onduty as go
    except Exception:
        go = None
    engine = _engine_status(cfg)
    eb = engine.get("gemini_onduty") if isinstance(engine.get("gemini_onduty"), dict) else {}
    state: dict = {}
    jstats: dict = {"counts": {}, "last_watch": None, "last_note": None,
                    "last_veto": None, "last_error": None, "rows": 0}
    journal_path = None
    if go is not None:
        try:
            state = go._load_state(cfg)
            jstats = go.journal_stats(cfg, state=state, now=now)
            journal_path = str(go.journal_path(cfg))
        except Exception:
            state, jstats = {}, jstats
    counts = dict(jstats.get("counts") or {})
    for key in ("watch_quiet", "watch_note", "watch_errors", "veto_allow", "veto_veto"):
        counts.setdefault(key, 0)
    env_enabled = bool(go.enabled()) if go is not None else False
    enabled = bool(env_enabled or eb.get("enabled"))
    calls_today = state.get("calls_today")
    if calls_today is None:
        calls_today = eb.get("calls_today")
    calls_today = int(calls_today) if _num(calls_today) is not None else None
    daily_cap = None
    if go is not None:
        default_cap = 1200
        env_raw = (os.environ.get("BLACKBIRD_GEMINI_ONDUTY_DAILY_CAP") or "").strip()
        daily_cap = go.daily_cap() if env_raw else (int(eb["daily_cap"]) if _num(eb.get("daily_cap")) is not None else default_cap)
    elif _num(eb.get("daily_cap")) is not None:
        daily_cap = int(eb["daily_cap"])
    models = None
    if go is not None:
        try:
            models = go.model_chain()
        except Exception:
            models = None
    if not models and isinstance(eb.get("models"), list):
        models = [str(x) for x in eb["models"]]
    last_watch = _with_ts(state.get("last_watch") or eb.get("last_watch") or jstats.get("last_watch"))
    last_note = _with_ts(state.get("last_note") or eb.get("last_note") or jstats.get("last_note"))
    last_veto = _with_ts(state.get("last_veto") or eb.get("last_veto") or jstats.get("last_veto"))
    last_error = _with_ts(jstats.get("last_error"))
    if last_error is None:
        err_text = state.get("watch_last_error") or eb.get("watch_last_error")
        if err_text:
            last_error = {"error": str(err_text)}
    stamps = [r.get("ts") for r in (last_watch, last_note, last_veto) if isinstance(r, dict) and r.get("ts") is not None]
    if jstats.get("last_watch") is not None:
        t = _parse_ts(jstats["last_watch"].get("time"))
        if t is not None:
            stamps.append(t)
    last_ts = max(stamps) if stamps else None
    window = _env_float("BLACKBIRD_GEMINI_ONDUTY_ACTIVE_SEC", ACTIVE_WINDOW_GEMINI_SEC)
    recent = last_ts is not None and (now - last_ts) <= window
    state_label = "active" if (enabled and recent) else ("idle" if enabled else "off")
    latest_model = None
    for rec in (last_watch, last_veto, last_note):
        if isinstance(rec, dict) and rec.get("model"):
            latest_model = str(rec["model"])
            break
    if latest_model is None and isinstance(eb.get("last_watch"), dict):
        latest_model = eb["last_watch"].get("model")
    watch_skipped = state.get("watch_skipped")
    if watch_skipped is None:
        watch_skipped = eb.get("watch_skipped")
    watch_skipped = int(watch_skipped) if _num(watch_skipped) is not None else None
    total_decisions = counts["veto_allow"] + counts["veto_veto"]
    total_watches = counts["watch_quiet"] + counts["watch_note"] + counts["watch_errors"]
    lifetime = {
        "watch_quiet": counts["watch_quiet"],
        "watch_note": counts["watch_note"],
        "watch_errors": counts["watch_errors"],
        "veto_allow": counts["veto_allow"],
        "veto_veto": counts["veto_veto"],
        "watch_skipped": watch_skipped,
        "window": "lifetime",
        "source": "journal",
    }
    today = {
        "day": state.get("day") or eb.get("day"),
        "calls_today": calls_today,
        "daily_cap": daily_cap,
        "window": "today",
        "resets_fa": "۰۰:۰۰ UTC = ۰۳:۳۰ تهران",
    }
    return {
        "id": "gemini_onduty",
        "label_fa": "دیده‌بان جمنای (Gemini Watchman)",
        "enabled": enabled,
        "state": state_label,
        "state_fa": {"active": "فعال", "idle": "روشن، بدون تماس تازه", "off": "خاموش"}[state_label],
        "open": bool(enabled and recent),
        "model": latest_model,
        "models": models,
        "calls_today": calls_today,
        "daily_cap": daily_cap,
        "min_interval_sec": _num(eb.get("min_interval_sec")) if eb.get("min_interval_sec") is not None else (go.min_interval() if go is not None else None),
        "watch_every": eb.get("watch_every") if eb.get("watch_every") is not None else (go.watch_every() if go is not None else None),
        "watch_quiet": counts["watch_quiet"],
        "watch_note": counts["watch_note"],
        "watch_errors": counts["watch_errors"],
        "watch_skipped": watch_skipped,
        "veto_allow": counts["veto_allow"],
        "veto_veto": counts["veto_veto"],
        "decisions_total": total_decisions,
        "watch_total": total_watches,
        "watch_last_error": state.get("watch_last_error") or eb.get("watch_last_error"),
        "last_watch": last_watch,
        "last_note": last_note,
        "last_veto": last_veto,
        "last_error": last_error,
        "last_activity_ts": last_ts,
        "last_activity_iso": _iso(last_ts),
        "last_activity_age_sec": round(max(0.0, now - last_ts), 1) if last_ts is not None else None,
        "counters_source": "journal",
        "counters": {
            "watch_quiet": "lifetime", "watch_note": "lifetime",
            "watch_errors": "lifetime", "veto_allow": "lifetime",
            "veto_veto": "lifetime", "watch_skipped": "lifetime",
            "calls_today": "today",
        },
        "window_labels_fa": WINDOW_LABELS_FA,
        "today": today,
        "lifetime": lifetime,
        "journal_path": journal_path,
        "journal_rows": jstats.get("rows", 0),
        "market": eb.get("market") or ("crypto" if not cfg or str(getattr(cfg, "broker", "") or "").lower() != "forex_paper" else "forex"),
        "meaning": ("onduty" if state_label == "active" else ("quiet" if state_label in ("idle", "off") else "unknown")),
    }


def advisor_dashboard_status(cfg: Any = None, *, now: Optional[float] = None) -> dict:
    """Fresh Workers AI advisor block (no cache; reads the live call log)."""
    now = time.time() if now is None else float(now)
    payload: dict = {}
    err = ""
    try:
        from . import event_advisor as ea
        payload = ea.advisor_payload(cfg, limit=5)
    except Exception as exc:
        err = type(exc).__name__
    if not isinstance(payload, dict) or not payload:
        return {
            "id": "model_advisor",
            "label_fa": "مشاور Workers AI",
            "state": "unknown",
            "state_fa": "نامشخص",
            "open": False,
            "active_model": None,
            "calls": None,
            "last_call": None,
            "last_call_ts": None,
            "last_call_iso": None,
            "last_call_age_sec": None,
            "free_models": [],
            "recent_calls": [],
            "reason_fa": "دادهٔ مشاور در دسترس نیست.",
            "meaning": "unknown",
        }
    last = payload.get("last_call") if isinstance(payload.get("last_call"), dict) else None
    last_ts = _parse_ts(last.get("ts_epoch")) if last else None
    if last_ts is None and last is not None:
        last_ts = _parse_ts(last.get("ts"))
    calls = payload.get("calls")
    calls = int(calls) if _num(calls) is not None else None
    recent = payload.get("recent_calls")
    recent = recent[-5:] if isinstance(recent, list) else []
    window = _env_float("BLACKBIRD_ADVISOR_ACTIVE_SEC", ACTIVE_WINDOW_ADVISOR_SEC)
    recent_call = last_ts is not None and (now - last_ts) <= window
    state_label = "active" if recent_call else ("idle" if calls else "off")
    return {
        "id": "model_advisor",
        "label_fa": "مشاور Workers AI",
        "state": state_label,
        "state_fa": {"active": "فعال", "idle": "تاریخچه دارد", "off": "بدون تماس"}[state_label],
        "open": bool(recent_call),
        "active_model": payload.get("active_model"),
        "active_label": payload.get("active_label"),
        "selected_by_test": payload.get("selected_by_test"),
        "calls": calls,
        "tokens_total": payload.get("tokens_total"),
        "latency_ms_avg": payload.get("latency_ms_avg"),
        "last_call": last,
        "last_call_ts": last_ts,
        "last_call_iso": _iso(last_ts),
        "last_call_age_sec": round(max(0.0, now - last_ts), 1) if last_ts is not None else None,
        "free_models": list(payload.get("free_models") or []),
        "recent_calls": recent,
        "log_path": payload.get("log_path"),
        "generated_at": now,
        "counters_source": "live_calls_log",
        "window_labels_fa": WINDOW_LABELS_FA,
        "reason_fa": payload.get("reason_fa") or (err and "خطا در خواندن مشاور") or None,
        "meaning": ("onduty" if state_label == "active" else "quiet"),
    }


def model_free_dashboard_status(cfg: Any = None, *, now: Optional[float] = None) -> dict:
    """Gemini free-rein trader: on/off plus its closed record (always visible)."""
    now = time.time() if now is None else float(now)
    engine = _engine_status(cfg)
    eb = engine.get("model_free") if isinstance(engine.get("model_free"), dict) else {}
    live: dict = {}
    try:
        from . import model_free as mf
        if cfg is not None:
            live = mf.status_payload(cfg)
    except Exception:
        live = {}
    use_live = bool(live) and bool(live.get("record"))
    block = live if use_live else eb
    record = block.get("record") if isinstance(block.get("record"), dict) else None
    if record is not None and isinstance(record.get("by_side"), dict):
        by_side = record["by_side"]
        side_sum = sum(int(v.get("n") or 0) for v in by_side.values() if isinstance(v, dict))
        record = dict(record)
        record["by_side_sum"] = side_sum
    enabled = live.get("enabled") if "enabled" in live and use_live else eb.get("enabled", live.get("enabled"))
    lessons = block.get("lessons") if isinstance(block.get("lessons"), list) else (eb.get("lessons") if isinstance(eb.get("lessons"), list) else [])
    lessons = [str(x) for x in lessons if str(x).strip()]
    closed = block.get("closed_trades", eb.get("closed_trades"))
    loss_streak = block.get("loss_streak", eb.get("loss_streak"))
    return {
        "id": "model_free",
        "label_fa": "معامله‌گر آزاد جمنای",
        "enabled": bool(enabled) if enabled is not None else None,
        "state": "on" if enabled else ("off" if enabled is not None else "unknown"),
        "state_fa": "روشن" if enabled else ("خاموش" if enabled is not None else "نامشخص"),
        "open": False,
        "mode": block.get("mode") or eb.get("mode"),
        "closed_trades": int(closed) if _num(closed) is not None else None,
        "loss_streak": int(loss_streak) if _num(loss_streak) is not None else None,
        "errors": block.get("errors", eb.get("errors")),
        "error_limit": block.get("error_limit", eb.get("error_limit")),
        "advisor_reviews": block.get("advisor_reviews", eb.get("advisor_reviews")),
        "advisor_rejects": block.get("advisor_rejects", eb.get("advisor_rejects")),
        "lessons": lessons,
        "lessons_count": len(lessons),
        "lessons_source": block.get("lessons_source") or eb.get("lessons_source"),
        "record": record,
        "source": "model_free_state" if use_live else ("engine_status" if eb else None),
        "generated_at": now,
        "window_labels_fa": WINDOW_LABELS_FA,
        "note_fa": "این مدل خاموش است؛ تاریخچهٔ آن برای شفافیت نمایش داده می‌شود." if enabled is False else None,
        "meaning": ("onduty" if enabled is True else ("quiet" if enabled is False else "unknown")),
    }


def lanes(cfg: Any = None, *, gemini: Optional[dict] = None,
          advisor: Optional[dict] = None, free: Optional[dict] = None) -> list[dict]:
    gemini = gemini if gemini is not None else gemini_dashboard_status(cfg)
    advisor = advisor if advisor is not None else advisor_dashboard_status(cfg)
    free = free if free is not None else model_free_dashboard_status(cfg)
    out = []
    for item in (gemini, advisor):
        out.append({
            "id": item.get("id"),
            "label_fa": item.get("label_fa"),
            "state": item.get("state"),
            "state_fa": item.get("state_fa"),
            "open": bool(item.get("open")),
            "model": item.get("model") or item.get("active_model"),
            "last_ts": item.get("last_activity_ts") if item.get("id") == "gemini_onduty" else item.get("last_call_ts"),
            "last_time": (_iso(item.get("last_activity_ts")) if item.get("id") == "gemini_onduty" else item.get("last_call_iso")),
            "meaning": item.get("meaning") or "unknown",
        })
    out.append({
        "id": "model_free",
        "label_fa": free.get("label_fa"),
        "state": free.get("state"),
        "state_fa": free.get("state_fa"),
        "open": False,
        "model": None,
        "last_ts": None,
        "last_time": None,
        "meaning": free.get("meaning") or "unknown",
    })
    return out


def ai_activity_payload(cfg: Any = None, *, now: Optional[float] = None) -> dict:
    now = time.time() if now is None else float(now)
    gemini = gemini_dashboard_status(cfg, now=now)
    advisor = advisor_dashboard_status(cfg, now=now)
    free = model_free_dashboard_status(cfg, now=now)
    return {
        "generated_at": now,
        "meaning": ("onduty" if (gemini.get("open") or advisor.get("open")) else (
            "quiet" if (gemini.get("state") in ("idle", "off") or advisor.get("state") in ("idle", "off")) else "unknown")),
        "gemini_onduty": gemini,
        "model_advisor": advisor,
        "model_free": free,
        "services": [
            {
                "id": "gemini_onduty",
                "label_fa": gemini["label_fa"],
                "state": gemini["state"],
                "state_fa": gemini["state_fa"],
                "model": gemini.get("model"),
                "models": gemini.get("models"),
                "decisions": gemini["decisions_total"],
                "watch": gemini["watch_total"],
                "calls": (gemini["decisions_total"] or 0) + (gemini["watch_total"] or 0),
                "allow": gemini["veto_allow"],
                "veto": gemini["veto_veto"],
                "quiet": gemini["watch_quiet"],
                "note": gemini["watch_note"],
                "errors": gemini["watch_errors"],
                "last_ts": gemini["last_activity_ts"],
                "last_time": gemini["last_activity_iso"],
                "window": "decisions/watch: lifetime (journal); calls_today: today (resets 03:30 Tehran)",
                "window_fa": "تصمیم‌ها: کل دوره از ژورنال · تماس‌های امروز: از ۰۳:۳۰ تهران",
            },
            {
                "id": "model_advisor",
                "label_fa": advisor["label_fa"],
                "state": advisor["state"],
                "state_fa": advisor["state_fa"],
                "model": advisor.get("active_model"),
                "calls": advisor.get("calls"),
                "last_ts": advisor.get("last_call_ts"),
                "last_time": advisor.get("last_call_iso"),
                "window": "lifetime (live call log)",
                "window_fa": "کل دوره (ژورنال زندهٔ فراخوانی‌ها)",
            },
            {
                "id": "model_free",
                "label_fa": free["label_fa"],
                "state": free["state"],
                "state_fa": free["state_fa"],
                "enabled": free.get("enabled"),
                "closed_trades": free.get("closed_trades"),
                "loss_streak": free.get("loss_streak"),
                "lessons_count": free.get("lessons_count"),
                "record": free.get("record"),
                "window": "lifetime (closed record)",
                "window_fa": "کل دوره (سابقهٔ معاملات بسته‌شده)",
            },
        ],
        "attribution_rule": {
            "rule": "A closed trade counts as AI-assisted only if a model really took part: (1) its open..close interval overlaps an AI router on-duty record, or (2) the trade itself is marked as model-originated (scout/origin 'model-free' or rationale mentions model-free). Gemini watch notes, veto decisions and shadow advisor calls are reported separately in ai_activity; they do not label a trade as AI-assisted by themselves.",
            "rule_fa": "قاعدهٔ انتساب: معامله فقط وقتی «با هوش مصنوعی» شمرده می‌شود که مدل واقعاً در آن نقش داشته باشد: (۱) بازهٔ باز تا بستهٔ معامله با بازهٔ کشیک ثبت‌شدهٔ روتر هم‌پوشانی داشته باشد، یا (۲) خود معامله مدل‌محور علامت خورده باشد (scout یا origin برابر model-free یا دلیل حاوی model-free). یادداشت‌ها و وتوی دیده‌بان جمنای و فراخوانی‌های مشاور جداگانه در فعالیت مدل‌ها گزارش می‌شوند و به‌تنهایی معامله را مدل‌محور نمی‌کنند.",
        },
    }


__all__ = [
    "gemini_dashboard_status", "advisor_dashboard_status",
    "model_free_dashboard_status", "ai_activity_payload", "lanes",
    "WINDOW_LABELS_FA",
]
