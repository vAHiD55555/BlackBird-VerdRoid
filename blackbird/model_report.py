"""Model Report Cards — کارنامهٔ هر مدل/ارائه‌دهنده برای سوابق پرووایرزها.

ثبت فعالیت مدل‌ها **به‌صورت پیش‌فرض روشن** است و تا وقتی کاربر صریحاً
نگوید متوقف شود، ادامه دارد (دستور دائمی کاربر، ۲۰۲۶-۱۲-۱۱). خاموش‌کردن
اضطراری فقط با متغیر محیطی `BLACKBIRD_MODEL_REPORTING=0` ممکن است.

هر رکورد بلافاصله به‌صورت append-only در `var/model_reports.jsonl`
نوشته می‌شود (نه در صف حافظه) تا با بستن برنامه چیزی گم نشود.
مسیر با `BLACKBIRD_MODEL_REPORTS_PATH` قابل‌تغییر است.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Optional

from .security.redact import redact_text


def reporting_enabled() -> bool:
    """ثبت فعالیت مدل‌ها روشن است مگر اینکه صریحاً خاموش شده باشد."""
    v = (os.environ.get("BLACKBIRD_MODEL_REPORTING") or "1").strip().lower()
    return v not in ("0", "false", "no", "off")


def default_persist_path() -> Path:
    raw = (os.environ.get("BLACKBIRD_MODEL_REPORTS_PATH") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path(__file__).resolve().parent.parent / "var" / "model_reports.jsonl"


@dataclass
class ModelReport:
    """گزارش کارایی یک مدل در یک وظیفه."""
    model_id: str
    model_name: str
    provider: str
    task_type: str
    timestamp: float
    success: bool
    latency_ms: float
    tokens_in: int
    tokens_out: int
    cost_usd: float
    within_free_tier: bool
    error: str = ""
    quality_score: float = 0.0      # 0..1 ارزیابی کیفی (اختیاری)
    metadata: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "model_id": self.model_id,
            "model_name": self.model_name,
            "provider": self.provider,
            "task_type": self.task_type,
            "timestamp": self.timestamp,
            "success": self.success,
            "latency_ms": self.latency_ms,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "cost_usd": self.cost_usd,
            "within_free_tier": self.within_free_tier,
            "error": redact_text(self.error),
            "quality_score": self.quality_score,
            "metadata": self.metadata,
        }


_KNOWN_FIELDS = {f.name for f in fields(ModelReport)}


class ModelReportStore:
    """ذخیره و گزارش‌گیری کارنامهٔ مدل‌ها (append فوری روی دیسک)."""

    def __init__(self, max_reports: int = 10000, persist_path: Optional[Path] = None) -> None:
        self.max_reports = max_reports
        self.persist_path = Path(persist_path) if persist_path else default_persist_path()
        self._reports: list[ModelReport] = []
        self._lock = threading.RLock()
        self._load()

    def _load(self) -> None:
        if not self.persist_path.exists():
            return
        try:
            with self.persist_path.open("r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        d = json.loads(line)
                        r = ModelReport(**{k: v for k, v in d.items() if k in _KNOWN_FIELDS})
                        self._reports.append(r)
                    except Exception:
                        continue
        except Exception:
            pass
        if len(self._reports) > self.max_reports:
            self._reports = self._reports[-self.max_reports:]

    def _append(self, report: ModelReport) -> None:
        """نوشتن فوری یک رکورد (append-only)؛ خطای دیسک هرگز کار را نمی‌خواباند."""
        try:
            self.persist_path.parent.mkdir(parents=True, exist_ok=True)
            with self.persist_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(report.to_dict(), ensure_ascii=False, default=str) + "\n")
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self.persist_path.parent.mkdir(parents=True, exist_ok=True)
            with self.persist_path.open("w", encoding="utf-8") as f:
                for r in self._reports[-self.max_reports:]:
                    f.write(json.dumps(r.to_dict(), ensure_ascii=False, default=str) + "\n")
        except Exception:
            pass

    def add(self, report: ModelReport) -> None:
        with self._lock:
            self._reports.append(report)
            if len(self._reports) > self.max_reports:
                self._reports = self._reports[-self.max_reports:]
            self._append(report)

    def record(self, model_id: str, model_name: str, provider: str,
               task_type: str, success: bool, latency_ms: float,
               tokens_in: int, tokens_out: int, cost_usd: float,
               within_free_tier: bool, error: str = "",
               quality_score: float = 0.0, metadata: Optional[dict] = None) -> ModelReport:
        r = ModelReport(
            model_id=model_id, model_name=model_name, provider=provider,
            task_type=task_type, timestamp=time.time(), success=success,
            latency_ms=latency_ms, tokens_in=tokens_in, tokens_out=tokens_out,
            cost_usd=cost_usd, within_free_tier=within_free_tier,
            error=error, quality_score=quality_score, metadata=metadata or {}
        )
        self.add(r)
        return r

    def get_provider_summary(self, provider: Optional[str] = None,
                             since_hours: int = 48) -> dict:
        """خلاصه کارایی برای یک یا همه ارائه‌دهندگان، همراه سهم هر مدل."""
        cutoff = time.time() - since_hours * 3600
        with self._lock:
            reports = [r for r in self._reports if r.timestamp >= cutoff]
            if provider:
                reports = [r for r in reports if r.provider == provider]

        if not reports:
            return {"total": 0, "success_rate": 0.0, "avg_latency_ms": 0.0,
                    "total_cost_usd": 0.0, "total_tokens_in": 0, "total_tokens_out": 0,
                    "by_model": {}, "since_hours": since_hours}

        total = len(reports)
        success = sum(1 for r in reports if r.success)
        avg_latency = sum(r.latency_ms for r in reports) / total
        total_cost = sum(r.cost_usd for r in reports)
        free_tier = sum(1 for r in reports if r.within_free_tier)

        by_model = {}
        for r in reports:
            key = f"{r.provider}/{r.model_id}"
            if key not in by_model:
                by_model[key] = {"count": 0, "success": 0, "avg_latency": 0.0,
                                 "cost": 0.0, "quality": 0.0,
                                 "tokens_in": 0, "tokens_out": 0}
            m = by_model[key]
            m["count"] += 1
            if r.success:
                m["success"] += 1
            m["avg_latency"] += r.latency_ms
            m["cost"] += r.cost_usd
            m["quality"] += r.quality_score
            m["tokens_in"] += r.tokens_in
            m["tokens_out"] += r.tokens_out

        for m in by_model.values():
            c = m["count"]
            m["avg_latency"] /= c
            m["avg_latency_ms"] = m["avg_latency"]
            m["success_rate"] = m["success"] / c if c else 0.0
            m["avg_quality"] = m["quality"] / c if c else 0.0
            m["share_pct"] = round(100.0 * c / total, 2) if total else 0.0

        return {
            "total": total,
            "success_rate": success / total if total else 0.0,
            "avg_latency_ms": avg_latency,
            "total_cost_usd": total_cost,
            "free_tier_rate": free_tier / total if total else 0.0,
            "total_tokens_in": sum(r.tokens_in for r in reports),
            "total_tokens_out": sum(r.tokens_out for r in reports),
            "by_model": by_model,
            "since_hours": since_hours,
        }

    def snapshot(self, since_hours: int = 48) -> dict:
        with self._lock:
            return {
                "enabled": reporting_enabled(),
                "persist_path": str(self.persist_path),
                "total_reports": len(self._reports),
                "all_providers": self.get_provider_summary(None, since_hours),
            }


MODEL_REPORTS: Optional[ModelReportStore] = None


def init_model_reports(max_reports: int = 10000,
                       persist_path: Optional[Path] = None) -> Optional[ModelReportStore]:
    """راه‌اندازی صریح؛ اگر ثبت خاموش باشد None برمی‌گرداند."""
    global MODEL_REPORTS
    if not reporting_enabled():
        MODEL_REPORTS = None
        return None
    MODEL_REPORTS = ModelReportStore(max_reports, persist_path)
    return MODEL_REPORTS


def ensure_model_reports() -> Optional[ModelReportStore]:
    """دریافت تنبل استور؛ پیش‌فرض روشن است، پس اولین استفاده آن را می‌سازد."""
    global MODEL_REPORTS
    if not reporting_enabled():
        MODEL_REPORTS = None
        return None
    if MODEL_REPORTS is None:
        MODEL_REPORTS = ModelReportStore()
    return MODEL_REPORTS


def get_model_reports() -> Optional[ModelReportStore]:
    return ensure_model_reports()
