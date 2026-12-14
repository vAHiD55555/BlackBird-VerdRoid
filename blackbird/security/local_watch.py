"""LocalSecurityWatch — مراقبان امنیتی لوکال و سبک.

هدف: پایش دائمی چک‌لیست‌های امنیتی بدون نیاز به مدل ابری یا وابستگی خارجی.
تمام بررسی‌ها قاعده‌محور و لوکال هستند (بسته < ۱۰۰ مگابایت، استاندارد پایتون).
در صورت وجود مدل لوکال (ollama / llama.cpp) می‌توان آن را به عنوان مشاور اضافه
فعال کرد، اما هرگز تصمیم اجرایی نهایی را نمی‌گیرد.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Optional

from ..live.config import LiveConfig


@dataclass
class CheckItem:
    id: str
    title: str
    ok: bool
    detail: str
    severity: str  # low / medium / high / critical


@dataclass
class WatchReport:
    ts: float
    overall: str  # green / yellow / red
    checks: list[CheckItem] = field(default_factory=list)
    model_used: str = "rule-based"
    summary: str = ""


class LocalSecurityWatch:
    """مراقبان امنیتی لوکال — تیک زدن چک‌لیست‌ها و ارزیابی ۳ رنگی."""

    def __init__(self, cfg: Optional[LiveConfig] = None) -> None:
        self.cfg = cfg or LiveConfig.from_env()
        self.reports: list[WatchReport] = []

    # ---------- چک‌لیست‌ها ----------
    def _check_env_secrets(self) -> CheckItem:
        missing = []
        for k in ("ADMIN_TOKEN", "TELEGRAM_BOT_TOKEN"):
            if not os.environ.get(k):
                missing.append(k)
        ok = not missing
        return CheckItem(
            id="env_secrets",
            title="متغیرهای محیطی حساس",
            ok=ok,
            detail=("تنظیم شده‌اند" if ok else f"تنظیم نشده: {', '.join(missing)}"),
            severity="high" if missing else "low",
        )

    def _check_admin_token(self) -> CheckItem:
        tok = os.environ.get("ADMIN_TOKEN", "")
        ok = bool(tok) and len(tok) >= 16
        return CheckItem(
            id="admin_token",
            title="طول و وجود توکن مدیریت",
            ok=ok,
            detail="قوی" if ok else "ضعیف یا تعریف نشده",
            severity="critical" if not ok else "low",
        )

    def _check_quarantine(self) -> CheckItem:
        from .ids import IntrusionDetector
        ids = IntrusionDetector()
        q = len(ids.snapshot().get("quarantined_ips", []))
        return CheckItem(
            id="quarantine",
            title="IPهای قرنطینه‌شده",
            ok=True,
            detail=f"{q} آدرس در قرنطینه",
            severity="low",
        )

    def _check_cloudflare(self) -> CheckItem:
        from .cloudflare import CloudflareShield
        cf = CloudflareShield()
        ok = cf.enabled
        return CheckItem(
            id="cloudflare",
            title="سپر Cloudflare (Turnstile + IP)",
            ok=ok,
            detail="فعال" if ok else "غیرفعال",
            severity="medium" if not ok else "low",
        )

    def _check_google_auth(self) -> CheckItem:
        from .google_auth import GoogleAuth
        ga = GoogleAuth()
        ok = ga.enabled
        return CheckItem(
            id="google_auth",
            title="احراز هویت گوگل",
            ok=ok,
            detail="فعال" if ok else "غیرفعال",
            severity="medium" if not ok else "low",
        )

    def _check_access_control(self) -> CheckItem:
        from .access import AccessControl
        ac = AccessControl()
        ok = ac.google.enabled and ac.cloudflare.enabled and ac.ids is not None
        return CheckItem(
            id="access_control",
            title="کنترل دسترسی چندلایه",
            ok=ok,
            detail="کامل" if ok else "ناقص",
            severity="high" if not ok else "low",
        )

    def _check_config_guard(self) -> CheckItem:
        from ..governance.config_guard import ConfigGuard
        cg = ConfigGuard(self.cfg)
        pending = sum(
            1 for r in cg.requests.values()
            if not r.approved and not r.rejected and not r.ignored
        )
        return CheckItem(
            id="config_guard",
            title="لایه Guardian (بررسی تاثیر متغیر)",
            ok=True,
            detail=f"{pending} درخواست در انتظار",
            severity="low",
        )

    CHECKS = [
        _check_env_secrets,
        _check_admin_token,
        _check_quarantine,
        _check_cloudflare,
        _check_google_auth,
        _check_access_control,
        _check_config_guard,
    ]

    # ---------- مدل لوکال (اختیاری) ----------
    def _local_model_available(self) -> bool:
        """بررسی وجود مدل لوکال (<100MB) مثل ollama یا llama.cpp."""
        return bool(
            os.environ.get("LOCAL_AI_MODEL")
            or os.path.exists("/usr/local/bin/ollama")
            or os.path.exists("/usr/bin/llama.cpp")
        )

    # ---------- اجرا ----------
    def run(self) -> WatchReport:
        checks: list[CheckItem] = []
        model_used = "rule-based"
        if self._local_model_available():
            model_used = "local-model-available"

        for fn in self.CHECKS:
            try:
                checks.append(fn(self))
            except Exception as exc:  # pragma: no cover - دفاعی
                checks.append(CheckItem(
                    id=fn.__name__,
                    title=fn.__name__,
                    ok=False,
                    detail=f"خطا در بررسی: {exc}",
                    severity="medium",
                ))

        # رنگ کلی: red اگر critical شکست بخورد، yellow اگر medium/low شکست،
        # green در غیر این صورت.
        overall = "green"
        for c in checks:
            if not c.ok and c.severity == "critical":
                overall = "red"
            elif not c.ok and overall == "green":
                overall = "yellow"

        failed = [c for c in checks if not c.ok]
        summary = (
            "تمام چک‌لیست‌های امنیتی سالم هستند."
            if overall == "green"
            else (f"{len(failed)} مورد نیاز به بررسی دارد."
                  if overall == "yellow"
                  else "تهدید بحرانی شناسایی شد — اقدام فوری لازم است.")
        )

        report = WatchReport(
            ts=time.time(), overall=overall, checks=checks,
            model_used=model_used, summary=summary,
        )
        self.reports.append(report)
        return report

    def snapshot(self) -> dict:
        if not self.reports:
            self.run()
        r = self.reports[-1]
        return {
            "ts": r.ts,
            "overall": r.overall,
            "model_used": r.model_used,
            "summary": r.summary,
            "checks": [
                {"id": c.id, "title": c.title, "ok": c.ok,
                 "detail": c.detail, "severity": c.severity}
                for c in r.checks
            ],
            "failed_count": sum(1 for c in r.checks if not c.ok),
        }


# نمونه یکتای مراقبان امنیتی
LOCAL_WATCH: Optional[LocalSecurityWatch] = None


def init_local_watch(cfg: Optional[LiveConfig] = None) -> LocalSecurityWatch:
    global LOCAL_WATCH
    LOCAL_WATCH = LocalSecurityWatch(cfg)
    return LOCAL_WATCH


def get_local_watch() -> Optional[LocalSecurityWatch]:
    return LOCAL_WATCH
