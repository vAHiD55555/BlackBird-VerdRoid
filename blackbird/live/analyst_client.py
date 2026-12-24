"""Read analyst interpretations and a safe layout hint from the sidecar.

The dashboard server proxies the sidecar through same-origin ``/api/analyst``
so the browser never talks to the second server directly and CSP stays strict.
If the sidecar is unreachable the payload is ``available: false`` and the
dashboard behaves exactly as before.

Layout hints are strictly whitelisted and bounded.  Unknown panel ids, bad
types, duplicates, out-of-range orders or unknown sizes reject the whole hint.
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from typing import Any, Optional

PANEL_WHITELIST = ("hero", "metrics", "openpos", "onduty", "advisor", "analyst")
PANEL_SIZES = ("sm", "md", "lg")
MAX_PANELS = len(PANEL_WHITELIST)
MAX_INTERPRETATIONS = 5
MAX_SUMMARY_CHARS = 500
MAX_HIGHLIGHTS = 4
MAX_HIGHLIGHT_CHARS = 240
MEANING_KEYS = ("profit", "loss", "risk", "onduty", "veto", "error", "quiet", "unknown")
ALLOWED_LAYOUT_KEYS = {"panels", "reason_fa", "generated_at", "source"}
ALLOWED_ITEM_KEYS = {"id", "order", "visible", "size"}


def _timeout() -> float:
    try:
        value = float(os.environ.get("BLACKBIRD_ANALYST_TIMEOUT") or "1.5")
    except (TypeError, ValueError):
        value = 1.5
    return max(0.1, min(5.0, value))


def sanitize_layout_hint(hint: Any) -> Optional[dict]:
    """Return a normalized, bounded layout hint or None when invalid."""
    if not isinstance(hint, dict):
        return None
    if set(hint.keys()) - ALLOWED_LAYOUT_KEYS:
        return None
    items = hint.get("panels")
    if not isinstance(items, list) or not items or len(items) > MAX_PANELS:
        return None
    out: list[dict] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            return None
        if set(item.keys()) - ALLOWED_ITEM_KEYS:
            return None
        pid = item.get("id")
        if not isinstance(pid, str) or pid not in PANEL_WHITELIST or pid in seen:
            return None
        seen.add(pid)
        order = item.get("order", 0)
        if isinstance(order, bool) or not isinstance(order, int) or not (0 <= order <= 100):
            return None
        visible = item.get("visible", True)
        if not isinstance(visible, bool):
            return None
        size = item.get("size", "md")
        if not isinstance(size, str) or size not in PANEL_SIZES:
            return None
        out.append({"id": pid, "order": order, "visible": visible, "size": size})
    out.sort(key=lambda p: (p["order"], p["id"]))
    reason = hint.get("reason_fa")
    reason_fa = reason.strip()[:200] if isinstance(reason, str) and reason.strip() else None
    gen = hint.get("generated_at")
    generated_at = gen if isinstance(gen, (int, float)) and not isinstance(gen, bool) else None
    return {
        "panels": out,
        "reason_fa": reason_fa,
        "generated_at": generated_at,
        "source": "analyst",
    }


def _clean_interpretations(items: Any) -> list[dict]:
    out: list[dict] = []
    if not isinstance(items, list):
        return out
    for raw in items[-MAX_INTERPRETATIONS:]:
        if not isinstance(raw, dict):
            continue
        summary = raw.get("summary_fa")
        if not isinstance(summary, str) or not summary.strip():
            continue
        highlights = []
        for h in raw.get("highlights_fa") or []:
            if isinstance(h, str) and h.strip():
                highlights.append(h.strip()[:MAX_HIGHLIGHT_CHARS])
            if len(highlights) >= MAX_HIGHLIGHTS:
                break
        ts = raw.get("ts")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            ts = None
        out.append({
            "ts": ts,
            "time": str(raw.get("time") or "")[:40] or None,
            "summary_fa": summary.strip()[:MAX_SUMMARY_CHARS],
            "highlights_fa": highlights,
            "source": str(raw.get("source") or "")[:20] or None,
            "model": str(raw.get("model") or "")[:120] or None,
            "events_count": raw.get("events_count") if isinstance(raw.get("events_count"), int) else None,
            "meaning": raw.get("meaning") if raw.get("meaning") in MEANING_KEYS else "unknown",
        })
    return out


def unavailable_payload() -> dict:
    return {
        "ok": True,
        "available": False,
        "generated_at": time.time(),
        "interpretations": [],
        "layout": None,
        "reason_fa": "سرور تحلیل در دسترس نیست؛ داشبورد بدون تغییر کار می‌کند.",
    }


def fetch_dashboard(*, timeout: Optional[float] = None) -> dict:
    """GET the sidecar dashboard payload. Never raises; unavailable on failure."""
    base = (os.environ.get("BLACKBIRD_ANALYST_URL") or "").strip().rstrip("/")
    if not base:
        base = (os.environ.get("BLACKBIRD_DASHBOARD_URL") or "").strip().rstrip("/")
    if not base:
        return unavailable_payload()
    secret = os.environ.get("BLACKBIRD_ANALYST_SECRET") or ""
    headers = {"Accept": "application/json", "User-Agent": "BlackBird-Core/analyst"}
    if secret:
        headers["X-BlackBird-Secret"] = secret
    req = urllib.request.Request(base + "/api/analyst/dashboard", headers=headers, method="GET")
    to = _timeout() if timeout is None else max(0.1, min(5.0, float(timeout)))
    try:
        with urllib.request.urlopen(req, timeout=to) as resp:
            raw = resp.read(512_000).decode("utf-8", "replace")
            data = json.loads(raw)
    except Exception:  # noqa: BLE001
        return unavailable_payload()
    if not isinstance(data, dict):
        return unavailable_payload()
    interpretations = _clean_interpretations(data.get("interpretations"))
    layout = sanitize_layout_hint(data.get("layout"))
    return {
        "ok": True,
        "available": True,
        "generated_at": time.time(),
        "interpretations": interpretations,
        "layout": layout,
        "reason_fa": None,
    }


__all__ = [
    "PANEL_WHITELIST", "PANEL_SIZES", "MAX_PANELS",
    "sanitize_layout_hint", "fetch_dashboard", "unavailable_payload",
]
