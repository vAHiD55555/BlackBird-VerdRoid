"""simple_auth — احراز هویتی ساده با یوزر/پسورد و توکن ادمین.

پیکربندی از متغیر محیطی BLACKBIRD_USERS (email:password_hash:role,...) و ADMIN_TOKEN.
هش رمز: SHA-256(salt + password) — salt ثابت از env برای پایداری (SALT یا پیش‌فرض).
بدون کتابخانهٔ خارجی؛ فقط stdlib.
"""

from __future__ import annotations

import hashlib
import os
import threading
from dataclasses import dataclass
from typing import Optional

_SALT = (os.environ.get("BLACKBIRD_USERS_SALT") or "blackbird-salt-v1").encode("utf-8")
_LOCK = threading.RLock()

@dataclass(frozen=True)
class SimpleUser:
    username: str
    password_hash: str
    role: str

_USERS: list[SimpleUser] = []
_ADMIN_TOKEN: str = ""


def _hash_password(password: str) -> str:
    return hashlib.sha256(_SALT + password.encode("utf-8")).hexdigest()


def _load_users() -> None:
    global _USERS, _ADMIN_TOKEN
    with _LOCK:
        _USERS = []
        raw = os.environ.get("BLACKBIRD_USERS", "").strip()
        for entry in raw.split(","):
            entry = entry.strip()
            if not entry:
                continue
            parts = entry.split(":", 2)
            if len(parts) != 3:
                continue
            username, pwd_hash, role = parts
            username = username.strip().lower()
            pwd_hash = pwd_hash.strip().lower()
            role = role.strip().lower()
            if "@" not in username or role not in ("admin", "employer", "user"):
                continue
            if len(pwd_hash) != 64:
                continue
            _USERS.append(SimpleUser(username, pwd_hash, role))
        _ADMIN_TOKEN = (os.environ.get("ADMIN_TOKEN", "") or "").strip()


def users_configured() -> bool:
    _load_users()
    return len(_USERS) > 0


def admin_token_configured() -> bool:
    _load_users()
    return bool(_ADMIN_TOKEN)


def simple_users_count() -> int:
    _load_users()
    return len(_USERS)


def verify_password(username: str, password: str) -> Optional[str]:
    """بررسی یوزر/پسورد. نقش را برمی‌گرداند یا None."""
    _load_users()
    uname = (username or "").strip().lower()
    target_hash = _hash_password(password or "")
    for u in _USERS:
        if u.username == uname and u.password_hash == target_hash:
            return u.role
    return None


def verify_admin_token(token: str) -> bool:
    """بررسی توکن ادمین (constant-time)."""
    _load_users()
    if not _ADMIN_TOKEN:
        return False
    import hmac
    return hmac.compare_digest(_ADMIN_TOKEN, (token or "").strip())


def generate_user_entry(email: str, password: str, role: str) -> str:
    """تولید ورودی برای BLACKBIRD_USERS (برای استفاده ادمین در پنل مخفی)."""
    return f"{email.lower().strip()}:{_hash_password(password)}:{role.lower().strip()}"