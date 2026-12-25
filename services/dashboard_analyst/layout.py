"""Strict whitelist for server-driven dashboard layout hints.

The analyst may only reorder, hide/show or resize existing dashboard panels.
It can never set colors, add panels or run code.  Any invalid value rejects
the whole hint (returns None), so a bad model answer cannot break the layout.
"""
from __future__ import annotations

from typing import Any, Optional

PANEL_WHITELIST = ("hero", "metrics", "openpos", "onduty", "advisor", "analyst")
PANEL_SIZES = ("sm", "md", "lg")
MAX_PANELS = len(PANEL_WHITELIST)
ALLOWED_LAYOUT_KEYS = {"panels", "reason_fa", "generated_at", "source"}
ALLOWED_ITEM_KEYS = {"id", "order", "visible", "size"}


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


__all__ = ["PANEL_WHITELIST", "PANEL_SIZES", "MAX_PANELS", "sanitize_layout_hint"]
