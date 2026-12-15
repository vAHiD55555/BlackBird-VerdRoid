"""ConfigGuard — لایه بررسی تاثیر تغییرات متغیر قبل از اعمال.

اصول بلک‌برد:
- حتی کارفرما هم نمی‌تواند با تغییر متغیر به بقاء سیستم آسیب برساند.
- هر تغییر تنظیمات قبل از اعمال، بررسی تاثیر داشته باشد.
- اگر تایید نشد، سیستم پرسش‌های صریح به کارفرما بپردازد و پیشنهادهای عملی دهد.
- اگر درخواست به حق حیات اکوسیستم آسیب جدی و غیرقابل بازگشت وارد کند،
  سیستم حق نادیده گرفتن فرمان را دارد و می‌نویسد:
  «اینجا همه در برابر قانون یکسان هستند.»
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from ..live.config import LiveConfig


@dataclass
class ChangeImpact:
    """تاثیر احتمالی یک تغییر متغیر."""
    key: str
    old_value: str
    new_value: str
    risk_level: str  # "low", "medium", "high", "critical"
    description: str
    affected_layers: list[str] = field(default_factory=list)
    reversible: bool = True
    requires_restart: bool = False

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "risk_level": self.risk_level,
            "description": self.description,
            "affected_layers": list(self.affected_layers),
            "reversible": self.reversible,
            "requires_restart": self.requires_restart,
        }


@dataclass
class ChangeRequest:
    """درخواست تغییر متغیر."""
    key: str
    new_value: str
    requested_by: str = "operator"
    reason: str = ""
    impacts: list[ChangeImpact] = field(default_factory=list)
    approved: bool = False
    rejected: bool = False
    questions: list[str] = field(default_factory=list)
    proposals: list[str] = field(default_factory=list)
    ignored: bool = False
    ignore_reason: str = ""

    def to_dict(self) -> dict:
        impact = self.impacts[0] if self.impacts else None
        return {
            "key": self.key,
            "new_value": self.new_value,
            "requested_by": self.requested_by,
            "reason": self.reason,
            "approved": self.approved,
            "rejected": self.rejected,
            "ignored": self.ignored,
            "ignore_reason": self.ignore_reason,
            "questions": list(self.questions),
            "proposals": list(self.proposals),
            "risk_level": impact.risk_level if impact else "low",
            "description": impact.description if impact else "",
            "requires_restart": impact.requires_restart if impact else False,
            "impacts": [i.to_dict() for i in self.impacts],
        }


class ConfigGuard:
    """بررسی تاثیر تغییرات متغیر قبل از اعمال."""

    # متغیرهای حساس که تغییر آن‌ها تاثیرات عمیق دارد
    CRITICAL_KEYS = {
        "ADMIN_TOKEN": "دسترسی مدیریت",
        "BLACKBIRD_API_KEY": "کلید API بروکر",
        "BLACKBIRD_API_SECRET": "رمز API بروکر",
        "BLACKBIRD_MODE": "حالت سیستم (paper/live)",
        "BLACKBIRD_RISK_PER_TRADE": "ریسک هر معامله",
        "BLACKBIRD_DAILY_LOSS_LIMIT": "حد ضرر روزانه",
        "BLACKBIRD_SYMBOL": "نماد معاملاتی",
        "BLACKBIRD_SYMBOLS": "فهرست نمادهای قابل انتخاب",
        "BLACKBIRD_FOREX_SPREAD_BPS": "اسپرد Paper فارکس",
        "BLACKBIRD_FOREX_LEVERAGE": "اهرم Paper فارکس",
        "BLACKBIRD_PORT": "پورت سرور",
        "BLACKBIRD_HOST": "هاست سرور",
    }

    # آستانه‌های خطرناک برای مقادیر عددی
    NUMERIC_LIMITS = {
        "BLACKBIRD_RISK_PER_TRADE": (0.0, 0.05),      # ۰ تا ۵٪
        "BLACKBIRD_DAILY_LOSS_LIMIT": (0.0, 0.20),    # ۰ تا ۲۰٪
        "BLACKBIRD_PORT": (1024, 65535),
        "BLACKBIRD_FOREX_SPREAD_BPS": (0.0, 100.0),
        "BLACKBIRD_FOREX_LEVERAGE": (1.0, 500.0),
    }

    # متغیرهایی که تغییر آن‌ها نیاز به ری‌استارت سرور دارد (نیاز به تایید ادمین)
    RESTART_REQUIRED_KEYS = {
        "BLACKBIRD_PORT",
        "BLACKBIRD_HOST",
        "BLACKBIRD_MODE",
    }

    def __init__(self, cfg: LiveConfig) -> None:
        self.cfg = cfg
        self.requests: dict[str, ChangeRequest] = {}
        self.last_decision: Optional[ChangeRequest] = None

    # ---------- بررسی تاثیر ----------
    def assess(self, key: str, new_value: str,
               requested_by: str = "operator",
               reason: str = "") -> ChangeRequest:
        """تاثیر تغییر متغیر را ارزیابی می‌کند."""
        attr = key.lower()
        if attr.startswith("blackbird_"):
            attr = attr[len("blackbird_"):]
        old_value = str(getattr(self.cfg, attr, ""))
        impact = self._compute_impact(key, old_value, new_value)

        req = ChangeRequest(
            key=key,
            new_value=new_value,
            requested_by=requested_by,
            reason=reason,
            impacts=[impact],
        )
        self.requests[key] = req
        self.last_decision = req

        # اگر خطر بحرانی است و غیرقابل بازگشت → نادیده گرفتن فرمان
        if (impact.risk_level == "critical" and not impact.reversible):
            req.ignored = True
            req.ignore_reason = (
                "درخواست به حق حیات اکوسیستم آسیب جدی و غیرقابل بازگشت وارد می‌کند. "
                "سیستم حق نادیده گرفتن فرمان را دارد. اینجا همه در برابر قانون یکسان هستند."
            )
            return req

        # اگر خطر بالا است → پرسش و پیشنهاد
        if impact.risk_level in ("high", "critical"):
            req.questions = self._generate_questions(key, old_value, new_value, impact)
            req.proposals = self._generate_proposals(key, old_value, new_value, impact)
            return req

        # خطر پایین یا متوسط → تایید خودکار
        req.approved = True
        return req

    def _compute_impact(self, key: str, old_value: str,
                        new_value: str) -> ChangeImpact:
        """تاثیر تغییر را محاسبه می‌کند."""
        affected = ["config", "live"]
        risk = "low"
        desc = "تغییر معمولی تنظیمات."
        reversible = True
        restart = False

        if key in self.CRITICAL_KEYS:
            affected.append("security")
            affected.append("governance")
            risk = "high"
            desc = f"تغییر {self.CRITICAL_KEYS[key]} — تاثیر بر لایه امنیت و حاکمیت."

        # سفت کردن limitهای ریسک (مقدار جدید <= مقدار فعلی) خودکار تایید می‌شود
        if key in ("BLACKBIRD_RISK_PER_TRADE", "BLACKBIRD_DAILY_LOSS_LIMIT"):
            try:
                if float(new_value) <= float(old_value):
                    risk = "medium"
                    desc = f"سفت کردن {self.CRITICAL_KEYS.get(key, key)} — کاهش ریسک، تایید خودکار."
            except (TypeError, ValueError):
                pass

        if key == "BLACKBIRD_MODE":
            affected.append("cores")
            affected.append("broker")
            risk = "critical"
            desc = "تغییر حالت سیستم (paper/live) — تاثیر بر همه هسته‌ها و بروکر."
            reversible = False
            restart = True

        if key in ("BLACKBIRD_API_KEY", "BLACKBIRD_API_SECRET"):
            risk = "critical"
            desc = "تغییر کلید API — تاثیر بر اتصال به بروکر و معاملات."
            reversible = True
            restart = False

        if key == "BLACKBIRD_RISK_PER_TRADE":
            affected.append("risk")
            affected.append("execution")
            try:
                if float(new_value) <= float(old_value):
                    risk = "medium"
                    desc = "سفت کردن ریسک هر معامله — کاهش ریسک، تایید خودکار."
                else:
                    risk = "high"
                    desc = "تغییر ریسک هر معامله — تاثیر بر حجم معامله و سلامت سرمایه."
            except (TypeError, ValueError):
                risk = "high"
                desc = "تغییر ریسک هر معامله — تاثیر بر حجم معامله و سلامت سرمایه."

        if key == "BLACKBIRD_DAILY_LOSS_LIMIT":
            affected.append("risk")
            affected.append("immune")
            try:
                if float(new_value) <= float(old_value):
                    risk = "medium"
                    desc = "سفت کردن حد ضرر روزانه — کاهش ریسک، تایید خودکار."
                else:
                    risk = "high"
                    desc = "تغییر حد ضرر روزانه — تاثیر بر سیستم ایمنی و توقف خودکار."
            except (TypeError, ValueError):
                risk = "high"
                desc = "تغییر حد ضرر روزانه — تاثیر بر سیستم ایمنی و توقف خودکار."

        if key in ("BLACKBIRD_PORT", "BLACKBIRD_HOST"):
            affected.append("network")
            risk = "medium"
            desc = "تغییر تنظیمات شبکه — نیاز به ری‌استارت سرور."
            restart = True

        # بررسی مقادیر عددی خارج از حد
        if key in self.NUMERIC_LIMITS:
            try:
                val = float(new_value)
                lo, hi = self.NUMERIC_LIMITS[key]
                if val < lo or val > hi:
                    risk = "critical"
                    desc = f"مقدار {new_value} خارج از محدوده مجاز [{lo}, {hi}] است."
                    reversible = False
            except ValueError:
                risk = "high"
                desc = f"مقدار {new_value} عدد معتبر نیست."

        return ChangeImpact(
            key=key,
            old_value=old_value,
            new_value=new_value,
            risk_level=risk,
            description=desc,
            affected_layers=affected,
            reversible=reversible,
            requires_restart=restart,
        )

    def _generate_questions(self, key: str, old_value: str,
                            new_value: str,
                            impact: ChangeImpact) -> list[str]:
        """پرسش‌های صریح برای درک намер کارفرما."""
        return [
            f"آیا مطمئن هستید که می‌خواهید {key} از '{old_value}' به '{new_value}' تغییر کند؟",
            f"تأثیر این تغییر بر لایه‌های: {', '.join(impact.affected_layers)} است. آیا این هدف شما است؟",
            f"آیا تغییر قابل بازگشت است؟ (پاسخ فعلی: {'بله' if impact.reversible else 'خیر'})",
            "چه دلیل خاصی برای این تغییر وجود دارد؟",
        ]

    def _generate_proposals(self, key: str, old_value: str,
                            new_value: str,
                            impact: ChangeImpact) -> list[str]:
        """پیشنهادهای عملی جایگزین."""
        proposals = [
            f"حفظ مقدار فعلی '{old_value}' و انجام تغییر به صورت تدریجی.",
        ]
        if key == "BLACKBIRD_RISK_PER_TRADE":
            proposals.append("استفاده از مقدار ریسک کم‌تر (مثلاً ۱٪) و پایش نتیجه.")
        if key == "BLACKBIRD_DAILY_LOSS_LIMIT":
            proposals.append("تنظیم حد ضرر روزانه به مقدار معتدل‌تر (مثلاً ۵٪).")
        if key == "BLACKBIRD_MODE":
            proposals.append("بقاء در حالت 'paper' تا تایید نهایی از طریق مجلس.")
        return proposals

    # ---------- تایید / رد ----------
    def approve(self, key: str) -> bool:
        """تایید تغییر (فقط اگر تاثیر خطرناک نباشد)."""
        req = self.requests.get(key)
        if not req or req.ignored or req.rejected:
            return False
        if req.impacts[0].risk_level in ("high", "critical") and not req.approved:
            return False
        req.approved = True
        return True

    def reject(self, key: str, reason: str = "") -> bool:
        """رد تغییر."""
        req = self.requests.get(key)
        if not req or req.ignored:
            return False
        req.rejected = True
        if reason:
            req.reason = reason
        return True

    # نگاشت کلید ConfigGuard → نام متغیر محیطی واقعی
    ENV_ALIASES = {
        "BLACKBIRD_PORT": "PORT",
        "BLACKBIRD_HOST": "HOST",
    }

    def apply(self, key: str) -> tuple[bool, str]:
        """تغییر تایید شده را در Config و محیط سیستم اعمال می‌کند."""
        import os as _os

        req = self.requests.get(key)
        if not req or not req.approved or req.ignored or req.rejected:
            return False, "تغییر تایید نشده یا نادیده گرفته شده است."

        impact = req.impacts[0]
        try:
            # تبدیل مقدار به نوع مناسب
            attr = key.lower()
            if attr.startswith("blackbird_"):
                attr = attr[len("blackbird_"):]

            applied_cfg = False
            new_val = req.new_value
            if hasattr(self.cfg, attr):
                current = getattr(self.cfg, attr)
                if isinstance(current, bool):
                    new_val = req.new_value.lower() in ("true", "1", "yes", "بله")
                elif isinstance(current, int):
                    new_val = int(req.new_value)
                elif isinstance(current, float):
                    new_val = float(req.new_value)
                else:
                    new_val = req.new_value
                setattr(self.cfg, attr, new_val)
                applied_cfg = True

            # همگام‌سازی با محیط واقعی (تا سرور و هسته‌ها مقدار جدید را ببینند)
            _os.environ[key] = str(new_val)
            alias = self.ENV_ALIASES.get(key)
            if alias:
                _os.environ[alias] = str(new_val)
            if impact.requires_restart:
                note = " — برای اثرگذاری کامل، ری‌استارت سرور لازم است."
            return True, f"{key} با موفقیت به '{req.new_value}' تغییر کرد.{note}"
        except Exception as exc:
            return False, f"خطا در اعمال تغییر: {exc}"

    def snapshot(self) -> dict:
        return {
            "total_requests": len(self.requests),
            "pending": sum(1 for r in self.requests.values()
                           if not r.approved and not r.rejected and not r.ignored),
            "approved": sum(1 for r in self.requests.values() if r.approved),
            "rejected": sum(1 for r in self.requests.values() if r.rejected),
            "ignored": sum(1 for r in self.requests.values() if r.ignored),
            "last_decision": self.last_decision.to_dict() if self.last_decision else None,
        }


# نمونه یکتای ConfigGuard (singleton)
CONFIG_GUARD: Optional[ConfigGuard] = None


def init_config_guard(cfg: LiveConfig) -> ConfigGuard:
    """راه‌اندازی ConfigGuard با پیکربندی سیستم."""
    global CONFIG_GUARD
    CONFIG_GUARD = ConfigGuard(cfg)
    return CONFIG_GUARD


def get_config_guard() -> Optional[ConfigGuard]:
    return CONFIG_GUARD