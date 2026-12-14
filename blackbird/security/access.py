"""AccessControl — کنترل دسترسی پیش‌فرض-بسته (default-deny).

قواعد:
- فقط فهرست کوتاه و صریحی از مسیرها عمومی است؛ هر چیز دیگر نیازمند جلسهٔ معتبر.
- عضویت سازمانی از راه ایمیل/دامنهٔ مجاز تعیین می‌شود؛ حساب گوگلِ بیرونی
  «معتبر» است اما «مجاز» نیست و فقط دموی کهکشان را می‌بیند.
- مسیرهای حساس (ops، تغییر پیکربندی، کنترل موتور) فقط برای نقش admin.
- ابتکار عمل با کارفرما نیست: هیچ مسیری با «ناشناس» باز نمی‌شود.

جلسه‌ها در حافظه نگه‌داری می‌شوند (سرور تک‌نمونه) و کوکی HttpOnly دارند؛
هیچ توکنی در JavaScript یا localStorage قرار نمی‌گیرد.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from .cloudflare import CloudflareInfo, CloudflareShield
from .cloudflare_access import CloudflareAccessAuth, CloudflareAccessResult
from .github_auth import GitHubAuth
from .google_auth import GoogleAuth, GoogleAuthResult
from .ids import IntrusionDetector


class Role(str):
    ADMIN = "admin"
    EMPLOYER = "employer"
    USER = "user"

    @classmethod
    def all(cls) -> list[str]:
        return [cls.ADMIN, cls.EMPLOYER, cls.USER]

    @classmethod
    def hierarchy(cls) -> dict[str, int]:
        return {cls.USER: 1, cls.EMPLOYER: 2, cls.ADMIN: 3}

    @classmethod
    def label_fa(cls, role: str) -> str:
        return {
            cls.ADMIN: "مدیر سیستم",
            cls.EMPLOYER: "کارفرما",
            cls.USER: "کاربر سازمانی",
        }.get(role, role)


@dataclass
class Session:
    token: str
    email: str
    name: str
    picture: str
    sub: str
    role: str = Role.USER
    created_at: float = field(default_factory=time.time)
    last_access: float = field(default_factory=time.time)
    ip: str = ""
    ua_hash: str = ""
    ttl: float = 8 * 3600.0
    absolute_ttl: float = 24 * 3600.0

    def is_expired(self) -> bool:
        now = time.time()
        return (now - self.last_access > self.ttl) or (now - self.created_at > self.absolute_ttl)

    def has_role(self, required: str) -> bool:
        return Role.hierarchy().get(self.role, 0) >= Role.hierarchy().get(required, 0)

    def touch(self) -> None:
        self.last_access = time.time()


@dataclass
class AccessDecision:
    allowed: bool
    reason: str = ""
    user: Optional[Session] = None
    cf_info: Optional[CloudflareInfo] = None
    status_code: int = 200
    is_member: bool = True


# ──────────────────────────────────────────────────────────────────────────────
# Confirmation Queue (تایید دستی درخواست‌های ردشده)
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class ConfirmationRequest:
    """یک درخواست ردشده که در انتظار تأیید ادمین است."""
    id: str
    created_at: float
    ip: str
    path: str
    method: str
    reason: str
    status_code: int
    email: str = ""           # اگر قابل استخراج باشد (مثلاً از توکن گوگل)
    user_agent: str = ""
    cf_info: Optional[CloudflareInfo] = None
    body_preview: str = ""    # پیش‌نمای بدنهٔ درخواست (محدود)
    # وضعیت تأیید
    status: str = "pending"   # pending | approved | rejected | auto_whitelisted
    decided_at: float = 0.0
    decided_by: str = ""      # ایمیل ادمینی که تصمیم گرفت
    decision_note: str = ""


class ConfirmationQueue:
    """صف تأیید دستی برای درخواست‌های ردشده.
    
    ادمین می‌تواند درخواست‌های ردشده را ببیند، تأیید کند (به وایت‌لیست اضافه کند)
    یا رد کند. این سیستم مانع از مسدود شدن کاربران مشروع در اثر تنظیمات سخت‌گیرانه می‌شود.
    """

    MAX_QUEUE = 500
    MAX_BODY_PREVIEW = 200

    def __init__(self) -> None:
        self._queue: dict[str, ConfirmationRequest] = {}
        self._lock = threading.RLock()

    def _make_id(self) -> str:
        return secrets.token_urlsafe(12)

    def _trim(self) -> None:
        if len(self._queue) <= self.MAX_QUEUE:
            return
        # قدیمی‌ترین‌ها را حذف کن
        items = sorted(self._queue.values(), key=lambda x: x.created_at)
        for item in items[:len(items) - self.MAX_QUEUE]:
            self._queue.pop(item.id, None)

    def add(self, ip: str, path: str, method: str, reason: str, status_code: int,
            email: str = "", user_agent: str = "", cf_info: Optional[CloudflareInfo] = None,
            body: str = "") -> ConfirmationRequest:
        """اضافه کردن یک درخواست ردشده به صف تأیید."""
        cid = self._make_id()
        body_preview = (body or "")[:self.MAX_BODY_PREVIEW]
        req = ConfirmationRequest(
            id=cid,
            created_at=time.time(),
            ip=ip,
            path=path,
            method=method,
            reason=reason,
            status_code=status_code,
            email=email,
            user_agent=user_agent,
            cf_info=cf_info,
            body_preview=body_preview,
        )
        with self._lock:
            self._queue[cid] = req
            self._trim()
        return req

    def get(self, cid: str) -> Optional[ConfirmationRequest]:
        with self._lock:
            return self._queue.get(cid)

    def list(self, status: str = "pending", limit: int = 100) -> list[ConfirmationRequest]:
        """فهرست درخواست‌ها (فقط pending به‌صورت پیش‌فرض)."""
        with self._lock:
            items = [r for r in self._queue.values() if r.status == status]
            items.sort(key=lambda x: x.created_at, reverse=True)
            return items[:limit]

    def all(self, limit: int = 200) -> list[ConfirmationRequest]:
        with self._lock:
            items = list(self._queue.values())
            items.sort(key=lambda x: x.created_at, reverse=True)
            return items[:limit]

    def decide(self, cid: str, admin_email: str, approved: bool, note: str = "") -> tuple[bool, str]:
        """تأیید یا رد یک درخواست توسط ادمین."""
        with self._lock:
            req = self._queue.get(cid)
            if not req:
                return False, "درخواست یافت نشد"
            if req.status != "pending":
                return False, f"درخواست قبلاً {req.status} شده است"
            req.status = "approved" if approved else "rejected"
            req.decided_at = time.time()
            req.decided_by = admin_email
            req.decision_note = note
            return True, f"درخواست {'تأیید' if approved else 'رد'} شد"

    def cleanup_old(self, max_age_sec: float = 7 * 86400) -> int:
        """حذف درخواست‌های قدیمی (پیش‌فرض ۷ روز)."""
        now = time.time()
        removed = 0
        with self._lock:
            for cid, req in list(self._queue.items()):
                if now - req.created_at > max_age_sec:
                    self._queue.pop(cid, None)
                    removed += 1
        return removed

    def snapshot(self) -> dict:
        with self._lock:
            pending = sum(1 for r in self._queue.values() if r.status == "pending")
            approved = sum(1 for r in self._queue.values() if r.status == "approved")
            rejected = sum(1 for r in self._queue.values() if r.status == "rejected")
            return {
                "total": len(self._queue),
                "pending": pending,
                "approved": approved,
                "rejected": rejected,
            }


class AuthThrottle:
    """محدودیت نرخ ورود — ضدحملهٔ brute-force روی توکن/حساب."""

    def __init__(self, max_failures: int = 10, window: float = 300.0, block_for: float = 600.0) -> None:
        self.max_failures = max_failures
        self.window = window
        self.block_for = block_for
        self._failures: dict[str, list[float]] = {}
        self._blocked: dict[str, float] = {}
        self._lock = threading.Lock()

    def blocked(self, ip: str) -> bool:
        with self._lock:
            until = self._blocked.get(ip)
            if until and time.time() < until:
                return True
            if until:
                del self._blocked[ip]
            return False

    def fail(self, ip: str) -> None:
        now = time.time()
        with self._lock:
            hits = [t for t in self._failures.get(ip, []) if now - t <= self.window]
            hits.append(now)
            self._failures[ip] = hits
            if len(hits) >= self.max_failures:
                self._blocked[ip] = now + self.block_for
                self._failures[ip] = []

    def reset(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip, None)


class AccessControl:
    # مسیرهای عمومی — حداقلی و صریح
    PUBLIC_EXACT: frozenset[str] = frozenset({
        "/",
        "/demo",
        "/dashboard",
        "/guide",
        "/health",
        "/healthz",
        "/readyz",
        "/api/public/status",
        "/api/auth/google",
        "/api/auth/login",
        "/api/auth/token",
        "/api/auth/github",
        "/api/auth/github/callback",
        "/mobile",
        "/api/auth/cf",
        "/api/auth/cloudflare",
        "/auth/github",
        "/favicon.ico",
        "/api/session",
    })
    PUBLIC_PREFIXES: tuple[str, ...] = ("/static/",)

    # فقط admin
    ADMIN_PREFIXES: tuple[str, ...] = ("/ops/",)
    ADMIN_EXACT: frozenset[str] = frozenset({
        "/api/control",
        "/api/config/guard/apply",
        "/api/config/guard/approve",
        "/api/config/guard/reject",
        "/api/config/guard/ignore",
        "/api/vars/apply",
        "/api/telegram/poll",
        "/api/email/test",
        "/api/notify/test",
        "/api/weekly/run",
        "/api/admin/whitelist",
        "/api/admin/env",
        "/api/admin/confirmations",   # ← جدید: صف تأیید
    })

    def __init__(self) -> None:
        self.google = GoogleAuth()
        self.github = GitHubAuth()
        self.cloudflare = CloudflareShield()
        self.cf_access = CloudflareAccessAuth()
        self.ids = IntrusionDetector(window=60.0, max_requests=240)
        self.throttle = AuthThrottle()
        self.sessions: dict[str, Session] = {}
        self._lock = threading.RLock()
        self.email_roles: dict[str, str] = self._load_authorized_emails()
        self.allowed_domains: set[str] = {
            d.strip().lower()
            for d in os.environ.get("GOOGLE_ALLOWED_DOMAINS", "").split(",")
            if d.strip()
        }
        for _email, _role in self._load_cloudflare_access_emails().items():
            self.email_roles.setdefault(_email, _role)
        owner = os.environ.get("BLACKBIRD_OWNER_EMAIL", "").strip().lower()
        if owner:
            self.email_roles.setdefault(owner, Role.ADMIN)
        self.stats = {"requests": 0, "blocked": 0, "authed": 0, "cf_verified": 0,
                      "nonmember": 0, "denied_role": 0, "cf_access_nonmember": 0,
                      "github_nonmember": 0, "simple_failed": 0, "token_failed": 0,
                      "confirmations_pending": 0}
        # لوگو تپ برای پنل ادمین مخفی
        self._logo_taps: dict[str, list[float]] = {}
        # صف تأیید دستی
        self.confirmations = ConfirmationQueue()

    # ---------- عضویت ----------
    @staticmethod
    def _load_authorized_emails() -> dict[str, str]:
        """email:role,email:role — ناشناس‌ها هرگز عضو نمی‌شوند."""
        raw = os.environ.get("GOOGLE_AUTHORIZED_EMAILS", "").strip()
        out: dict[str, str] = {}
        for entry in raw.split(","):
            entry = entry.strip()
            if not entry or ":" not in entry:
                continue
            email, role = entry.split(":", 1)
            email, role = email.strip().lower(), role.strip().lower()
            if "@" not in email or role not in Role.all():
                continue
            out[email] = role
        return out

    @staticmethod
    def _load_cloudflare_access_emails() -> dict[str, str]:
        """CLOUDFLARE_ACCESS_ALLOWED_EMAILS — email یا email:role؛ پیش‌فرض جعلی ندارد."""
        raw = os.environ.get("CLOUDFLARE_ACCESS_ALLOWED_EMAILS", "").strip()
        out: dict[str, str] = {}
        for entry in raw.split(","):
            entry = entry.strip()
            if not entry:
                continue
            if ":" in entry:
                email, role = entry.split(":", 1)
                email, role = email.strip().lower(), role.strip().lower()
            else:
                email, role = entry.lower(), Role.USER
            if "@" in email and role in Role.all():
                out[email] = role
        return out

    def role_for(self, email: str, hosted_domain: str = "") -> Optional[str]:
        """نقش عضو سازمان؛ None یعنی غیرمجاز (دمو)."""
        email = (email or "").strip().lower()
        if not email:
            return None
        if email in self.email_roles:
            return self.email_roles[email]
        domain = email.split("@")[-1]
        if domain and domain in self.allowed_domains:
            return Role.USER
        hd = (hosted_domain or "").strip().lower()
        if hd and hd in self.allowed_domains:
            return Role.USER
        return None

    # ---------- جلسه ----------
    def create_session(self, email: str, name: str, picture: str, sub: str,
                       role: str, ip: str = "", user_agent: str = "") -> Session:
        token = secrets.token_urlsafe(32)
        sess = Session(
            token=token, email=email, name=name, picture=picture, sub=sub,
            role=role, ip=ip,
            ua_hash=hashlib.sha256((user_agent or "").encode("utf-8")).hexdigest()[:16],
        )
        with self._lock:
            self._purge_locked()
            # سقف جلسات فعال — جلوگیری از رشد بی‌کران حافظه
            if len(self.sessions) >= 500:
                oldest = sorted(self.sessions.values(), key=lambda s: s.last_access)[:100]
                for s in oldest:
                    self.sessions.pop(s.token, None)
            self.sessions[token] = sess
        return sess

    def get_session(self, token: str) -> Optional[Session]:
        if not token:
            return None
        with self._lock:
            sess = self.sessions.get(token)
            if sess is None:
                return None
            if sess.is_expired():
                self.sessions.pop(token, None)
                return None
            sess.touch()
            return sess

    def remove_session(self, token: str) -> None:
        with self._lock:
            self.sessions.pop(token or "", None)

    def _purge_locked(self) -> None:
        for token in [t for t, s in self.sessions.items() if s.is_expired()]:
            self.sessions.pop(token, None)

    # ---------- ورود ساده (یوزر/پسورد + توکن ادمین) ----------
    def _simple_auth_enabled(self) -> bool:
        try:
            from ..simple_auth import users_configured
            return users_configured()
        except Exception:
            return False

    def _admin_token_enabled(self) -> bool:
        try:
            from ..simple_auth import admin_token_configured
            return admin_token_configured()
        except Exception:
            return False

    def _members_configured(self) -> int:
        total = len(self.email_roles) + len(self.allowed_domains)
        try:
            total += self.github.authorized_logins_count()
        except Exception:
            pass
        try:
            from ..simple_auth import simple_users_count
            total += simple_users_count()
        except Exception:
            pass
        return total

    def authenticate_simple(self, username: str, password: str, ip: str = "") -> tuple[Optional[str], str]:
        """(نقش، "") در موفقیت؛ (None، دلیل) در شکست — با throttle."""
        if self.throttle.blocked(ip):
            return None, "تلاش‌های ناموفق زیاد؛ چند دقیقه بعد تلاش کنید"
        from ..simple_auth import verify_password

        role = verify_password(str(username or ""), str(password or ""))
        if role is None:
            self.throttle.fail(ip)
            self.stats["simple_failed"] += 1
            return None, "نام کاربری یا رمز عبور نادرست است"
        self.throttle.reset(ip)
        return role, ""

    def authenticate_admin_token(self, token: str, ip: str = "") -> tuple[Optional[str], str]:
        """(admin، "") اگر ADMIN_TOKEN درست باشد؛ وگرنه (None، دلیل)."""
        if self.throttle.blocked(ip):
            return None, "تلاش‌های ناموفق زیاد؛ چند دقیقه بعد تلاش کنید"
        from ..simple_auth import verify_admin_token

        if not verify_admin_token(str(token or "")):
            self.throttle.fail(ip)
            self.stats["token_failed"] += 1
            return None, "توکن مدیر نادرست است"
        self.throttle.reset(ip)
        return Role.ADMIN, ""

    def authenticate_github_login(self, login: str, ip: str = "") -> tuple[Optional[str], str]:
        """نقش کاربر GitHub تأییدشده؛ کد خطا: blocked | not_member | "" """
        if self.throttle.blocked(ip):
            return None, "blocked"
        role = self.github.role_for_login(login)
        if role is None:
            self.stats["github_nonmember"] += 1
            self.throttle.reset(ip)
            return None, "not_member"
        self.throttle.reset(ip)
        return role, ""

    # ---------- ورود گوگل ----------
    def authenticate_google(self, id_token: str, ip: str = "", user_agent: str = "") -> tuple[GoogleAuthResult, Optional[str]]:
        """تأیید توکن؛ بازگرداندن (نتیجه، نقش). نقش None = غیرعضو."""
        if self.throttle.blocked(ip):
            return GoogleAuthResult(ok=False, error="تلاش‌های ناموفق زیاد؛ چند دقیقه بعد تلاش کنید"), None
        result = self.google.verify_token(id_token)
        if not result.ok or result.user is None:
            self.throttle.fail(ip)
            return result, None
        role = self.role_for(result.user.email, result.user.hosted_domain)
        if role is None:
            self.stats["nonmember"] += 1
            self.throttle.reset(ip)
            return result, None
        self.throttle.reset(ip)
        return result, role

    def authenticate_cloudflare_access(self, token: str, ip: str = "", user_agent: str = "") -> tuple[CloudflareAccessResult, Optional[str]]:
        """تأیید JWT کلودفلر؛ هدر ایمیل به‌تنهایی کافی نیست (fail-closed)."""
        if self.throttle.blocked(ip):
            return CloudflareAccessResult(ok=False, error="تلاش‌های ناموفق زیاد؛ چند دقیقه بعد تلاش کنید"), None
        result = self.cf_access.verify_token(token)
        if not result.ok or not result.email:
            self.throttle.fail(ip)
            return result, None
        role = self.role_for(result.email)
        if role is None:
            self.stats["cf_access_nonmember"] += 1
            self.throttle.reset(ip)
            return result, None
        self.throttle.reset(ip)
        return result, role

    # ---------- تصمیم مسیر ----------
    def _is_public(self, base: str) -> bool:
        if base in self.PUBLIC_EXACT:
            return True
        return any(base.startswith(p) for p in self.PUBLIC_PREFIXES)

    def _is_admin_only(self, base: str) -> bool:
        return base in self.ADMIN_EXACT or any(base.startswith(p) for p in self.ADMIN_PREFIXES)

    def _extract_email_from_token(self, token: str) -> str:
        """تلاش برای استخراج ایمیل از توکن (برای لاگ.confirmation)."""
        if not token:
            return ""
        # توکن جلسه: می‌توانیم از sessions بگیریم
        sess = self.get_session(token)
        if sess:
            return sess.email
        return ""

    def _log_confirmation(self, remote_addr: str, headers, path: str, method: str,
                          body: str, reason: str, status_code: int,
                          cf_info: Optional[CloudflareInfo], token: str) -> None:
        """ثبت درخواست ردشده در صف تأیید."""
        email = self._extract_email_from_token(token)
        ua = headers.get("User-Agent", "") if headers else ""
        self.confirmations.add(
            ip=remote_addr,
            path=path,
            method=method,
            reason=reason,
            status_code=status_code,
            email=email,
            user_agent=ua,
            cf_info=cf_info,
            body=body,
        )
        self.stats["confirmations_pending"] = self.confirmations.snapshot()["pending"]

    def decide(self, remote_addr: str, headers, path: str, body: str = "",
               token: str = "") -> AccessDecision:
        self.stats["requests"] += 1

        cf_info = self.cloudflare.extract(remote_addr, headers)
        if cf_info.verified:
            self.stats["cf_verified"] += 1
        real_ip = cf_info.real_ip or remote_addr

        # IDS: فقط مسیر و User-Agent — بدنه JSON دادهٔ کاربر است و نباید
        # باعث قرنطینهٔ مدیر شود (باگ self-DoS در نسخهٔ قبل).
        ev = self.ids.inspect(real_ip, path, headers.get("User-Agent", ""))
        if ev is not None and ev.severity in ("high", "medium"):
            self.stats["blocked"] += 1
            decision = AccessDecision(allowed=False, reason="درخواست مسدود شد (IDS)",
                                      cf_info=cf_info, status_code=403)
            self._log_confirmation(real_ip, headers, path, "GET", body, decision.reason,
                                   decision.status_code, cf_info, token)
            return decision

        base = path.split("?")[0]
        if self._is_public(base):
            return AccessDecision(allowed=True, cf_info=cf_info)

        if not token:
            auth_header = headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                token = auth_header[7:].strip()

        session = self.get_session(token)
        if session is None:
            self.stats["blocked"] += 1
            decision = AccessDecision(allowed=False, reason="احراز هویت سازمانی لازم است",
                                      cf_info=cf_info, status_code=401)
            self._log_confirmation(real_ip, headers, path, "GET", body, decision.reason,
                                   decision.status_code, cf_info, token)
            return decision

        if self._is_admin_only(base) and not session.has_role(Role.ADMIN):
            self.stats["denied_role"] += 1
            decision = AccessDecision(allowed=False, reason="این عملیات فقط برای مدیر سیستم است",
                                      user=session, cf_info=cf_info, status_code=403)
            self._log_confirmation(real_ip, headers, path, "GET", body, decision.reason,
                                   decision.status_code, cf_info, token)
            return decision

        self.stats["authed"] += 1
        return AccessDecision(allowed=True, user=session, cf_info=cf_info)

    # ---------- پنل ادمین مخفی: ۶ ضربه روی لوگو ----------
    def record_logo_tap(self, session_token: str) -> dict:
        """ثبت ضربه روی لوگو برای دسترسی به پنل ادمین مخفی.
        پس از ۶ ضربه در ۱۰ ثانیه، ادمین به پنل whitelist/env دسترسی می‌یابد.
        """
        session = self.get_session(session_token)
        if not session or not session.has_role(Role.ADMIN):
            return {"ok": False, "taps": 0, "required": 6}

        now = time.time()
        with self._lock:
            taps = self._logo_taps.get(session.token, [])
            # فقط ضربه‌های ۱۰ ثانیه اخیر
            taps = [t for t in taps if now - t < 10.0]
            taps.append(now)
            self._logo_taps[session.token] = taps
            count = len(taps)

        if count >= 6:
            return {"ok": True, "taps": count, "unlocked": True}
        return {"ok": True, "taps": count, "unlocked": False}

    # ---------- مدیریت وایت‌لیست (فقط ادمین از پنل مخفی) ----------
    def add_whitelist_entry(self, email: str, role: str, actor: str) -> tuple[bool, str]:
        """افزودن/به‌روزرسانی ورود در وایت‌لیست. فقط ادمین."""
        email = (email or "").strip().lower()
        role = (role or "").strip().lower()
        if not email or "@" not in email:
            return False, "ایمیل نامعتبر"
        if role not in Role.all():
            return False, "نقش نامعتبر (admin|employer|user)"
        with self._lock:
            old_role = self.email_roles.get(email)
            self.email_roles[email] = role
        # همگام‌سازی با متغیر محیطی (فقط برای خواندن در لاگ/بازآفرینی)
        try:
            current = os.environ.get("GOOGLE_AUTHORIZED_EMAILS", "")
            entries = [e for e in current.split(",") if e.strip() and ":" in e and e.split(":")[0].strip().lower() != email]
            entries.append(f"{email}:{role}")
            os.environ["GOOGLE_AUTHORIZED_EMAILS"] = ",".join(entries)
        except Exception:
            pass
        return True, f"ورود {email} با نقش {role} {'به‌روزرسانی' if old_role else 'افزوده'} شد."

    def remove_whitelist_entry(self, email: str, actor: str) -> tuple[bool, str]:
        """حذف ورود از وایت‌لیست. فقط ادمین."""
        email = (email or "").strip().lower()
        with self._lock:
            if email not in self.email_roles:
                return False, "ورودی یافت نشد"
            del self.email_roles[email]
        try:
            current = os.environ.get("GOOGLE_AUTHORIZED_EMAILS", "")
            entries = [e for e in current.split(",") if e.strip() and ":" in e and e.split(":")[0].strip().lower() != email]
            os.environ["GOOGLE_AUTHORIZED_EMAILS"] = ",".join(entries)
        except Exception:
            pass
        return True, f"ورودی {email} حذف شد."

    def list_whitelist(self) -> list[dict]:
        """فهرست وایت‌لیست برای پنل ادمین."""
        with self._lock:
            return [{"email": e, "role": r, "label": Role.label_fa(r)} for e, r in self.email_roles.items()]

    # ---------- مدیریت صف تأیید (فقط ادمین) ----------
    def list_confirmations(self, status: str = "pending", limit: int = 100) -> list[dict]:
        """فهرست درخواست‌های در انتظار تأیید."""
        items = self.confirmations.list(status=status, limit=limit)
        return [self._confirmation_to_dict(r) for r in items]

    def get_confirmation(self, cid: str) -> Optional[dict]:
        req = self.confirmations.get(cid)
        return self._confirmation_to_dict(req) if req else None

    def approve_confirmation(self, cid: str, admin_email: str, note: str = "") -> tuple[bool, str]:
        """تأیید درخواست و افزودن به وایت‌لیست (اگر ایمیل داشته باشد)."""
        ok, msg = self.confirmations.decide(cid, admin_email, True, note)
        if ok:
            req = self.confirmations.get(cid)
            if req and req.email and req.status == "approved":
                # خودکار به وایت‌لیست اضافه کن (نقش پیش‌فرض user)
                added, add_msg = self.add_whitelist_entry(req.email, Role.USER, admin_email)
                if added:
                    req.status = "auto_whitelisted"
                    msg += f" | {add_msg}"
        self.stats["confirmations_pending"] = self.confirmations.snapshot()["pending"]
        return ok, msg

    def reject_confirmation(self, cid: str, admin_email: str, note: str = "") -> tuple[bool, str]:
        """رد درخواست تأیید."""
        ok, msg = self.confirmations.decide(cid, admin_email, False, note)
        self.stats["confirmations_pending"] = self.confirmations.snapshot()["pending"]
        return ok, msg

    def _confirmation_to_dict(self, req: ConfirmationRequest) -> dict:
        cf = req.cf_info
        return {
            "id": req.id,
            "created_at": req.created_at,
            "created_at_fa": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(req.created_at)),
            "ip": req.ip,
            "path": req.path,
            "method": req.method,
            "reason": req.reason,
            "status_code": req.status_code,
            "email": req.email,
            "user_agent": req.user_agent,
            "cf_verified": cf.verified if cf else False,
            "cf_country": cf.country if cf else "",
            "body_preview": req.body_preview,
            "status": req.status,
            "decided_at": req.decided_at,
            "decided_by": req.decided_by,
            "decision_note": req.decision_note,
        }

    # ---------- متغیرهای محیطی درجه ۲ (فقط ادمین از پنل مخفی) ----------
    TIER2_KEYS = frozenset({
        "GOOGLE_CLIENT_ID",
        "GOOGLE_ALLOWED_DOMAINS",
        "GOOGLE_AUTHORIZED_EMAILS",
        "BLACKBIRD_OWNER_EMAIL",
        "CLOUDFLARE_ACCESS_TEAM_DOMAIN",
        "CLOUDFLARE_ACCESS_AUD",
        "CLOUDFLARE_ACCESS_ALLOWED_EMAILS",
        "CLOUDFLARE_TUNNEL_TOKEN",
        "CLOUDFLARE_TURNSTILE_SECRET",
        "ADMIN_TOKEN",
        "BLACKBIRD_USERS",
        "GITHUB_CLIENT_ID",
        "GITHUB_CLIENT_SECRET",
        "GITHUB_AUTHORIZED_LOGINS",
        "GITHUB_OWNER_LOGIN",
        "GITHUB_ALLOWED_ORGS",
        "BLACKBIRD_MODE",
        "BLACKBIRD_FEED",
        "BLACKBIRD_BROKER",
        "BLACKBIRD_SYMBOL",
        "BLACKBIRD_SYMBOLS",
        "BLACKBIRD_BALANCE",
        "BLACKBIRD_RISK_PER_TRADE",
        "BLACKBIRD_MAX_POSITION_FRACTION",
        "BLACKBIRD_MAX_TRADES_DAY",
        "BLACKBIRD_DAILY_LOSS_LIMIT",
        "BLACKBIRD_TOTAL_LOSS_LIMIT",
        "BLACKBIRD_COOLDOWN_SEC",
        "BLACKBIRD_FOREX_SPREAD_BPS",
        "BLACKBIRD_FOREX_LEVERAGE",
        "BLACKBIRD_FOREX_SWAP_LONG_BPS_PER_DAY",
        "BLACKBIRD_FOREX_SWAP_SHORT_BPS_PER_DAY",
        "BLACKBIRD_RESPECT_MARKET_SESSION",
        "BLACKBIRD_API_KEY",
        "BLACKBIRD_API_SECRET",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USER",
        "SMTP_PASS",
        "SMTP_FROM",
        "APP_ORIGIN",
        "BLACKBIRD_FRAME_ANCESTORS",
        "BLACKBIRD_PREVIEW_KEY",
        "BLACKBIRD_PREVIEW_EMAIL",
        "BLACKBIRD_QUIET",
        "BLACKBIRD_FORCE_HTTPS",
    })

    def get_tier2_env(self, actor: str) -> dict:
        """نمایش متغیرهای محیطی درجه ۲ (ماسک‌شده برای رازها)."""
        out = {}
        for key in sorted(self.TIER2_KEYS):
            val = os.environ.get(key, "")
            if key.endswith(("_KEY", "_SECRET", "_TOKEN", "_PASS", "_PASSWORD")):
                out[key] = "***" if val else ""
            else:
                out[key] = val
        return out

    def set_tier2_env(self, key: str, value: str, actor: str) -> tuple[bool, str]:
        """تنظیم متغیر محیطی درجه ۲ (فقط ادمین)."""
        if key not in self.TIER2_KEYS:
            return False, "کلید مجاز نیست"
        try:
            os.environ[key] = value
            return True, f"{key} به‌روزرسانی شد."
        except Exception as exc:
            return False, f"خطا: {exc}"

    def snapshot(self) -> dict:
        with self._lock:
            active = len(self.sessions)
        return {
            "google_enabled": self.google.enabled,
            "cloudflare_enabled": self.cloudflare.enabled,
            "cloudflare_access_enabled": self.cf_access.enabled,
            "github_enabled": self.github.enabled,
            "simple_auth_enabled": self._simple_auth_enabled(),
            "admin_token_enabled": self._admin_token_enabled(),
            "members_configured": self._members_configured(),
            "stats": dict(self.stats),
            "active_sessions": active,
            "quarantined_ips": self.ids.snapshot().get("quarantined_ips", []),
            "google": self.google.snapshot(),
            "github": self.github.snapshot(),
            "cloudflare_access": self.cf_access.snapshot(),
            "confirmations": self.confirmations.snapshot(),
        }

    def auth_snapshot(self) -> dict:
        return {
            "google_enabled": self.google.enabled,
            "github_enabled": self.github.enabled,
            "simple_auth_enabled": self._simple_auth_enabled(),
            "admin_token_enabled": self._admin_token_enabled(),
            "cloudflare_access_enabled": self.cf_access.enabled,
            "members_configured": self._members_configured(),
            "throttled": False,
        }


ACCESS: Optional[AccessControl] = None


def init_access_control() -> AccessControl:
    global ACCESS
    ACCESS = AccessControl()
    return ACCESS


def get_access_control() -> Optional[AccessControl]:
    return ACCESS