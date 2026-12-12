"""GitHub OAuth2 — ورود با حساب GitHub (فقط standard library).

جریان استاندارد OAuth وب:
  1. مرورگر به GET /api/auth/github می‌رود → ریدایرکت به github.com/login/oauth/authorize
     (با state تصادفی در کوکی HttpOnly کوتاه‌مدت).
  2. GitHub با code+state به /api/auth/github/callback برمی‌گردد.
  3. سرور code را با client_secret در github.com/login/oauth/access_token عوض می‌کند،
     سپس GET https://api.github.com/user (و در صورت نیاز /user/emails و /user/orgs)
     را صدا می‌زند. هر خطا fail-closed است؛ هیچ نشست جعلی ساخته نمی‌شود.

متغیرهای محیطی (در هر فراخوانی تازه خوانده می‌شوند):
  GITHUB_CLIENT_ID            — شناسه OAuth App گیت‌هاب
  GITHUB_CLIENT_SECRET        — راز OAuth App (فقط سمت سرور)
  GITHUB_AUTHORIZED_LOGINS    — login یا login:role (نقش: admin|employer|user)، با کاما
  GITHUB_OWNER_LOGIN          — اگر تنظیم شود، این لاگین همیشه admin است
  GITHUB_ALLOWED_ORGS         — (اختیاری) نام سازمان‌های گیت‌هاب مجاز، با کاما

فingerprint/اثر انگشت دستگاه برای احراز وب ممکن و امن نیست و استفاده نمی‌شود؛
هویت فقط از پاسخ تأییدشده خود GitHub می‌آید.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Optional

VALID_ROLES = frozenset({"admin", "employer", "user"})
AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"
USER_URL = "https://api.github.com/user"
EMAILS_URL = "https://api.github.com/user/emails"
ORGS_URL = "https://api.github.com/user/orgs"
SCOPE = "read:user user:email"


@dataclass
class GitHubUser:
    login: str = ""
    id: int = 0
    name: str = ""
    email: str = ""
    picture: str = ""

    def to_dict(self) -> dict:
        return {
            "login": self.login,
            "id": self.id,
            "name": self.name,
            "email": self.email,
            "picture": self.picture,
        }


def parse_authorized_logins(raw: Optional[str] = None) -> dict[str, str]:
    if raw is None:
        raw = os.environ.get("GITHUB_AUTHORIZED_LOGINS", "")
    out: dict[str, str] = {}
    for item in (raw or "").split(","):
        item = item.strip()
        if not item:
            continue
        if ":" in item:
            login, role = item.rsplit(":", 1)
            login, role = login.strip().lower(), role.strip().lower()
            if role not in VALID_ROLES:
                continue
        else:
            login, role = item.strip().lower(), "user"
        if login:
            out[login] = role
    return out


def parse_allowed_orgs(raw: Optional[str] = None) -> set[str]:
    if raw is None:
        raw = os.environ.get("GITHUB_ALLOWED_ORGS", "")
    return {o.strip().lower() for o in (raw or "").split(",") if o.strip()}


class GitHubAuth:
    """تبدیل code گیت‌هاب به کاربر تأییدشده — fail-closed."""

    def __init__(self, client_id: str | None = None, client_secret: str | None = None) -> None:
        self._client_id_override = client_id
        self._client_secret_override = client_secret

    @property
    def client_id(self) -> str:
        if self._client_id_override is not None:
            return str(self._client_id_override).strip()
        return (os.environ.get("GITHUB_CLIENT_ID", "") or "").strip()

    @property
    def client_secret(self) -> str:
        if self._client_secret_override is not None:
            return str(self._client_secret_override).strip()
        return (os.environ.get("GITHUB_CLIENT_SECRET", "") or "").strip()

    @property
    def enabled(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def authorized_logins_count(self) -> int:
        return len(parse_authorized_logins())

    def role_for_login(self, login: str) -> Optional[str]:
        login = (login or "").strip().lower()
        if not login:
            return None
        owner = (os.environ.get("GITHUB_OWNER_LOGIN", "") or "").strip().lower()
        if owner and login == owner:
            return "admin"
        return parse_authorized_logins().get(login)

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        params = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "scope": SCOPE,
            "state": state,
        }
        return AUTHORIZE_URL + "?" + urllib.parse.urlencode(params)

    # ---------- HTTP (فقط urllib) ----------
    @staticmethod
    def _request_json(url: str, *, token: str = "", data: dict | None = None):
        body = None
        headers = {
            "Accept": "application/json",
            "User-Agent": "BlackBird/3.2",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if data is not None:
            body = urllib.parse.urlencode(data).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=body, headers=headers, method="POST" if data is not None else "GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read(512 * 1024).decode("utf-8"))
        if not isinstance(payload, (dict, list)):
            raise ValueError("پاسخ GitHub نامعتبر است")
        return payload

    def exchange_code_for_user(self, code: str, redirect_uri: str = "") -> tuple[Optional[dict], str]:
        """(user_dict, "") در موفقیت؛ (None, خطا) در هر شکست."""
        if not self.enabled:
            return None, "ورود با GitHub پیکربندی نشده است"
        if not code:
            return None, "کد ورود GitHub موجود نیست"
        data = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "code": code,
        }
        if redirect_uri:
            data["redirect_uri"] = redirect_uri
        try:
            payload = self._request_json(TOKEN_URL, data=data)
        except Exception:
            return None, "تبدیل کد GitHub ناموفق بود"
        if not isinstance(payload, dict) or payload.get("error") or not payload.get("access_token"):
            return None, "تبدیل کد GitHub ناموفق بود"
        access_token = str(payload["access_token"])
        try:
            profile = self._request_json(USER_URL, token=access_token)
        except Exception:
            return None, "دریافت پروفایل GitHub ناموفق بود"
        if not isinstance(profile, dict) or not profile.get("login"):
            return None, "پروفایل GitHub نامعتبر است"
        login = str(profile["login"]).strip()
        email = str(profile.get("email") or "").strip().lower()
        if not email:
            email = self._primary_email(access_token)
        if parse_allowed_orgs():
            try:
                orgs = self._request_json(ORGS_URL, token=access_token)
            except Exception:
                return None, "بررسی سازمان GitHub ناموفق بود"
            logins = set()
            if isinstance(orgs, list):
                for org in orgs:
                    if isinstance(org, dict) and org.get("login"):
                        logins.add(str(org["login"]).strip().lower())
            if not (logins & parse_allowed_orgs()):
                return None, "این حساب GitHub عضو سازمان مجاز نیست"
        user_id = profile.get("id")
        user = GitHubUser(
            login=login,
            id=int(user_id) if isinstance(user_id, int) else 0,
            name=str(profile.get("name") or login),
            email=email,
            picture=str(profile.get("avatar_url") or ""),
        )
        return user.to_dict(), ""

    def _primary_email(self, access_token: str) -> str:
        try:
            payload = self._request_json(EMAILS_URL, token=access_token)
        except Exception:
            return ""
        if not isinstance(payload, list):
            return ""
        candidates = [e for e in payload if isinstance(e, dict) and e.get("email")]
        for entry in candidates:
            if entry.get("primary") and entry.get("verified"):
                return str(entry["email"]).strip().lower()
        for entry in candidates:
            if entry.get("verified"):
                return str(entry["email"]).strip().lower()
        return ""

    def snapshot(self) -> dict:
        return {
            "enabled": self.enabled,
            "authorized_logins_configured": self.authorized_logins_count(),
            "allowed_orgs_configured": len(parse_allowed_orgs()),
        }
