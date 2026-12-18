"""AI router reader: on-duty records and interval parsing for performance comparison."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Iterable, Optional

from .performance_data import DEFAULT_AI_ROUTER_URL, ROUTER_CACHE_TTL, _num, _parse_ts

_ROUTER_CACHE: dict[str, Any] = {"key": None, "at": 0.0, "value": None}


# ---------- AI router model-on-duty ----------
def _router_base_url() -> str:
    raw = (os.environ.get("BLACKBIRD_AI_ROUTER_URL") or "").strip()
    return (raw or DEFAULT_AI_ROUTER_URL).rstrip("/")


def _router_token() -> str:
    return (os.environ.get("BLACKBIRD_AI_ROUTER_TOKEN")
            or os.environ.get("BLACKBIRD_AI_ROUTER_API_KEY") or "").strip()


def _http_get_json(url: str, token: str = "", timeout: float = 2.5) -> tuple[Optional[Any], str]:
    headers = {"Accept": "application/json", "User-Agent": "BlackBird-Core/performance"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    last_err = ""
    for attempt in range(2 if token else 1):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(2_000_000)
                try:
                    return json.loads(raw.decode("utf-8")), ""
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                    return None, "invalid json"
        except urllib.error.HTTPError as exc:
            last_err = f"HTTP {exc.code}"
            if token and attempt == 0 and exc.code in (401, 403):
                headers = {"Accept": "application/json", "User-Agent": "BlackBird-Core/performance",
                           "X-API-Key": token}
                continue
            return None, last_err
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return None, type(exc).__name__
    return None, last_err or "router unavailable"


def clear_router_cache() -> None:
    _ROUTER_CACHE["key"] = None
    _ROUTER_CACHE["at"] = 0.0
    _ROUTER_CACHE["value"] = None


def fetch_ai_router(force: bool = False) -> dict:
    """Read-only fetch of router ``/stats``, ``/logs`` and ``/models/quality``.

    The token (if configured) stays server-side and is never returned.
    Responses are cached briefly so dashboard polling cannot hammer the router.
    """
    if (os.environ.get("BLACKBIRD_AI_ROUTER_DISABLE") or "").strip().lower() in ("1", "true", "yes", "on"):
        return {"ok": False, "base_url": _router_base_url(), "stats": None, "logs": None,
                "quality": None, "errors": {"router": "disabled"}}
    base = _router_base_url()
    token = _router_token()
    key = (base, bool(token))
    now = time.time()
    if (not force and _ROUTER_CACHE.get("key") == key
            and now - float(_ROUTER_CACHE.get("at") or 0.0) < ROUTER_CACHE_TTL
            and _ROUTER_CACHE.get("value") is not None):
        return dict(_ROUTER_CACHE["value"])
    timeout = _num(os.environ.get("BLACKBIRD_AI_ROUTER_TIMEOUT")) or 2.5
    timeout = max(0.2, min(10.0, timeout))
    stats, stats_err = _http_get_json(base + "/stats", token, timeout)
    logs, logs_err = _http_get_json(base + "/logs", token, timeout)
    quality, quality_err = _http_get_json(base + "/models/quality", token, timeout)
    errors = {}
    if stats_err:
        errors["stats"] = stats_err
    if logs_err:
        errors["logs"] = logs_err
    if quality_err:
        errors["quality"] = quality_err
    value = {
        "ok": bool(stats is not None or logs is not None or quality is not None),
        "base_url": base,
        "stats": stats,
        "logs": logs,
        "quality": quality,
        "errors": errors,
    }
    _ROUTER_CACHE["key"] = key
    _ROUTER_CACHE["at"] = now
    _ROUTER_CACHE["value"] = value
    return dict(value)


def _extract_items(payload: Any, keys: Iterable[str]) -> list:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, (dict, list))]
    if isinstance(payload, dict):
        for key in keys:
            val = payload.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, (dict, list))]
            if isinstance(val, dict):
                nested = _extract_items(val, keys)
                if nested:
                    return nested
    return []


def _merge_intervals(intervals: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    cleaned = []
    for a, b in intervals:
        if a is None or b is None:
            continue
        if b > a:
            cleaned.append((float(a), float(b)))
    cleaned.sort()
    out: list[tuple[float, float]] = []
    for a, b in cleaned:
        if out and a <= out[-1][1] + 1e-6:
            if b > out[-1][1]:
                out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def _interval_list(value: Any) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    if not isinstance(value, list):
        return out
    for item in value:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            a, b = _parse_ts(item[0]), _parse_ts(item[1])
            if a is not None and b is not None and b > a:
                out.append((a, b))
        elif isinstance(item, dict):
            a = _parse_ts(item.get("start") or item.get("from") or item.get("started_at"))
            b = _parse_ts(item.get("end") or item.get("to") or item.get("ended_at"))
            if a is not None and b is not None and b > a:
                out.append((a, b))
    return out


def _stats_seconds(payload: Any) -> Optional[float]:
    if not isinstance(payload, dict):
        return None
    candidates = [payload]
    for key in ("stats", "data", "summary", "on_duty", "duty", "model_on_duty", "model_answering"):
        if isinstance(payload.get(key), dict):
            candidates.append(payload[key])
    for obj in candidates:
        for k in ("on_duty_seconds", "model_answering_seconds", "ai_on_duty_seconds",
                  "model_on_duty_seconds", "answering_seconds"):
            v = _num(obj.get(k))
            if v is not None and v >= 0:
                return v
        for k in ("on_duty_hours", "model_answering_hours", "ai_on_duty_hours",
                  "model_on_duty_hours", "answering_hours"):
            v = _num(obj.get(k))
            if v is not None and v >= 0:
                return v * 3600.0
    return None


def _duty_intervals_from_payload(logs_payload: Any, stats_payload: Any) -> tuple[list[tuple[float, float]], Optional[float]]:
    intervals: list[tuple[float, float]] = []
    # interval lists in stats or logs
    for payload in (stats_payload, logs_payload):
        if isinstance(payload, dict):
            for key in ("on_duty_intervals", "duty_intervals", "model_on_duty_intervals",
                        "ai_intervals", "intervals"):
                if key in payload:
                    intervals.extend(_interval_list(payload.get(key)))
            for container in ("on_duty", "duty", "model_on_duty", "ai", "data", "stats"):
                sub = payload.get(container)
                if isinstance(sub, dict):
                    for key in ("intervals", "on_duty_intervals", "periods"):
                        if key in sub:
                            intervals.extend(_interval_list(sub.get(key)))
    items: list[Any] = []
    if isinstance(stats_payload, dict):
        items.extend(_extract_items(stats_payload, ("on_duty_logs", "duty_logs", "logs", "events")))
    items.extend(_extract_items(logs_payload, ("logs", "items", "records", "entries", "events", "data")))

    duty_starts: list[float] = []
    for rec in items:
        if not isinstance(rec, dict):
            continue
        event = str(rec.get("event") or rec.get("type") or rec.get("kind")
                    or rec.get("action") or "").strip().lower()
        start = _parse_ts(
            rec.get("start") or rec.get("started_at") or rec.get("from")
            or rec.get("on_duty_start") or rec.get("start_ts") or rec.get("duty_start")
        )
        end = _parse_ts(
            rec.get("end") or rec.get("ended_at") or rec.get("to")
            or rec.get("on_duty_end") or rec.get("end_ts") or rec.get("duty_end")
        )
        flag = rec.get("on_duty")
        duty_flag = (flag is True or rec.get("model_on_duty") is True
                     or rec.get("assisted") is True
                     or any(tok in event for tok in ("on_duty", "on-duty", "duty_on", "model_on", "ai_on")))
        off_flag = (flag is False or rec.get("model_on_duty") is False
                    or any(tok in event for tok in ("off_duty", "off-duty", "duty_off", "model_off", "ai_off")))
        if start is not None and end is not None and end > start:
            if duty_flag or rec.get("model") or rec.get("model_id") or rec.get("model_name"):
                if not off_flag:
                    intervals.append((start, end))
            continue
        ts = _parse_ts(rec.get("ts") or rec.get("timestamp") or rec.get("time")
                       or rec.get("at") or rec.get("created_at") or rec.get("date"))
        if ts is None:
            continue
        if duty_flag and not off_flag:
            duty_starts.append(ts)
        elif off_flag and duty_starts:
            a = duty_starts.pop(0)
            if ts > a:
                intervals.append((a, ts))
        elif event in ("on_duty", "duty_on", "model_start", "start_duty"):
            duty_starts.append(ts)
        elif event in ("off_duty", "duty_off", "model_stop", "stop_duty") and duty_starts:
            a = duty_starts.pop(0)
            if ts > a:
                intervals.append((a, ts))
    return _merge_intervals(intervals), _stats_seconds(stats_payload)


def _router_analysis(cfg: Any = None, now: Optional[float] = None,
                     router: Optional[dict] = None) -> dict:
    router = router if router is not None else fetch_ai_router()
    logs_payload = router.get("logs")
    stats_payload = router.get("stats")
    intervals, stats_sec = _duty_intervals_from_payload(logs_payload, stats_payload)
    model_seconds: Optional[float] = None
    if intervals:
        model_seconds = sum(b - a for a, b in intervals)
    elif stats_sec is not None:
        model_seconds = stats_sec
    hours_known = model_seconds is not None
    # Zero duty seconds from stats means "never on duty"; positive seconds
    # without intervals tells total hours but cannot classify trade intervals.
    intervals_known = bool(intervals) or (stats_sec is not None and stats_sec <= 0)
    duty_known = bool(hours_known and intervals_known)
    reason = None
    if not hours_known:
        if not router.get("ok"):
            reason = "دادهٔ روتر هوش مصنوعی در دسترس نیست."
        else:
            reason = "دادهٔ حضور مدل در روتر ثبت نشده است."
    elif not intervals_known:
        reason = "بازه‌های حضور مدل در روتر موجود نیست."
    return {
        "router_ok": bool(router.get("ok")),
        "errors": router.get("errors") or {},
        "intervals": intervals,
        "model_seconds": model_seconds,
        "hours_known": bool(hours_known),
        "duty_known": bool(duty_known),
        "missing_reason": reason,
    }
