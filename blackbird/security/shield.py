"""DigitalShield — ترکیب Crypto + IDS + تشخیص نویز/پارازیت."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

from .crypto import CryptoShield
from .ids import IntrusionDetector


@dataclass
class ShieldStatus:
    healthy: bool = True
    threat_level: str = "green"   # green / yellow / red
    message: str = ""


class DigitalShield:
    """ماژول امنیت دیجیتال سازمان — مدافع در برابر نفوذ و نویز."""

    def __init__(self, cfg=None) -> None:
        self.cfg = cfg
        self.crypto = CryptoShield()
        self.ids = IntrusionDetector()
        self._noise_count = 0
        self._last_report: Optional[str] = None
        self.status = ShieldStatus()

    def inspect_request(self, ip: str, path: str, user_agent: str = "",
                        body: str = "") -> ShieldStatus:
        ev = self.ids.inspect(ip, path, user_agent, body)
        if self._noise(body):
            self._noise_count += 1
        if ev and ev.severity == "high":
            self.status = ShieldStatus(False, "red", ev.detail)
        elif ev:
            self.status = ShieldStatus(True, "yellow", ev.detail)
        else:
            self.status = ShieldStatus(True, "green", "عادی")
        return self.status

    def _noise(self, body: str) -> bool:
        if not body:
            return False
        # پارازیت/نویز: رشتهٔ طولانی بی‌معنی یا بایت‌های کنترل
        weird = sum(1 for ch in body if ord(ch) < 32 and ch not in "\n\r\t")
        return weird > 5 or len(body) > 8192

    def quarantine(self, ip: str, duration: float = 300.0) -> None:
        self.ids.quarantine(ip, duration)

    def report(self) -> str | None:
        """گزارش تهدید برای اطلاع‌رسانی به کارفرما (اگر سطح بالا باشد)."""
        if self.status.threat_level == "red":
            msg = f"🚨 تهدید امنیتی: {self.status.message}"
            if msg != self._last_report:
                self._last_report = msg
                return msg
        return None

    def snapshot(self) -> dict:
        return {
            "status": self.status.__dict__,
            "ids": self.ids.snapshot(),
            "noise_events": self._noise_count,
        }

    def health(self) -> dict:
        return {
            "healthy": self.status.healthy,
            "threat_level": self.status.threat_level,
            "quarantined": len(self.ids._quarantine),
        }