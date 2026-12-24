"""Buffy trader role visibility for the dashboard (paper only).

Reads the two files the server writes for this role:

* ``<var_dir>/journal/buffy_trader.jsonl`` — JSON lines with
  ``time, kind (accept/skip), id, symbol, side, entry, stop, target, price, reason``.
* ``<var_dir>/buffy_intents.json`` — ``{"intents":[{id, symbol, side, entry,
  stop, target, expire, note, used_at?}]}``.

Missing files are an honest empty state (never an error, never invented data).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Optional

from .performance_data import _num, _parse_ts, _iso, _var_dir

MAX_DECISIONS = 50
ROOT_VAR = Path("/var")

_REASON_FA = {
    "accept": "پذیرفته شد",
    "accepted": "پذیرفته شد",
    "skip": "رد شد",
    "rejected": "رد شد",
    "expired": "نیت منقضی شده است",
    "expired_intent": "نیت منقضی شده است",
    "no_intent": "نیت فعالی وجود نداشت",
    "no_active_intent": "نیت فعالی وجود نداشت",
    "no active intent": "نیت فعالی وجود نداشت",
    "used": "نیت قبلاً استفاده شده است",
    "already_used": "نیت قبلاً استفاده شده است",
    "duplicate": "نیت تکراری است",
    "price_moved": "قیمت از محدودهٔ ورود گذشته است",
    "price_far": "قیمت دور از ورود است",
    "bad_price": "قیمت نامعتبر است",
    "invalid_price": "قیمت نامعتبر است",
    "bad_risk": "ریسک نامناسب است",
    "risk": "ریسک نامناسب است",
    "halted": "موتور متوقف است",
    "cooldown": "کول‌داون فعال است",
    "invalid": "دادهٔ نامعتبر است",
}


def _env_path(key: str) -> Optional[Path]:
    raw = (os.environ.get(key) or "").strip()
    return Path(raw).expanduser() if raw else None


def _resolve_path(cfg: Any, sub: str, env_key: str) -> Path:
    explicit = _env_path(env_key)
    if explicit is not None:
        return explicit
    base = _var_dir(cfg)
    candidate = base / sub
    if candidate.exists():
        return candidate
    # Production may keep the var directory at /var even when cfg uses a
    # relative default; prefer the existing real file, else keep base path.
    alt = ROOT_VAR / sub
    if base != ROOT_VAR and alt.exists():
        return alt
    return candidate


def journal_path(cfg: Any = None) -> Path:
    return _resolve_path(cfg, "journal/buffy_trader.jsonl", "BLACKBIRD_BUFFY_JOURNAL")


def intents_path(cfg: Any = None) -> Path:
    return _resolve_path(cfg, "buffy_intents.json", "BLACKBIRD_BUFFY_INTENTS")


def _read_intents(path: Path) -> list[dict]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return []
    items = raw.get("intents") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    out: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        expire_ts = _parse_ts(item.get("expire"))
        used_at = _parse_ts(item.get("used_at"))
        if used_at is not None:
            status = "used"
        elif expire_ts is not None and expire_ts <= 0:
            status = "expired"
        else:
            status = "open"
        out.append({
            "id": item.get("id"),
            "symbol": item.get("symbol"),
            "side": item.get("side"),
            "entry": _num(item.get("entry")),
            "stop": _num(item.get("stop")),
            "target": _num(item.get("target")),
            "expire": expire_ts if expire_ts is not None else item.get("expire"),
            "expire_ts": expire_ts,
            "expire_iso": _iso(expire_ts) if expire_ts is not None else None,
            "note": item.get("note"),
            "used_at": used_at,
            "used_at_iso": _iso(used_at) if used_at is not None else None,
            "status": status,
        })
    return out


def _reason_fa(reason: Any) -> Optional[str]:
    text = str(reason or "").strip()
    if not text:
        return None
    mapped = _REASON_FA.get(text.lower())
    if mapped:
        return mapped
    normalized = text.lower().replace("-", "_").replace(" ", "_")
    return _REASON_FA.get(normalized, text)


def _read_decisions(path: Path) -> list[dict]:
    rows: list[dict] = []
    try:
        if not path.exists():
            return rows
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except (ValueError, json.JSONDecodeError):
                    continue
                if not isinstance(rec, dict):
                    continue
                rows.append(rec)
    except OSError:
        return []
    return rows[-MAX_DECISIONS:]


def _decision_row(rec: dict) -> dict:
    kind_raw = str(rec.get("kind") or "").strip().lower()
    accepted = kind_raw in ("accept", "accepted", "ok", "take", "taken")
    status = "accepted" if accepted else "rejected"
    ts = _parse_ts(rec.get("time"))
    if ts is None:
        ts = _parse_ts(rec.get("ts"))
    reason = rec.get("reason")
    return {
        "time": rec.get("time"),
        "ts": ts,
        "time_iso": _iso(ts) if ts is not None else None,
        "kind": "accept" if accepted else "skip",
        "status": status,
        "status_fa": "پذیرفته شد" if accepted else "رد شد",
        "state_fa": "پذیرفته" if accepted else "رد شده",
        "meaning": "profit" if accepted else "loss",
        "id": rec.get("id"),
        "symbol": rec.get("symbol"),
        "side": rec.get("side"),
        "entry": _num(rec.get("entry")),
        "stop": _num(rec.get("stop")),
        "target": _num(rec.get("target")),
        "price": _num(rec.get("price")),
        "reason": reason,
        "reason_fa": _reason_fa(reason) or "بدون دلیل ثبت‌شده",
    }


def status_payload(cfg: Any = None, *, now: Optional[float] = None) -> dict:
    """Fresh Buffy trader block for GET /api/model/buffy (never raises)."""
    now = time.time() if now is None else float(now)
    jpath = journal_path(cfg)
    ipath = intents_path(cfg)
    journal_exists = jpath.exists()
    intents_exists = ipath.exists()

    intents = _read_intents(ipath)
    active: list[dict] = []
    for item in intents:
        expire_ts = item.get("expire_ts")
        still_active = (
            item.get("status") == "open"
            and item.get("used_at") is None
            and (expire_ts is None or expire_ts > now)
        )
        item["active"] = bool(still_active)
        if still_active:
            active.append(item)

    raw_rows = _read_decisions(jpath)
    decisions = [_decision_row(rec) for rec in reversed(raw_rows)]
    accepts = sum(1 for d in decisions if d["status"] == "accepted")
    skips = sum(1 for d in decisions if d["status"] == "rejected")

    if active:
        state = "active"
        state_fa = "نیت فعال"
    elif decisions:
        state = decisions[0]["status"]
        state_fa = "پذیرفته" if state == "accepted" else "رد شده"
    else:
        state = "empty"
        state_fa = "بدون ثبت"

    available = bool(active or decisions or intents_exists or journal_exists)
    if not available:
        message_fa = "پروندهٔ بافی‌تریدر یا نیت‌ها روی سرور موجود نیست؛ هنوز تصمیمی ثبت نشده است."
    elif not active and not decisions:
        message_fa = "فایل‌ها موجودند اما هنوز نیت فعال یا تصمیمی ثبت نشده است."
    else:
        message_fa = "وضعیت از پروندهٔ نیت‌ها و ژورنال بافی‌تریدر خوانده می‌شود."

    return {
        "id": "buffy_trader",
        "label_fa": "بافی تریدر (Buffy Trader)",
        "ok": True,
        "available": available,
        "state": state,
        "state_fa": state_fa,
        "meaning": (
            "onduty" if state == "active" else (
                "profit" if state == "accepted" else (
                    "loss" if state == "rejected" else "quiet"
                )
            )
        ),
        "generated_at": now,
        "journal_path": str(jpath),
        "intents_path": str(ipath),
        "journal_exists": bool(journal_exists),
        "intents_exists": bool(intents_exists),
        "active_intents": active,
        "intents": intents,
        "decisions": decisions,
        "last_decision": decisions[0] if decisions else None,
        "counts": {
            "active_intents": len(active),
            "total_intents": len(intents),
            "accept": accepts,
            "skip": skips,
            "total_decisions": len(decisions),
        },
        "message_fa": message_fa,
    }


buffy_status = status_payload

__all__ = [
    "journal_path", "intents_path", "status_payload", "buffy_status",
    "MAX_DECISIONS",
]
