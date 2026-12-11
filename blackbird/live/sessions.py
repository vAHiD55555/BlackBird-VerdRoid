"""تقویم سشن بازار (UTC) — کریپتو ۲۴/۷، فارکس تقریب استاندارد بازار بین‌بانکی.

این ماژول فقط «باز/بسته بودن» و نام سشن را می‌دهد؛ هیچ سفارشی ثبت نمی‌کند.
ساعت‌ها تقریبی و بر مبنای UTC هستند (بازار فارکس یکشنبه ۲۱:۰۰ UTC باز و
جمعه ۲۲:۰۰ UTC بسته می‌شود).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from .instruments import infer_market


def _utc(when: Optional[datetime] = None) -> datetime:
    if when is None:
        return datetime.now(timezone.utc)
    if when.tzinfo is None:
        return when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc)


# بازه‌های ساعتی UTC (تقریبی): سیدنی ۲۱-۰۶، توکیو ۰۰-۰۹، لندن ۰۸-۱۷، نیویورک ۱۳-۲۲
def _sessions_at(dt: datetime) -> list[str]:
    h = dt.hour
    out: list[str] = []
    if h >= 21 or h < 6:
        out.append("sydney")
    if 0 <= h < 9:
        out.append("tokyo")
    if 8 <= h < 17:
        out.append("london")
    if 13 <= h < 22:
        out.append("newyork")
    return out


def is_forex_open(when: Optional[datetime] = None) -> bool:
    dt = _utc(when)
    wd = dt.weekday()  # Mon=0 ... Sat=5, Sun=6
    if wd == 5:  # شنبه کامل بسته
        return False
    if wd == 6:  # یکشنبه: قبل از ۲۱ UTC بسته
        return dt.hour >= 21
    if wd == 4 and dt.hour >= 22:  # جمعه شب بسته
        return False
    return True


def next_forex_open(when: Optional[datetime] = None) -> datetime:
    dt = _utc(when)
    if is_forex_open(dt):
        return dt
    wd = dt.weekday()
    if wd == 6:  # یکشنبه، همان روز ۲۱:۰۰
        return dt.replace(hour=21, minute=0, second=0, microsecond=0)
    # جمعه پس از ۲۲ یا شنبه -> یکشنبهٔ پیشِ رو ۲۱:۰۰
    days_ahead = (6 - wd) % 7
    if days_ahead == 0:
        days_ahead = 7
    sunday = dt + timedelta(days=days_ahead)
    return sunday.replace(hour=21, minute=0, second=0, microsecond=0)


def session_status(market: str = "auto", symbol: Optional[str] = None,
                   when: Optional[datetime] = None) -> dict:
    dt = _utc(when)
    m = str(market or "auto").lower()
    if m not in ("crypto", "forex"):
        m = infer_market(symbol) if symbol else "crypto"
    if m == "crypto":
        return {
            "market": "crypto", "open": True, "session": "24/7",
            "sessions": ["crypto-24/7"], "weekend": dt.weekday() >= 5,
            "utc": dt.isoformat(), "next_open_utc": None,
        }
    open_now = is_forex_open(dt)
    sessions = _sessions_at(dt) if open_now else []
    if not sessions:
        session_name = "closed"
    elif len(sessions) > 1:
        session_name = "overlap:" + "+".join(sessions)
    else:
        session_name = sessions[0]
    return {
        "market": "forex", "open": open_now, "session": session_name,
        "sessions": sessions, "weekend": dt.weekday() >= 5,
        "utc": dt.isoformat(),
        "next_open_utc": None if open_now else next_forex_open(dt).isoformat(),
    }


def session_for_symbol(symbol: str, when: Optional[datetime] = None) -> dict:
    return session_status(infer_market(symbol), symbol=symbol, when=when)
