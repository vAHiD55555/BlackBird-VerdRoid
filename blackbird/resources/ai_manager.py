"""مجرای هوش مصنوعی — برنامه‌ریز → انتخاب مدل → محاسبه هزینه → اجرا (یا قاعده‌محور).

ثبت فعالیت مدل‌ها (دستور دائمی کاربر): هر فراخوانی `handle` — چه با مدل AI
انجام شود و چه قاعده‌محور — یک `ModelReport` در استور سراسری ثبت می‌کند تا
سهم هر مدل در ۴۸ ساعت گذشته قابل‌محاسبه باشد. ثبت به‌صورت پیش‌فرض روشن
است؛ خاموشی اضطراری فقط با `BLACKBIRD_MODEL_REPORTING=0`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

from ..model_report import ensure_model_reports, reporting_enabled


@dataclass
class AIResult:
    used_ai: bool
    model_id: str
    model_name: str
    provider: str
    output: str
    cost_usd: float
    within_free_tier: bool
    reason: str

    def to_dict(self) -> dict:
        return {
            "used_ai": self.used_ai,
            "model_id": self.model_id,
            "model_name": self.model_name,
            "provider": self.provider,
            "output": self.output,
            "cost_usd": self.cost_usd,
            "within_free_tier": self.within_free_tier,
            "reason": self.reason,
        }


class AIManager:
    """ orchestrator: TaskPlanner → ModelSelector → CostCalculator → اجرا """

    def __init__(self, reports=None) -> None:
        from .task_planner import TaskPlanner
        from .model_selector import ModelSelector
        from .cost_calculator import CostCalculator
        self.planner = TaskPlanner()
        self.selector = ModelSelector()
        self.cost = CostCalculator()
        # استور تزریق‌شده (تست/اجرا) یا استور سراسری تنبل (پیش‌فرض روشن)
        self.reports = reports

    # ── ثبت فعالیت مدل ──────────────────────────────────────────────
    def _store(self):
        if self.reports is not None:
            return self.reports
        return ensure_model_reports()

    def _record(self, *, model_id: str, model_name: str, provider: str,
                task_type: str, success: bool, started: float,
                tokens_in: int = 0, tokens_out: int = 0, cost_usd: float = 0.0,
                within_free_tier: bool = True, error: str = "",
                metadata: Optional[dict] = None) -> None:
        store = self._store()
        if store is None:
            return
        try:
            store.record(
                model_id=model_id, model_name=model_name, provider=provider,
                task_type=task_type, success=success,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                tokens_in=int(tokens_in), tokens_out=int(tokens_out),
                cost_usd=float(cost_usd), within_free_tier=bool(within_free_tier),
                error=error, metadata=metadata or {},
            )
        except Exception:
            pass  # ثبت فعالیت نباید مجرای اجرا را بخواباند

    def _rule_result(self, spec, reason: str, started: float) -> AIResult:
        out = self._rule_based_fallback(spec)
        self._record(
            model_id="local-rule", model_name="قاعده‌محور", provider="local",
            task_type=spec.domain.value, success=True, started=started,
            tokens_in=len(spec.text.split()) * 2, tokens_out=0,
            cost_usd=0.0, within_free_tier=True,
            metadata={"used_ai": False, "reason": reason},
        )
        return AIResult(
            used_ai=False, model_id="local-rule", model_name="قاعده‌محور",
            provider="local", output=out, cost_usd=0.0,
            within_free_tier=True, reason=reason,
        )

    def handle(self, task_text: str, context: Optional[dict] = None) -> AIResult:
        started = time.perf_counter()
        spec = self.planner.plan(task_text, context)

        # اگر نیازی به AI نیست → قاعده‌محور
        if not spec.needs_ai:
            return self._rule_result(spec, "بدون مدل AI (قاعده‌محور)", started)

        # انتخاب مدل رایگان مناسب
        pick = self.selector.select(
            features=spec.ai_features,
            min_context=spec.min_context_window,
            max_cost_usd=spec.max_cost_per_call_usd,
        )
        if pick is None:
            # هیچ مدل رایگان مناسبی نیست → قاعده‌محور
            return self._rule_result(spec, "هیچ مدل رایگان مناسبی یافت نشد", started)

        # تخمین هزینه
        est = self.cost.estimate(
            model_cost_per_1k=pick.model.cost_per_1k_tokens_usd,
            tokens_in=len(spec.text.split()) * 2,
            tokens_out=200,
            model_id=pick.model.id,
        )
        if not est.recommended:
            return self._rule_result(spec, est.reason + " → قاعده‌محور", started)

        # اجرا (در این نسخه محاکاة شده؛ در لایو فراخوانی واقعی API می‌شود)
        try:
            self.cost.record(pick.model.id, est.tokens_in, est.tokens_out, est.cost_usd)
            out = f"[نمونه خروجی مدل {pick.model.name}] کار '{spec.text[:60]}...' در domen {spec.domain.value} انجام شد."
        except Exception as exc:
            self._record(
                model_id=pick.model.id, model_name=pick.model.name,
                provider=pick.model.provider, task_type=spec.domain.value,
                success=False, started=started,
                tokens_in=est.tokens_in, tokens_out=est.tokens_out,
                cost_usd=est.cost_usd, within_free_tier=est.within_free_tier,
                error=f"{type(exc).__name__}: {exc}",
                metadata={"used_ai": True, "reason": est.reason},
            )
            raise

        self._record(
            model_id=pick.model.id, model_name=pick.model.name,
            provider=pick.model.provider, task_type=spec.domain.value,
            success=True, started=started,
            tokens_in=est.tokens_in, tokens_out=est.tokens_out,
            cost_usd=est.cost_usd, within_free_tier=est.within_free_tier,
            metadata={"used_ai": True, "reason": est.reason},
        )
        return AIResult(
            used_ai=True, model_id=pick.model.id, model_name=pick.model.name,
            provider=pick.model.provider, output=out, cost_usd=est.cost_usd,
            within_free_tier=est.within_free_tier, reason=est.reason,
        )

    def _rule_based_fallback(self, spec) -> str:
        return f"[قاعده‌محور] کار در domen {spec.domain.value} بدون مدل AI انجام شد."

    def snapshot(self) -> dict:
        snap = {
            "planner": self.planner.snapshot(),
            "selector": self.selector.snapshot(),
            "cost": self.cost.snapshot(),
        }
        store = self._store()
        if store is not None:
            snap["model_reports"] = store.snapshot(since_hours=48)
        else:
            snap["model_reports"] = {
                "enabled": reporting_enabled(),
                "total_reports": 0,
                "all_providers": self._empty_summary(),
            }
        return snap

    @staticmethod
    def _empty_summary() -> dict:
        return {"total": 0, "success_rate": 0.0, "avg_latency_ms": 0.0,
                "total_cost_usd": 0.0, "total_tokens_in": 0, "total_tokens_out": 0,
                "by_model": {}, "since_hours": 48}
