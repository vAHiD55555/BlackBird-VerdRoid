"""Google OAuth2 / OpenID Connect — احراز هویت واقعی با حساب گوگل.

توکن ID صادرشده توسط Google (JWT) *کاملاً* تأیید می‌شود؛ فقط standard library:

  1. دریافت کلیدهای عمومی Google از https://www.googleapis.com/oauth2/v3/certs
  2. بررسی امضای RSASSA-PKCS1-v1_5 (SHA-256) با پیاده‌سازی خالص پایتون
  3. بررسی ادعاها: alg، iss، aud، azp، exp، iat، email_verified

اصل امنیتی: در هیچ حالتی (نبود کتابخانه، خطای شبکه، کلید ناشناخته) امضا
«رد نمی‌شود» — بلکه احراز هویت **fail-closed** شکست می‌خورد.

متغیرهای محیطی:
  GOOGLE_CLIENT_ID        — الزامی برای فعال‌شدن ورود (OAuth Web Client ID)
  GOOGLE_ALLOWED_DOMAINS  — دامنه‌های سازمانی مجاز، جداشده با کاما
  GOOGLE_AUTHORIZED_EMAILS— ایمیل‌های مجاز با نقش: a@x:admin,b@x:user
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.request
from dataclasses import dataclass, field

GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = frozenset({"https://accounts.google.com", "accounts.google.com"})
CLOCK_SKEW_SEC = 300
JWKS_TTL_SEC = 3600
JWKS_STALE_MAX_SEC = 86_400

# DER prefix برای DigestInfo( SHA-256 ) در EMSA-PKCS1-v1_5
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


def _b64url_decode(seg: str) -> bytes:
    pad = "=" * (-len(seg) % 4)
    return base64.urlsafe_b64decode(seg + pad)


def _b64url_decode_json(seg: str) -> dict:
    data = json.loads(_b64url_decode(seg).decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("JWT segment is not an object")
    return data


def _rsa_pkcs1_v15_sha256_verify(n: int, e: int, signature: bytes, message: bytes) -> bool:
    """تأیید امضای RSA (RS256) بدون وابستگی خارجی.

    رمزگشایی عمومی: s^e mod n و مقایسه با EMSA-PKCS1-v1_5.
    """
    if n <= 0 or e <= 0:
        return False
    k = (n.bit_length() + 7) // 8
    if len(signature) != k:
        return False
    s = int.from_bytes(signature, "big")
    if s >= n:
        return False
    digest_info = _SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(message).digest()
    if k < len(digest_info) + 11:
        return False
    expected = b"\x00\x01" + b"\xff" * (k - len(digest_info) - 3) + b"\x00" + digest_info
    decoded = pow(s, e, n).to_bytes(k, "big")
    return hmac.compare_digest(decoded, expected)


@dataclass
class GoogleUser:
    email: str = ""
    name: str = ""
    picture: str = ""
    sub: str = ""
    verified_email: bool = False
    hosted_domain: str = ""

    def to_dict(self) -> dict:
        return {
            "email": self.email,
            "name": self.name,
            "picture": self.picture,
            "sub": self.sub,
            "verified_email": self.verified_email,
            "hosted_domain": self.hosted_domain,
        }


@dataclass
class GoogleAuthResult:
    ok: bool = False
    user: GoogleUser | None = None
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "user": self.user.to_dict() if self.user else None,
            "error": self.error,
        }


class GoogleAuth:
    """تأیید توکن ID گوگل — fail-closed."""

    def __init__(self, client_id: str | None = None) -> None:
        self.client_id = (client_id or os.environ.get("GOOGLE_CLIENT_ID", "")).strip()
        self.enabled = bool(self.client_id)
        self._jwks: dict = {"keys": []}
        self._jwks_ts = 0.0
        self._jwks_fetch_failed = False
        # قفل ساده برای جلوگیری از هجوم هم‌زمان به endpoint کلیدها
        import threading

        self._lock = threading.Lock()
        self.stats = {"verified": 0, "failed": 0, "jwks_refresh": 0}

    # ---------- کلیدهای عمومی ----------
    def _fetch_jwks(self) -> dict:
        with self._lock:
            now = time.time()
            fresh = self._jwks.get("keys") and (now - self._jwks_ts) < JWKS_TTL_SEC
            if fresh:
                return self._jwks
            stale_ok = self._jwks.get("keys") and (now - self._jwks_ts) < JWKS_STALE_MAX_SEC
            try:
                req = urllib.request.Request(
                    GOOGLE_JWKS_URL,
                    headers={"User-Agent": "BlackBird/3.1", "Accept": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    payload = json.loads(resp.read(512 * 1024).decode("utf-8"))
                keys = payload.get("keys")
                if not isinstance(keys, list) or not keys:
                    raise ValueError("empty jwks")
                self._jwks = {"keys": keys}
                self._jwks_ts = now
                self._jwks_fetch_failed = False
                self.stats["jwks_refresh"] += 1
                return self._jwks
            except Exception:
                self._jwks_fetch_failed = True
                # فقط از کشِ معتبر و نه‌چندان قدیمی استفاده می‌کنیم
                if stale_ok:
                    return self._jwks
                return {"keys": []}

    def _key_for(self, kid: str) -> dict | None:
        jwks = self._fetch_jwks()
        for key in jwks.get("keys", []):
            if key.get("kid") == kid and key.get("kty") == "RSA":
                return key
        # ممکن است چرخش کلید رخ داده باشد: یک‌بار دیگر تازه‌سازی کن
        self._jwks_ts = 0.0
        for key in self._fetch_jwks().get("keys", []):
            if key.get("kid") == kid and key.get("kty") == "RSA":
                return key
        return None

    # ---------- تأیید توکن ----------
    def verify_token(self, id_token: str) -> GoogleAuthResult:
        if not self.enabled:
            return GoogleAuthResult(ok=False, error="Google Auth پیکربندی نشده است (GOOGLE_CLIENT_ID)")

        try:
            parts = id_token.split(".")
            if len(parts) != 3:
                raise ValueError("segments")
            header_b64, payload_b64, sig_b64 = parts
            header = _b64url_decode_json(header_b64)
            payload = _b64url_decode_json(payload_b64)
            signature = _b64url_decode(sig_b64)
        except Exception:
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="توکن نامعتبر (ساختار)")

        # ۱) الگوریتم — هیچ الگوریتم دیگری پذیرفته نمی‌شود (جلوگیری از none/HS256)
        if header.get("alg") != "RS256":
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="الگوریتم امضا پشتیبانی نمی‌شود")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="کلید امضا مشخص نیست")

        # ۲) امضا — اجباری
        key = self._key_for(kid)
        if key is None:
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="کلید عمومی گوگل در دسترس نیست")
        try:
            n = int.from_bytes(_b64url_decode(key["n"]), "big")
            e = int.from_bytes(_b64url_decode(key["e"]), "big")
        except Exception:
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="کلید عمومی نامعتبر")
        signed = f"{header_b64}.{payload_b64}".encode("utf-8")
        if not _rsa_pkcs1_v15_sha256_verify(n, e, signature, signed):
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="امضای توکن نامعتبر است")

        # ۳) ادعاها
        now = time.time()
        if payload.get("iss") not in GOOGLE_ISSUERS:
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="صادرکننده توکن نامعتبر است")
        aud = payload.get("aud")
        if isinstance(aud, list):
            aud_ok = self.client_id in aud
        else:
            aud_ok = aud == self.client_id
        if not aud_ok:
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="مخاطب توکن (aud) با این برنامه نمی‌خواند")
        azp = payload.get("azp")
        if azp and azp != self.client_id:
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="مجوز صادرکننده (azp) نامعتبر است")
        exp = payload.get("exp")
        iat = payload.get("iat")
        if not isinstance(exp, (int, float)) or exp + CLOCK_SKEW_SEC < now:
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="توکن منقضی شده است")
        if iat is not None and (not isinstance(iat, (int, float)) or iat - CLOCK_SKEW_SEC > now):
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="زمان صدور توکن نامعتبر است")
        email = payload.get("email")
        if not isinstance(email, str) or "@" not in email:
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="ایمیل در توکن موجود نیست")
        if payload.get("email_verified") is not True:
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="ایمیل گوگل تأیید نشده است")
        sub = payload.get("sub")
        if not isinstance(sub, str) or not sub:
            self.stats["failed"] += 1
            return GoogleAuthResult(ok=False, error="شناسه کاربر (sub) موجود نیست")

        user = GoogleUser(
            email=email.strip().lower(),
            name=str(payload.get("name") or email.split("@")[0]),
            picture=str(payload.get("picture") or ""),
            sub=sub,
            verified_email=True,
            hosted_domain=str(payload.get("hd") or ""),
        )
        self.stats["verified"] += 1
        return GoogleAuthResult(ok=True, user=user)

    def snapshot(self) -> dict:
        return {
            "enabled": self.enabled,
            "jwks_cached": bool(self._jwks.get("keys")),
            "jwks_fetch_failed": self._jwks_fetch_failed,
            "stats": dict(self.stats),
        }
