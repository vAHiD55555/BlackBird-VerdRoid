"""سپر دیجیتال — لایهٔ امنیت سازمان.

شامل سه بخش:
  - CryptoShield: امضا/رمزنگاری/اثر انگشت پیام‌ها (HMAC-SHA256 + XOR-cipher).
  - IntrusionDetector: تشخیص الگوهای نفوذ + نرخ‌محدودی + قرنطینه.
  - DigitalShield: ترکیب هر دو + تشخیص نویز/پارازیت + گزارش سلامت.
"""

from __future__ import annotations

from .crypto import CryptoShield
from .ids import IntrusionDetector, SecurityEvent
from .shield import DigitalShield, ShieldStatus
from .cloudflare import CloudflareShield, CloudflareInfo, TurnstileResult, is_cloudflare_ip
from .cloudflare_access import CloudflareAccessAuth, CloudflareAccessResult
from .google_auth import GoogleAuth, GoogleAuthResult, GoogleUser

__all__ = [
    "CryptoShield",
    "IntrusionDetector",
    "SecurityEvent",
    "DigitalShield",
    "ShieldStatus",
    "CloudflareShield",
    "CloudflareInfo",
    "TurnstileResult",
    "is_cloudflare_ip",
    "CloudflareAccessAuth",
    "CloudflareAccessResult",
    "GoogleAuth",
    "GoogleAuthResult",
    "GoogleUser",
]