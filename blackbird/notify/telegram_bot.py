"""بات تلگرامی BlackBird — مدیریت موارد غیرحساس.

فقط دستورهای غیرحساس (وضعیت، خلاصه، تست اتصال) را پاسخ می‌دهد.
هرگونه تغییر در تنظیمات حساس از طریق بات انجام نمی‌شود؛
تغییرات پنل باید از طریق لایه ConfigGuard (بررسی تاثیر) عبور کنند.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from typing import Optional

from ..live.config import LiveConfig
from ..governance.config_guard import ConfigGuard, ChangeImpact


class TelegramBot:
    """بات تلگرا برای پایش و مدیریت غیرحساس.

    - /start, /help: راهنمای محدود (فقط خواندنی)
    /status: وضعیت عمومی سیستم (بدون راز)
    /ping: تست اتصال
    /config: نمایش تنظیمات عمومی (بدون کلیدها)
    /guard: نمایش درخواست‌های در انتظار بررسی تاثیر (ConfigGuard)

    هیچ دستور تغییر-config یا اجرا از طریق بات مجاز نیست.
    تغییرات پنل باید از طریق لایه ConfigGuard (بررسی تاثیر) عبور کنند.
    """

    def __init__(self, token: Optional[str] = None,
                 config_guard: Optional[ConfigGuard] = None) -> None:
        self.token = token or os.environ.get("TELEGRAM_BOT_TOKEN", "")
        self.offset = 0
        self.enabled = bool(self.token)
        self.stats = {"updates": 0, "commands": 0, "errors": 0}
        self.config_guard = config_guard

    @property
    def base_url(self) -> str:
        return f"https://api.telegram.org/bot{self.token}"

    # ---------- ارسال پیام ----------
    def send(self, chat_id: int | str, text: str,
             parse_mode: str = "Markdown") -> bool:
        if not self.enabled:
            return False
        try:
            url = f"{self.base_url}/sendMessage"
            data = json.dumps({
                "chat_id": chat_id,
                "text": text,
                "parse_mode": parse_mode,
                "disable_web_page_preview": True,
            }).encode("utf-8")
            req = urllib.request.Request(url, data=data,
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10)
            return True
        except Exception:
            self.stats["errors"] += 1
            return False

    # ---------- دریافت آپدیت ----------
    def poll(self, timeout: int = 5) -> list[dict]:
        if not self.enabled:
            return []
        try:
            url = (f"{self.base_url}/getUpdates"
                   f"?offset={self.offset + 1}&limit=10&timeout={timeout}")
            with urllib.request.urlopen(url, timeout=timeout + 2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            updates = data.get("result", [])
            for u in updates:
                self.offset = max(self.offset, u["update_id"])
            self.stats["updates"] += len(updates)
            return updates
        except Exception:
            self.stats["errors"] += 1
            return []

    # ---------- پردازش دستور ----------
    def handle_update(self, update: dict,
                      cfg: LiveConfig,
                      notify_channel) -> Optional[str]:
        """یک آپدیت را پردازش می‌کند. پاسخ متنی برمی‌گرداند (یا None)."""
        message = update.get("message") or update.get("edited_message")
        if not message:
            return None
        text = str(message.get("text", "")).strip()
        chat_id = message.get("chat", {}).get("id")
        if not text or not chat_id:
            return None

        cmd = text.split()[0].lower() if text.split() else ""
        args = text.split()[1:] if len(text.split()) > 1 else []

        self.stats["commands"] += 1

        # فقط دستورات خواندنی مجاز است
        if cmd in ("/start", "/help"):
            return self._help_text()
        if cmd == "/status":
            return self._status_text(cfg)
        if cmd == "/ping":
            return "✅ بات تلگرام BlackBird فعال است."
        if cmd == "/config":
            return self._config_text(cfg)
        if cmd == "/notify":
            return self._notify_text(notify_channel)
        if cmd == "/guard":
            return self._guard_text()
        if cmd == "/lawyer":
            return self._lawyer_text(lawyer)

        return ("❌ دستور ناشناس. فقط دستورات خواندنی مجازند:\n"
                "/start, /help, /status, /ping, /config, /notify, /guard, /lawyer")

    # ---------- متون پاسخ ----------
    def _help_text(self) -> str:
        return (
            "🤖 **بات تلگرام BlackBird**\n\n"
            "فقط دستورات خواندنی (non-sensitive) پشتیبانی می‌کند:\n"
            "• `/status` — وضعیت عمومی سیستم (بدون راز)\n"
            "• `/config` — نمایش تنظیمات عمومی (بدون کلیدها)\n"
            "• `/ping` — تست اتصال بات\n"
            "• `/notify` — وضعیت کانال اطلاع‌رسانی\n\n"
            "⚠️ هیچ تغییر در تنظیمات حساس از طریق بات مجاز نیست.\n"
            "تغییرات پنل باید از طریق لایه ConfigGuard (بررسی تاثیر) عبور کنند."
        )

    def _status_text(self, cfg: LiveConfig) -> str:
        redacted = cfg.redacted()
        lines = [
            "📊 **وضعیت BlackBird**",
            f"• حالت: `{redacted['mode']}`",
            f"• نماد: `{redacted['symbol']}`",
            f"• سرمایه: `{redacted['balance']:,.0f}`",
            f"• ریسک معامله: `{redacted['risk_per_trade']*100:.2f}%`",
            f"• حد ضرر روزانه: `{redacted['daily_loss_limit']*100:.2f}%`",
            f"• فید: `{redacted['feed']}` | بروکر: `{redacted['broker']}`",
            f"• پلاگین‌ها: {'فعال' if redacted['plugins_enabled'] else 'غیرفعال'}",
            f"• کلیدها تنظیم شده: {'بله' if redacted['has_keys'] else 'خیر'}",
        ]
        return "\n".join(lines)

    def _config_text(self, cfg: LiveConfig) -> str:
        redacted = cfg.redacted()
        return (
            "⚙️ **تنظیمات عمومی (بدون راز)**\n"
            + "\n".join(f"• `{k}`: `{v}`" for k, v in redacted.items())
        )

    def _notify_text(self, channel) -> str:
        snap = channel.snapshot()
        return (
            "📢 **وضعیت اطلاع‌رسانی**\n"
            f"• فعال: {'بله' if snap['enabled'] else 'خیر'}\n"
            f"• ارسال شده: {snap['stats']['sent']}\n"
            f"• در صف: {snap['stats']['queued']}\n"
            f"• خطا: {snap['stats']['failed']}"
        )

    def _guard_text(self) -> str:
        """نمایش درخواست‌های در انتظار بررسی تاثیر ConfigGuard."""
        if not self.config_guard:
            return "⚠️ لایه ConfigGuard به بات متصل نشده است."
        snap = self.config_guard.snapshot()
        lines = [
            "🛡️ **پنل Guardian — درخواست‌های تغییر متغیر**",
            f"• کل درخواست‌ها: {snap['total_requests']}",
            f"• در انتظار تایید: {snap['pending']}",
            f"• تایید شده: {snap['approved']}",
            f"• رد شده: {snap['rejected']}",
            f"• نادیده گرفته شده: {snap['ignored']}",
        ]
        last = snap.get("last_decision")
        if last:
            impact = last.get("impacts", [{}])[0] if last.get("impacts") else {}
            lines.append("")
            lines.append("📋 آخرین درخواست:")
            lines.append(f"• کلید: `{last.get('key','')}`")
            lines.append(f"• مقدار جدید: `{last.get('new_value','')}`")
            lines.append(f"• سطح خطر: `{impact.get('risk_level','')}`")
            lines.append(f"• تایید شده: {'بله' if last.get('approved') else 'خیر'}")
            lines.append(f"• نادیده گرفته شده: {'بله' if last.get('ignored') else 'خیر'}")
            if last.get("questions"):
                lines.append("❓ پرسش‌ها:")
                for q in last["questions"][:3]:
                    lines.append(f"  - {q}")
            if last.get("proposals"):
                lines.append("💡 پیشنهادهای جایگزین:")
                for p in last["proposals"][:3]:
                    lines.append(f"  - {p}")
        return "\n".join(lines)

    def _lawyer_text(self, lawyer) -> str:
        """نمایش گزارش‌های وکیل‌مدافع نان‌دارک."""
        if not lawyer:
            return "⚠️ وکیل‌مدافع نان‌دارک به بات متصل نشده است."
        snap = lawyer.snapshot()
        lines = [
            "⚖️ **گزارشات وکیل‌مدافع نان‌دارک**",
            f"• کل گزارش‌ها: {snap['total_reports']}",
            f"• تلگرام فعال: {'بله' if snap['telegram_enabled'] else 'خیر'}",
        ]
        recent = snap.get("recent", [])
        if recent:
            lines.append("")
            lines.append("📋 آخرین گزارش‌ها:")
            for r in recent[-5:]:
                lines.append(f"  • `{r.get('report_id','')}` | `{r.get('report_type','')}` | `{r.get('symbol','')}` | "
                             f"${r.get('pnl_usd',0):,.2f} | {r.get('decision','')} | {r.get('lawyer_verdict','')}")
        return "\n".join(lines)

    def snapshot(self) -> dict:
        return {
            "enabled": self.enabled,
            "stats": dict(self.stats),
            "offset": self.offset,
        }


# نمونه یکتای بات (singleton)
TELEGRAM_BOT = TelegramBot()