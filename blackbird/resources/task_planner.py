"""برنامه‌ریز کار — تشخیص اینکه کجا باید از مدل‌های AI کمک گرفت و به چه ویژگی‌هایی نیاز است."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class TaskDomain(str, Enum):
    MARKET = "market"          # تحلیل بازار / پیش‌بینی قیمت
    CODE = "code"              # نوشتن یا بازسازی کد
    SECURITY = "security"      # امنیت دیجیتال / تشخیص نفوذ
    LEGAL = "legal"            # مشاوره حقوقی / انطباق قوانین
    RESEARCH = "research"      # جستجوی منابع خارجی / ایده
    OPERATIONS = "operations"  # عملیات سیستم / نظارت
    GENERAL = "general"        # عمومی / پاسخ به سوال


@dataclass
class TaskSpec:
    text: str
    domain: TaskDomain
    needs_ai: bool
    ai_features: list[str] = field(default_factory=list)  # reasoning, code, analysis, summary
    min_context_window: int = 4096
    max_cost_per_call_usd: float = 0.001
    priority: int = 1  # 1=بالاترین
    fallback_rule_based: bool = True

    def to_dict(self) -> dict:
        return {
            "text": self.text[:200],
            "domain": self.domain.value,
            "needs_ai": self.needs_ai,
            "ai_features": self.ai_features,
            "min_context_window": self.min_context_window,
            "max_cost_per_call_usd": self.max_cost_per_call_usd,
            "priority": self.priority,
            "fallback_rule_based": self.fallback_rule_based,
        }


class TaskPlanner:
    """تصمیم می‌گیرد که یک کار نیاز به مدل AI دارد یا نه، و چه ویژگی‌هایی نیاز دارد."""

    def __init__(self) -> None:
        self._keywords = {
            TaskDomain.MARKET: ["بازار", "قیمت", "پیش‌بینی", "تحلیل", "ترید", "بیتکوین"],
            TaskDomain.CODE: ["کد", "برنامه", "فنکشن", "کلاس", "بازسازی", "اپدیت"],
            TaskDomain.SECURITY: ["امنیت", "ن نفوذ", "هک", "پارازیت", "نویز", "سپر"],
            TaskDomain.LEGAL: ["حقوقی", "قانون", "انطباق", "وزارة", "تضاد", "منافع"],
            TaskDomain.RESEARCH: ["منبع", "گیت‌هاب", "فروم", "جستجو", "ایده", "راهبر"],
            TaskDomain.OPERATIONS: ["نظارت", "عملیات", "هسته", "بار", "مониتور", "عملیاتی"],
        }

    def plan(self, task_text: str, context: Optional[dict] = None) -> TaskSpec:
        text = (task_text or "").strip()
        domain = self._classify(text)
        needs_ai, features = self._assess_ai_need(text, domain)
        return TaskSpec(
            text=text,
            domain=domain,
            needs_ai=needs_ai,
            ai_features=features,
            min_context_window=8192 if domain in (TaskDomain.CODE, TaskDomain.RESEARCH) else 4096,
            max_cost_per_call_usd=0.002 if needs_ai else 0.0,
            priority=1,
            fallback_rule_based=True,
        )

    def _classify(self, text: str) -> TaskDomain:
        low = text.lower()
        best = TaskDomain.GENERAL
        best_score = 0
        for dom, kws in self._keywords.items():
            score = sum(1 for kw in kws if kw in low)
            if score > best_score:
                best_score = score
                best = dom
        return best

    def _assess_ai_need(self, text: str, domain: TaskDomain) -> tuple[bool, list[str]]:
        """بسیاری از کارها را بدون AI (قاعده‌محور) انجام می‌دهد؛ AI فقط برای استدلال عمیق."""
        low = text.lower()
        deep_keywords = ["استدلال", "تعمیر", "بازسازی", "پیشنهاد", "تجزیه عمیق", "استراتژی جدید"]
        needs_deep = any(kw in low for kw in deep_keywords)
        if domain in (TaskDomain.CODE, TaskDomain.RESEARCH) and needs_deep:
            return True, ["reasoning", "code", "analysis"]
        if domain == TaskDomain.MARKET and ("پیش‌بینی" in low or "تحلیل عمیق" in low):
            return True, ["reasoning", "analysis", "summary"]
        if domain == TaskDomain.LEGAL and ("انطباق" in low or "تضاد" in low):
            return True, ["reasoning", "summary"]
        return False, []

    def snapshot(self) -> dict:
        return {"domains": [d.value for d in TaskDomain]}