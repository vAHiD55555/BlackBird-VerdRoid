"""Cloudflare — لایهٔ امنیت ابری.

سه نقش:
  1. استخراج IP واقعی از هدرهای Cloudflare (CF-Connecting-IP) وقتی درخواست
     از پشت پراکسی Cloudflare می‌آید.
  2. اعتماد به هدرهای Cloudflare فقط وقتی درخواست واقعاً از IPهای Cloudflare
     رسیده باشد (جلوگیری از جعل هدر).
  3. تأیید توکن Turnstile (کپچای Cloudflare) — اختیاری، با فراخوانی API.

بدون وابستگی خارجی؛ فقط standard library.
"""

from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field


# محدودهٔ IPهای شناخته‌شدهٔ Cloudflare (IPv4) — برای اعتماد به هدرها
# در عمل باید از لیست رسمی https://www.cloudflare.com/ips-v4 استفاده شود.
CLOUDFLARE_IPS: set[str] = {
    "173.245.48.0/20",
    "103.21.244.0/22",
    "103.22.200.0/22",
    "103.31.4.0/22",
    "141.101.64.0/18",
    "108.162.192.0/18",
    "190.93.240.0/20",
    "188.114.96.0/20",
    "197.234.240.0/22",
    "198.41.128.0/17",
    "162.158.0.0/15",
    "104.16.0.0/13",
    "104.24.0.0/14",
    "172.64.0.0/13",
    "131.0.72.0/22",
}


def _ip_in_cidr(ip: str, cidr: str) -> bool:
    """بررسی اینکه آیا IP در محدودهٔ CIDR است (IPv4)."""
    try:
        import ipaddress
        return ipaddress.ip_address(ip) in ipaddress.ip_network(cidr, strict=False)
    except Exception:
        return False


def is_cloudflare_ip(ip: str) -> bool:
    """آیا IP مبدأ واقعاً از Cloudflare است؟"""
    return any(_ip_in_cidr(ip, c) for c in CLOUDFLARE_IPS)


@dataclass
class CloudflareInfo:
    real_ip: str = ""
    country: str = ""
    ray: str = ""
    verified: bool = False        # آیا هدرها معتبرند (از IP واقعی Cloudflare)
    reason: str = ""

    def to_dict(self) -> dict:
        return {
            "real_ip": self.real_ip,
            "country": self.country,
            "ray": self.ray,
            "verified": self.verified,
            "reason": self.reason,
        }


@dataclass
class TurnstileResult:
    success: bool = False
    error: str = ""
    ts: float = 0.0

    def to_dict(self) -> dict:
        return {"success": self.success, "error": self.error, "ts": self.ts}


class CloudflareShield:
    """ترکیب هدرهای Cloudflare + تأیید Turnstile."""

    TURNSTILE_VERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"

    def __init__(self, secret_key: str | None = None) -> None:
        self.secret_key = secret_key or os.environ.get("CLOUDFLARE_TURNSTILE_SECRET", "")
        self.enabled = bool(self.secret_key)
        self.stats = {"seen": 0, "verified_by_ip": 0, "turnstile_ok": 0, "turnstile_fail": 0}

    def extract(self, remote_addr: str, headers: dict) -> CloudflareInfo:
        """استخراج اطلاعات Cloudflare از هدرها.

        فقط وقتی به هدرهای CF اعتماد می‌کنیم که درخواست واقعاً از یک IP
        متعلق به Cloudflare آمده باشد؛ در غیر این صورت هدرها جعلی‌اند.
        """
        self.stats["seen"] += 1
        info = CloudflareInfo(real_ip=remote_addr)

        if not is_cloudflare_ip(remote_addr):
            info.reason = "مبدأ Cloudflare نیست؛ هدرها نادیده گرفته شدند"
            return info

        info.verified = True
        self.stats["verified_by_ip"] += 1
        info.real_ip = headers.get("CF-Connecting-IP", remote_addr)
        info.country = headers.get("CF-IPCountry", "")
        info.ray = headers.get("CF-Ray", "")
        info.reason = "هدرهای Cloudflare معتبر"
        return info

    def verify_turnstile(self, token: str, remote_ip: str = "") -> TurnstileResult:
        """تأیید توکن Turnstile نزد Cloudflare."""
        if not self.enabled:
            return TurnstileResult(success=False, error="Turnstile پیکربندی نشده")

        data = urllib.parse.urlencode({
            "secret": self.secret_key,
            "response": token,
            "remoteip": remote_ip,
        }).encode("utf-8")
        try:
            req = urllib.request.Request(self.TURNSTILE_VERIFY, data=data)
            with urllib.request.urlopen(req, timeout=5) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            ok = bool(payload.get("success"))
            self.stats["turnstile_ok" if ok else "turnstile_fail"] += 1
            return TurnstileResult(success=ok, error="", ts=time.time())
        except Exception as exc:
            self.stats["turnstile_fail"] += 1
            return TurnstileResult(success=False, error=repr(exc), ts=time.time())

    def snapshot(self) -> dict:
        return {
            "enabled": self.enabled,
            "stats": dict(self.stats),
            "cloudflare_ips_count": len(CLOUDFLARE_IPS),
        }