"""مشاور حقوقی — رصد انطباق سازمان با قوانین بین‌الملل.

کارفرما در ایران است؛ بنابراین این ماژول محدودیت‌های مرتبط با فارکس/رمزارز
و تحریم‌ها را رصد می‌کند و در صورت مشاهدهٔ تعارض، هشدار می‌دهد.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import List


@dataclass
class LegalAlert:
    ts: float
    topic: str          # forex / sanctions / kyc / tax / jurisdiction
    severity: str       # info / warning / critical
    message: str
    advice: str

    def to_dict(self) -> dict:
        return {"ts": self.ts, "topic": self.topic, "severity": self.severity,
                "message": self.message, "advice": self.advice}


class LegalAdvisor:
    """رصد قوانین + صدور هشدار تعارض + توصیهٔ انطباق."""

    # پایگاه دانش اولیه (قابل توسعه)
    RULES = [
        {"topic": "forex", "severity": "warning",
         "message": "معاملات فارکس برای کاربران ایرانی مشمول محدودیت‌های ارزی/قانونی است.",
         "advice": "پیش از ورود به فارکس، با وکیل متخصص تثبیت وضعیت حقوقی کنید."},
        {"topic": "sanctions", "severity": "critical",
         "message": "خطر تحریم: تعامل با صرافی‌های خارجی ممکن است مشمول تحریم باشد.",
         "advice": "از صرافی‌های بدون محدودیت جغرافیایی استفاده کنید و ریسک مسدودی دارایی را بپذیرید."},
        {"topic": "kyc", "severity": "info",
         "message": "صرافی‌های معتبر KYC اجباری دارند؛ هویت ایرانی ممکن است محدود شود.",
         "advice": "گزینه‌های بدون KYC را بررسی کنید اما ریسک امنیتی را در نظر بگیرید."},
        {"topic": "tax", "severity": "info",
         "message": "سود حاصل از معاملات رمزارز در ایران مشمول مالیات نیست اما قابل تغییر است.",
         "advice": "اسناد معاملات را برای اثبات منشأ دارایی نگه دارید."},
    ]

    def __init__(self, jurisdiction: str = "IR") -> None:
        self.jurisdiction = jurisdiction
        self.alerts: List[LegalAlert] = []
        self.acknowledged: set[str] = set()

    def scan(self, action: str = "") -> List[LegalAlert]:
        """رصد قوانین مرتبط با یک اقدام یا کل سازمان."""
        out: List[LegalAlert] = []
        for rule in self.RULES:
            key = f"{rule['topic']}:{rule['severity']}"
            if key in self.acknowledged:
                continue
            alert = LegalAlert(time.time(), rule["topic"], rule["severity"],
                               rule["message"], rule["advice"])
            self.alerts.append(alert)
            out.append(alert)
        return out

    def check_action(self, action: str) -> LegalAlert | None:
        """بررسی انطباق یک اقدام خاص (مثلاً ورود به فارکس)."""
        a = action.lower()
        if "forex" in a or "فارکس" in action:
            return LegalAlert(time.time(), "forex", "critical",
                              "ورود به فارکس برای کاربر ایرانی ریسک حقوقی بالا دارد.",
                              "قبل از هر معاملهٔ فارکس، مشاوره حقوقی بگیرید و محدوده را کتباً روشن کنید.")
        return None

    def acknowledge(self, topic: str) -> None:
        self.acknowledged.add(topic)

    def snapshot(self) -> dict:
        return {
            "jurisdiction": self.jurisdiction,
            "active_alerts": [a.to_dict() for a in self.alerts],
            "acknowledged": list(self.acknowledged),
        }