"""نوتیفیکیشن ایمیل برای carفرما."""

from __future__ import annotations

import smtplib
import time
from email.message import EmailMessage
from typing import Optional


class EmailNotifier:
    """ارسال ایمیل نوتیفیکیشن به carفرما."""

    def __init__(self, smtp_host: str = "localhost", smtp_port: int = 25,
                 from_email: str = "blackbird@org.local",
                 to_email: Optional[str] = None) -> None:
        self.smtp_host = smtp_host
        self.smtp_port = smtp_port
        self.from_email = from_email
        self.to_email = to_email
        self.sent: list[dict] = []

    def send(self, subject: str, body: str, to_email: Optional[str] = None) -> bool:
        target = to_email or self.to_email
        if not target:
            # ذخیره محلی اگر ایمیل تنظیم نشده باشد
            self.sent.append({
                "ts": time.time(), "subject": subject, "body": body,
                "to": None, "status": "queued_no_email",
            })
            return False
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = self.from_email
        msg["To"] = target
        msg.set_content(body, charset="utf-8")
        try:
            with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=10) as smtp:
                smtp.send_message(msg)
            self.sent.append({
                "ts": time.time(), "subject": subject, "body": body,
                "to": target, "status": "sent",
            })
            return True
        except Exception as exc:
            self.sent.append({
                "ts": time.time(), "subject": subject, "body": body,
                "to": target, "status": f"error: {exc!r}",
            })
            return False

    def notify_update_approved(self, update_title: str, consensus: float) -> bool:
        return self.send(
            subject=f"[BlackBird] آپدیت تایید شد: {update_title}",
            body=(
                f"آپدیت '{update_title}' با اجماع {consensus:.0%} توسط وزارت تایید شد.\n"
                "در حال اجرا در حالت Paper mode.\n"
                "نتایج به زودی اعلام می‌شود."
            ),
        )

    def notify_paper_result(self, update_title: str, result: dict) -> bool:
        return self.send(
            subject=f"[BlackBird] نتیجه Paper mode: {update_title}",
            body=(
                f"نتایج اجرا در Paper mode برای '{update_title}':\n"
                f"سود/زیان: {result.get('pnl', 0):.2f}\n"
                f"تعداد معامله: {result.get('trades', 0)}\n"
                f"نرخ برد: {result.get('win_rate', 0):.2%}"
            ),
        )

    def snapshot(self) -> dict:
        return {
            "configured": bool(self.to_email),
            "smtp": f"{self.smtp_host}:{self.smtp_port}",
            "sent_count": len(self.sent),
            "recent": self.sent[-5:],
        }