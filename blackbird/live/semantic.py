"""Fixed semantic colour + glyph map for the BlackBird dashboard.

Meaning comes before words: every tone has one fixed key, one fixed CSS class,
one fixed small animated glyph and one short non-colour symbol/label (so colour
is never the only carrier of meaning).  Unknown keys are rejected: callers get
``None`` from :func:`resolve` and a ``ValueError`` from :func:`require`.

This map is mirrored one-to-one in ``dashboard/static/semantic.js``.  The
server sends only meaning *keys*; the UI looks up class/glyph/label locally.
"""
from __future__ import annotations

from typing import Any, Optional

# Fixed whitelist of semantic meanings.
SEMANTIC_MAP: dict[str, dict[str, str]] = {
    "profit": {
        "key": "profit", "cls": "sem-good", "tone": "good",
        "glyph": "trend-up", "symbol": "▲", "label_fa": "سود",
    },
    "loss": {
        "key": "loss", "cls": "sem-bad", "tone": "bad",
        "glyph": "trend-down", "symbol": "▼", "label_fa": "زیان",
    },
    "risk": {
        "key": "risk", "cls": "sem-warn", "tone": "warn",
        "glyph": "risk-needle", "symbol": "◐", "label_fa": "ریسک",
    },
    "onduty": {
        "key": "onduty", "cls": "sem-active", "tone": "active",
        "glyph": "pulse", "symbol": "●", "label_fa": "کشیک فعال",
    },
    "veto": {
        "key": "veto", "cls": "sem-veto", "tone": "veto",
        "glyph": "veto-blink", "symbol": "✕", "label_fa": "وتو",
    },
    "error": {
        "key": "error", "cls": "sem-error", "tone": "error",
        "glyph": "pulse", "symbol": "!", "label_fa": "خطا",
    },
    "quiet": {
        "key": "quiet", "cls": "sem-quiet", "tone": "quiet",
        "glyph": "dot", "symbol": "…", "label_fa": "بی‌خبری",
    },
    "unknown": {
        "key": "unknown", "cls": "sem-unknown", "tone": "unknown",
        "glyph": "dot", "symbol": "?", "label_fa": "نامشخص",
    },
}

SEMANTIC_KEYS: tuple[str, ...] = tuple(SEMANTIC_MAP.keys())
GLYPHS: tuple[str, ...] = ("pulse", "trend-up", "trend-down", "risk-needle", "veto-blink", "dot")
TONES: tuple[str, ...] = ("good", "bad", "warn", "active", "veto", "error", "quiet", "unknown")

ERROR_KINDS = frozenset({"engine_error", "watch_error", "error"})
VETO_KINDS = frozenset({"proposal_vetoed", "veto"})
QUIET_KINDS = frozenset({"watch_quiet"})
ONDUTY_KINDS = frozenset({
    "trade_opened", "trade_closed", "proposal_allowed", "watch_note",
    "advisor_call", "model_free_outcome", "onduty_state", "risk",
})


def resolve(key: Any) -> Optional[dict[str, str]]:
    """Return a copy of the fixed entry for ``key``; ``None`` if unknown."""
    if not isinstance(key, str) or key not in SEMANTIC_MAP:
        return None
    return dict(SEMANTIC_MAP[key])


def require(key: Any) -> dict[str, str]:
    """Like :func:`resolve` but raises ``ValueError`` for unknown input."""
    entry = resolve(key)
    if entry is None:
        raise ValueError(f"unknown semantic key: {key!r}")
    return entry


def is_known(key: Any) -> bool:
    return resolve(key) is not None


def sanitize_key(key: Any, default: str = "unknown") -> str:
    """Map unknown/missing input to ``default`` (never invents a new key)."""
    return key if is_known(key) else (default if is_known(default) else "unknown")


def public_map() -> dict[str, dict[str, str]]:
    """Copy of the fixed map (used by docs/tests; safe to expose)."""
    return {k: dict(v) for k, v in SEMANTIC_MAP.items()}


def meaning_for_onduty(state: Any, *, errors: Any = 0) -> str:
    """Gemini/advisor/free-rein lane state → fixed meaning key."""
    s = str(state or "").strip().lower()
    if s in ("active", "on", "running"):
        try:
            if float(errors or 0) > 0:
                return "error"
        except (TypeError, ValueError):
            pass
        return "onduty"
    if s in ("idle", "off", "stopped", "disabled"):
        return "quiet"
    return "unknown"


def meaning_for_pnl(value: Any) -> str:
    """Realized PnL → profit/loss/unknown (zero is unknown, not profit)."""
    if isinstance(value, bool) or value is None:
        return "unknown"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "unknown"
    if num != num:
        return "unknown"
    if num > 0:
        return "profit"
    if num < 0:
        return "loss"
    return "unknown"


def meaning_for_risk(data: Any) -> str:
    """Risk block → risk (high/halted), onduty (normal), quiet (no data)."""
    if not isinstance(data, dict) or not data:
        return "quiet"
    if data.get("halted") is True:
        return "risk"
    dd = data.get("drawdown_pct")
    dd_limit = data.get("drawdown_limit_pct")
    daily = data.get("daily_loss_pct")
    daily_limit = data.get("daily_limit_pct")
    try:
        if dd is not None and dd_limit not in (None, 0):
            ratio = float(dd) / float(dd_limit)
            if ratio >= 0.5:
                return "risk"
        if daily is not None and daily_limit not in (None, 0):
            ratio = float(daily) / float(daily_limit)
            if ratio >= 0.5:
                return "risk"
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    if data.get("equity") is None and dd is None and daily is None:
        return "quiet"
    return "onduty"


def meaning_for_event(kind: Any, data: Any = None) -> str:
    """Map one log-stream event to a fixed meaning key."""
    k = str(kind or "").strip()
    d = data if isinstance(data, dict) else {}
    if k == "trade_closed":
        return meaning_for_pnl(d.get("pnl"))
    if k == "model_free_outcome":
        return meaning_for_pnl(d.get("pnl"))
    if k == "risk":
        return meaning_for_risk(d)
    if k in ERROR_KINDS:
        return "error"
    if k in VETO_KINDS:
        return "veto"
    if k in QUIET_KINDS:
        return "quiet"
    if k == "onduty_state":
        return "onduty" if d.get("to") else "quiet"
    if k in ONDUTY_KINDS:
        return "onduty"
    return "unknown"


def overall_meaning(*, errors: int = 0, halted: bool = False,
                    realized_pnl: Any = None, closed_trades: int = 0,
                    vetoes: int = 0, lines: int = 0,
                    active_lanes: int = 0) -> str:
    """One-glance overall meaning, deterministic and from fixed keys only."""
    if halted:
        return "risk"
    if int(errors or 0) > 0:
        return "error"
    if int(closed_trades or 0) > 0:
        pnl_key = meaning_for_pnl(realized_pnl)
        if pnl_key in ("profit", "loss"):
            return pnl_key
    if int(vetoes or 0) > 0:
        return "veto"
    if int(active_lanes or 0) > 0:
        return "onduty"
    if int(lines or 0) > 0:
        return "onduty"
    return "quiet"


def meaning_for_analysis(summary: Any) -> str:
    """Meaning for an analyst interpretation built from event counts."""
    s = summary if isinstance(summary, dict) else {}
    counts = s.get("by_kind") if isinstance(s.get("by_kind"), dict) else {}
    errors = int(s.get("errors") or counts.get("watch_error", 0) or counts.get("engine_error", 0) or 0)
    closed = int(s.get("closed_trades") or counts.get("trade_closed", 0) or 0)
    pnl = s.get("closed_pnl")
    vetoes = int(counts.get("proposal_vetoed", 0) or 0)
    total = int(s.get("total") or 0)
    return overall_meaning(errors=errors, realized_pnl=pnl, closed_trades=closed,
                           vetoes=vetoes, lines=total)


__all__ = [
    "SEMANTIC_MAP", "SEMANTIC_KEYS", "GLYPHS", "TONES",
    "ERROR_KINDS", "VETO_KINDS", "QUIET_KINDS", "ONDUTY_KINDS",
    "resolve", "require", "is_known", "sanitize_key", "public_map",
    "meaning_for_onduty", "meaning_for_pnl", "meaning_for_risk",
    "meaning_for_event", "overall_meaning", "meaning_for_analysis",
]
