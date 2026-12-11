"""اطلاع‌رسانی — کانال تلگرام + دسته‌بندی + دو مخبر مخفی."""

from __future__ import annotations

import json
import os
import time
import urllib.request
from dataclasses import dataclass, field
from typing import List, Optional


CATEGORIES = {
    "trade": "معاملات (ورود/خروج/سود)",
    "risk": "ریسک و کنترل‌ها",
    "security": "امنیت دیجیتال",
    "health": "سلامت سیستم",
    "opportunity": "فرصت‌های سرمایه‌گذاری",
    "legal": "هشدارهای حقوقی",
}


@dataclass
class Message:
    ts: float
    category: str
    profile: str      # public / angrybird / admin
    text: str
    sent: bool = False

    def to_dict(self) -> dict:
        return {"ts": self.ts, "category": self.category,
                "profile": self.profile, "text": self.text, "sent": self.sent}


class TelegramChannel:
    """ارسال پیام به تلگرام (اگر توکن تنظیم شده باشد) + صف پیام."""

    def __init__(self, token: str | None = None, chat_id: str | None = None) -> None:
        self.token = token or os.environ.get("TELEGRAM_BOT_TOKEN", "")
        self.chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID", "")
        self.queue: List[Message] = []
        self.stats = {"sent": 0, "queued": 0, "failed": 0}

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def send(self, text: str, category: str = "health", profile: str = "admin") -> Message:
        msg = Message(time.time(), category, profile, text)
        if self.enabled:
            try:
                url = f"https://api.telegram.org/bot{self.token}/sendMessage"
                data = json.dumps({"chat_id": self.chat_id, "text": text}).encode("utf-8")
                req = urllib.request.Request(url, data=data,
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=8)
                msg.sent = True
                self.stats["sent"] += 1
            except Exception:
                self.stats["failed"] += 1
        else:
            self.queue.append(msg)
            self.stats["queued"] += 1
        return msg

    def test(self) -> dict:
        if not self.enabled:
            return {"ok": False, "reason": "توکن/چت تلگرام تنظیم نشده (TELEGRAM_BOT_TOKEN)"}
        msg = self.send("✅ تست اتصال BlackBird", "health")
        return {"ok": msg.sent, "reason": "ارسال شد" if msg.sent else "خطا در ارسال"}

    def snapshot(self) -> dict:
        return {
            "enabled": self.enabled,
            "stats": dict(self.stats),
            "categories": CATEGORIES,
            "queue_size": len(self.queue),
        }


class HiddenInformants:
    """دو مخبر مخفی با پیام‌های متفاوت برای دو پروفایل."""

    PROFILES = {
        "public": "گزارش عمومی (بدون جزئیات حساس)",
        "angrybird": "گزارش محرمانهٔ معاملاتی",
    }

    def __init__(self, channel: TelegramChannel) -> None:
        self.channel = channel

    def dispatch(self, event: dict) -> List[Message]:
        out: List[Message] = []
        cat = event.get("category", "health")
        # مخبر عمومی: فقط خلاصهٔ ایمن
        public_text = f"[عمومی] {CATEGORIES.get(cat, cat)}: {event.get('summary', 'به‌روزرسانی')}"
        out.append(self.channel.send(public_text, cat, "public"))
        # مخبر مخفی: جزئیات کامل
        secret_text = f"[محرمانه] {json.dumps(event, ensure_ascii=False)}"
        out.append(self.channel.send(secret_text, cat, "angrybird"))
        return out

    def snapshot(self) -> dict:
        return {"profiles": self.PROFILES}


from .media import MediaMonitor, NewsSource, NewsItem  # noqa: E402
from .email import EmailNotifier  # noqa: E402

__all__ = [
    "Message",
    "TelegramChannel",
    "HiddenInformants",
    "CATEGORIES",
    "MediaMonitor",
    "NewsSource",
    "NewsItem",
    "EmailNotifier",
]