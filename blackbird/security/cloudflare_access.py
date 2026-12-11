"""Cloudflare Access (Zero Trust) — تأیید JWT در لبه، fail-closed.

وقتی داشبورد پشت Cloudflare Access قرار می‌گیرد، کلودفلر پس از احراز هویت
هدر `Cf-Access-Jwt-Assertion` را به مبدأ می‌فرستد. این ماژول آن JWT را
دقیقاً مثل توکن گوگل تأیید می‌کند (فقط standard library):

  1. کلید عمومی از https://{team}.cloudflareaccess.com/cdn-cgi/access/certs
  2. امضای RS256
  3. ادعاها: iss = دامنهٔ تیم، aud = اپلیکیشن Access، exp/nbf، email

هدر ایمیلِ ساده (`Cf-Access-Authenticated-User-Email`) به‌تنهایی هرگز
مبنای ورود نیست؛ بدون JWT معتبر، ورود انجام نمی‌شود.

متغیرهای محیطی (فقط روی سرور):
  CLOUDFLARE_ACCESS_TEAM_DOMAIN — زیردامنهٔ تیم (بدون پسوند هم پذیرفته می‌شود)
  CLOUDFLARE_ACCESS_AUD         — Audience اپلیکیشن Access
  CLOUDFLARE_ACCESS_CERTS_URL   — اختیاری؛ جایگزین آدرس certs (برای تست/پیشرفته)
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from dataclasses import dataclass

from .google_auth import _b64url_decode, _b64url_decode_json, _rsa_pkcs1_v15_sha256_verify

CERTS_TTL_SEC = 3600
CERTS_STALE_MAX_SEC = 86_400
CLOCK_SKEW_SEC = 300


@dataclass
class CloudflareAccessResult:
    ok: bool = False
    email: str = ""
    name: str = ""
    sub: str = ""
    error: str = ""

    def to_dict(self) -> dict:
        return {"ok": self.ok, "email": self.email, "name": self.name,
                "sub": self.sub, "error": self.error}


def _normalize_team_domain(raw: str) -> str:
    team = (raw or "").strip().lower()
    team = team.removeprefix("https://").removesuffix("/")
    team = team.removesuffix(".cloudflareaccess.com")
    return team


class CloudflareAccessAuth:
    """تأیید توکن Cloudflare Access — fail-closed."""

    def __init__(self, team_domain: str | None = None, aud: str | None = None,
                 certs_url: str | None = None) -> None:
        self.team_domain = _normalize_team_domain(
            team_domain or os.environ.get("CLOUDFLARE_ACCESS_TEAM_DOMAIN", ""))
        self.aud = (aud or os.environ.get("CLOUDFLARE_ACCESS_AUD", "")).strip()
        default_certs = (f"https://{self.team_domain}.cloudflareaccess.com"
                         "/cdn-cgi/access/certs") if self.team_domain else ""
        self.certs_url = (certs_url or os.environ.get("CLOUDFLARE_ACCESS_CERTS_URL", "")
                          or default_certs).strip()
        self.enabled = bool(self.team_domain and self.aud and self.certs_url)
        self._jwks: dict = {"keys": []}
        self._jwks_ts = 0.0
        self._jwks_fetch_failed = False
        self._lock = threading.Lock()
        self.stats = {"verified": 0, "failed": 0, "jwks_refresh": 0}

    @property
    def issuer(self) -> str:
        return f"https://{self.team_domain}.cloudflareaccess.com" if self.team_domain else ""

    def _fetch_jwks(self) -> dict:
        with self._lock:
            now = time.time()
            fresh = self._jwks.get("keys") and (now - self._jwks_ts) < CERTS_TTL_SEC
            if fresh:
                return self._jwks
            stale_ok = self._jwks.get("keys") and (now - self._jwks_ts) < CERTS_STALE_MAX_SEC
            try:
                req = urllib.request.Request(
                    self.certs_url,
                    headers={"User-Agent": "BlackBird/3.4", "Accept": "application/json"})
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
                if stale_ok:
                    return self._jwks
                return {"keys": []}

    def _key_for(self, kid: str) -> dict | None:
        for key in self._fetch_jwks().get("keys", []):
            if key.get("kid") == kid and key.get("kty") == "RSA":
                return key
        self._jwks_ts = 0.0
        for key in self._fetch_jwks().get("keys", []):
            if key.get("kid") == kid and key.get("kty") == "RSA":
                return key
        return None

    def verify_token(self, token: str) -> CloudflareAccessResult:
        if not self.enabled:
            self.stats["failed"] += 1
            return CloudflareAccessResult(
                ok=False, error="Cloudflare Access پیکربندی نشده است "
                                "(CLOUDFLARE_ACCESS_TEAM_DOMAIN / CLOUDFLARE_ACCESS_AUD)")
        try:
            parts = (token or "").split(".")
            if len(parts) != 3:
                raise ValueError("segments")
            header_b64, payload_b64, sig_b64 = parts
            header = _b64url_decode_json(header_b64)
            payload = _b64url_decode_json(payload_b64)
            signature = _b64url_decode(sig_b64)
        except Exception:
            self.stats["failed"] += 1
            return CloudflareAccessResult(ok=False, error="توکن نامعتبر (ساختار)")

        if header.get("alg") != "RS256":
            self.stats["failed"] += 1
            return CloudflareAccessResult(ok=False, error="الگوریتم امضا پشتیبانی نمی‌شود")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            self.stats["failed"] += 1
            return CloudflareAccessResult(ok=False, error="کلید امضا مشخص نیست")
        key = self._key_for(kid)
        if key is None:
            self.stats["failed"] += 1
            return CloudflareAccessResult(ok=False, error="کلید عمومی Access در دسترس نیست")
        try:
            n = int.from_bytes(_b64url_decode(key["n"]), "big")
            e = int.from_bytes(_b64url_decode(key["e"]), "big")
        except Exception:
            self.stats["failed"] += 1
            return CloudflareAccessResult(ok=False, error="کلید عمومی نامعتبر")
        signed = f"{header_b64}.{payload_b64}".encode("utf-8")
        if not _rsa_pkcs1_v15_sha256_verify(n, e, signature, signed):
            self.stats["failed"] += 1
            return CloudflareAccessResult(ok=False, error="امضای توکن نامعتبر است")

        now = time.time()
        if payload.get("iss") != self.issuer:
            self.stats["failed"] += 1
            return CloudflareAccessResult(ok=False, error="صادرکننده توکن نامعتبر است")
        aud = payload.get("aud")
        aud_ok = self.aud in aud if isinstance(aud, list) else aud == self.aud
        if not aud_ok:
            self.stats["failed"] += 1
            return CloudflareAccessResult(ok=False, error="مخاطب توکن (aud) با این برنامه نمی‌خواند")
        exp = payload.get("exp")
        if not isinstance(exp, (int, float)) or exp + CLOCK_SKEW_SEC < now:
            self.stats["failed"] += 1
            return CloudflareAccessResult(ok=False, error="توکن منقضی شده است")
        nbf = payload.get("nbf")
        if nbf is not None and (not isinstance(nbf, (int, float)) or nbf - CLOCK_SKEW_SEC > now):
            self.stats["failed"] += 1
            return CloudflareAccessResult(ok=False, error="توکن هنوز معتبر نیست")
        email = payload.get("email")
        if not isinstance(email, str) or "@" not in email:
            self.stats["failed"] += 1
            return CloudflareAccessResult(ok=False, error="ایمیل در توکن موجود نیست")

        self.stats["verified"] += 1
        email = email.strip().lower()
        return CloudflareAccessResult(
            ok=True, email=email,
            name=str(payload.get("name") or email.split("@")[0]),
            sub=str(payload.get("sub") or email))

    def snapshot(self) -> dict:
        return {
            "enabled": self.enabled,
            "team_configured": bool(self.team_domain),
            "aud_configured": bool(self.aud),
            "jwks_cached": bool(self._jwks.get("keys")),
            "jwks_fetch_failed": self._jwks_fetch_failed,
            "stats": dict(self.stats),
        }
