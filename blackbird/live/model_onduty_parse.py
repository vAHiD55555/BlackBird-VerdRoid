"""Parse AI Router duty logs and intervals for the model-on-duty card."""
from __future__ import annotations

from typing import Any, Optional

from .performance_data import _num, _parse_ts, _iso
from .performance_ai import _extract_items

_INTERVAL_KEYS = (
    "on_duty_intervals", "duty_intervals", "model_on_duty_intervals",
    "ai_intervals", "intervals", "periods",
)
_ENTRY_KEYS = ("logs", "entries", "items", "records", "events", "data", "history", "requests")
_INTERVAL_CONTAINERS = ("on_duty", "duty", "model_on_duty", "ai", "data", "stats", "logs")
_REQUEST_FIELDS = (
    "ok", "tokens", "latency", "latency_ms", "status", "decision", "reply",
    "response", "model", "error", "prompt", "message", "total_tokens",
)


def _first_str(rec: dict, keys: tuple[str, ...]) -> Optional[str]:
    for key in keys:
        val = rec.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _first_num(rec: dict, keys: tuple[str, ...]) -> Optional[float]:
    for key in keys:
        val = _num(rec.get(key))
        if val is not None:
            return val
    return None


def _bool_or_none(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "ok"):
            return True
        if low in ("false", "0", "no"):
            return False
    return None


def _entry_event(rec: dict) -> str:
    return str(
        rec.get("event") or rec.get("type") or rec.get("kind")
        or rec.get("action") or ""
    ).strip().lower()


def _is_off_event(event: str) -> bool:
    return any(tok in event for tok in ("off_duty", "off-duty", "duty_off", "model_off", "ai_off")) or event in (
        "off_duty", "duty_off", "model_stop", "stop_duty",
    )


def _is_on_event(event: str) -> bool:
    return any(tok in event for tok in ("on_duty", "on-duty", "duty_on", "model_on", "ai_on")) or event in (
        "on_duty", "duty_on", "model_start", "start_duty",
    )


def _is_request_entry(rec: dict) -> bool:
    event = _entry_event(rec)
    if _is_off_event(event):
        return False
    if any(k in rec for k in _REQUEST_FIELDS):
        return True
    return event in ("request", "reply", "decision", "response", "model_call", "answer")


def _entry_model(rec: dict) -> Optional[str]:
    return _first_str(rec, ("model", "model_id", "model_name", "model_slug"))


def _entry_provider(rec: dict) -> Optional[str]:
    return _first_str(rec, ("provider", "route", "via", "backend"))


def _entry_text(rec: dict) -> Optional[str]:
    return _first_str(rec, ("reply", "response", "message", "decision", "summary", "text", "output"))


def _first_present(rec: dict, keys: tuple[str, ...]) -> Any:
    for key in keys:
        if rec.get(key) is not None:
            return rec.get(key)
    return None


def _entry_ts(rec: dict) -> Optional[float]:
    return _parse_ts(_first_present(rec, ("ts", "timestamp", "time", "at", "created_at", "date")))


def _entry_start(rec: dict) -> Optional[float]:
    return _parse_ts(_first_present(rec, (
        "duty_start", "on_duty_start", "start", "started_at", "from", "start_ts",
    )))


def _entry_end(rec: dict) -> Optional[float]:
    return _parse_ts(_first_present(rec, (
        "duty_end", "on_duty_end", "end", "ended_at", "to", "end_ts",
    )))


def _looks_like_entry(obj: Any) -> bool:
    return isinstance(obj, dict) and (
        "on_duty" in obj or "duty_start" in obj or "duty_end" in obj
        or "model" in obj or _entry_event(obj) != ""
    )


def _collect_entries(router: dict) -> list[dict]:
    out: list[dict] = []
    for key in ("logs", "stats"):
        payload = router.get(key)
        if _looks_like_entry(payload) and _entry_ts(payload) is not None:
            out.append(payload)
        for item in _extract_items(payload, _ENTRY_KEYS):
            if isinstance(item, dict):
                out.append(item)
    seen = set()
    uniq: list[dict] = []
    for rec in out:
        ident = rec.get("id")
        if ident is not None:
            key = ("id", str(ident))
        else:
            key = (
                "raw", _entry_ts(rec), _entry_model(rec), rec.get("on_duty"),
                _entry_start(rec), _entry_end(rec), rec.get("ok"),
                rec.get("tokens"), rec.get("latency"), _entry_event(rec),
            )
        if key in seen:
            continue
        seen.add(key)
        uniq.append(rec)
    uniq.sort(key=lambda r: (_entry_ts(r) is None, _entry_ts(r) or 0.0))
    return uniq


def _parse_interval_item(item: Any) -> Optional[dict]:
    if isinstance(item, (list, tuple)) and len(item) >= 2:
        a, b = _parse_ts(item[0]), _parse_ts(item[1])
        if a is not None and b is not None and b > a:
            return {"start": a, "end": b, "model": None, "provider": None, "open": False}
        return None
    if not isinstance(item, dict):
        return None
    start = _entry_start(item) or _entry_ts(item)
    end = _entry_end(item)
    model = _entry_model(item)
    provider = _entry_provider(item)
    if start is not None and end is not None and end > start:
        return {"start": start, "end": end, "model": model, "provider": provider, "open": False}
    if start is not None and end is None and (
        item.get("on_duty") is True or item.get("active") is True
        or item.get("ongoing") is True or model or _is_on_event(_entry_event(item))
    ):
        if item.get("active") is True or item.get("ongoing") is True or item.get("on_duty") is True or model:
            return {"start": start, "end": None, "model": model, "provider": provider, "open": True}
    return None


def _collect_interval_sessions(router: dict) -> list[dict]:
    sessions: list[dict] = []
    for key in ("logs", "stats"):
        payload = router.get(key)
        containers = [payload]
        if isinstance(payload, dict):
            for ckey in _INTERVAL_CONTAINERS:
                sub = payload.get(ckey)
                if isinstance(sub, (dict, list)):
                    containers.append(sub)
        for obj in containers:
            if not isinstance(obj, dict):
                continue
            for ikey in _INTERVAL_KEYS:
                val = obj.get(ikey)
                if isinstance(val, list):
                    for item in val:
                        s = _parse_interval_item(item)
                        if s:
                            sessions.append(s)
                elif isinstance(val, dict):
                    for item in val.values():
                        s = _parse_interval_item(item)
                        if s:
                            sessions.append(s)
    return sessions


def _dedup_sessions(sessions: list[dict]) -> list[dict]:
    out: list[dict] = []
    seen = set()
    for s in sessions:
        key = (
            round(float(s["start"]), 3),
            round(float(s["end"]), 3) if s.get("end") is not None else None,
            s.get("model"),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(s))
    out.sort(key=lambda x: (x.get("start") or 0.0, x.get("end") is None))
    return out


def _request_record(rec: dict, ts: float) -> dict:
    ok = _bool_or_none(rec.get("ok")) if "ok" in rec else None
    if ok is None and "success" in rec:
        ok = _bool_or_none(rec.get("success"))
    tokens = _first_num(rec, ("tokens", "total_tokens", "token_count", "completion_tokens"))
    if tokens is None and isinstance(rec.get("usage"), dict):
        tokens = _first_num(rec["usage"], ("total_tokens", "output_tokens", "tokens"))
    latency = _first_num(rec, ("latency_ms", "latency", "duration_ms", "elapsed_ms", "ms"))
    return {
        "ts": ts,
        "time": _iso(ts),
        "ok": ok,
        "tokens": tokens,
        "latency_ms": latency,
        "model": _entry_model(rec),
        "provider": _entry_provider(rec),
        "text": _entry_text(rec),
        "error": _first_str(rec, ("error", "err")),
    }


def _build_sessions(entries: list[dict], explicit: list[dict]) -> tuple[list[dict], Optional[dict], list[dict], list[dict]]:
    completed = [dict(x) for x in explicit if x.get("end") is not None]
    explicit_open = [dict(x) for x in explicit if x.get("end") is None]
    open_session = explicit_open[-1] if explicit_open else None
    requests: list[dict] = []
    events: list[dict] = []

    for rec in entries:
        ts = _entry_ts(rec)
        model = _entry_model(rec)
        provider = _entry_provider(rec)
        event = _entry_event(rec)
        on_flag = _bool_or_none(rec.get("on_duty"))
        if on_flag is None and "model_on_duty" in rec:
            on_flag = _bool_or_none(rec.get("model_on_duty"))
        ds, de = _entry_start(rec), _entry_end(rec)
        text = _entry_text(rec)
        if ts is not None and (event or "on_duty" in rec or ds is not None or de is not None):
            events.append({"ts": ts, "event": event or None, "model": model,
                           "provider": provider, "text": text})
        if _is_request_entry(rec) and ts is not None:
            requests.append(_request_record(rec, ts))

        if on_flag is False or _is_off_event(event):
            if ds is not None and de is not None and de > ds:
                completed.append({"start": ds, "end": de, "model": model,
                                  "provider": provider, "open": False})
                if open_session and open_session["start"] <= de + 1e-6:
                    open_session = None
            elif de is not None and open_session and de > open_session["start"]:
                completed.append({
                    "start": open_session["start"], "end": de,
                    "model": open_session.get("model") or model,
                    "provider": open_session.get("provider") or provider, "open": False,
                })
                open_session = None
            elif open_session and ts is not None and ts >= open_session["start"]:
                if ts > open_session["start"]:
                    completed.append({
                        "start": open_session["start"], "end": ts,
                        "model": open_session.get("model") or model,
                        "provider": open_session.get("provider") or provider, "open": False,
                    })
                open_session = None
            continue

        if ds is not None and de is not None and de > ds:
            completed.append({"start": ds, "end": de, "model": model,
                              "provider": provider, "open": False})
            if open_session and open_session["start"] <= de + 1e-6:
                open_session = None
            continue

        if on_flag is True or _is_on_event(event) or ds is not None:
            if ds is not None and de is None:
                if open_session is None or ds > open_session["start"] + 1e-6:
                    open_session = {"start": ds, "end": None, "model": model,
                                    "provider": provider, "open": True}
                else:
                    if model and not open_session.get("model"):
                        open_session["model"] = model
                    elif model and open_session.get("model") != model:
                        open_session["model"] = model
                    if provider and not open_session.get("provider"):
                        open_session["provider"] = provider
            elif de is not None and open_session and de > open_session["start"]:
                completed.append({
                    "start": open_session["start"], "end": de,
                    "model": open_session.get("model") or model,
                    "provider": open_session.get("provider") or provider, "open": False,
                })
                open_session = None
            elif ts is not None and open_session is None:
                open_session = {"start": ts, "end": None, "model": model,
                                "provider": provider, "open": True}

    completed = _dedup_sessions(completed)
    if open_session is not None and completed:
        latest_end = max(float(s["end"]) for s in completed)
        if latest_end >= float(open_session["start"]) - 1e-6:
            open_session = None
    if open_session is not None:
        open_session = dict(open_session)
        open_session["end"] = None
        open_session["open"] = True
    return completed, open_session, requests, events


def _resolve_completed(completed: list[dict], requests: list[dict]) -> list[dict]:
    for s in completed:
        in_window = [r for r in requests if s["start"] - 1e-6 <= r["ts"] <= s["end"] + 1e-6]
        if not s.get("model") or s.get("model") == "":
            models = [r["model"] for r in in_window if r.get("model")]
            if models:
                s["model"] = models[-1]
        if not s.get("provider"):
            providers = [r["provider"] for r in in_window if r.get("provider")]
            if providers:
                s["provider"] = providers[-1]
    return completed
