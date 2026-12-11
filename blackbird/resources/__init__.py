"""مدیریت منابع سازمانی —AI رایگان، برنامه‌ریز کار، محاسبه‌گر هزینه.

هدف: سیستم هم بدون مدل‌های هوش مصنوعی بقا پیدا کند، و هم در صورت فایده
از سرویس‌های ابری رایگان (هگینگ فیس، اولاما محلی و…) استفاده کند.
تمام وابستگی‌ها کتابخانه استاندارد پایتون است.
"""

from __future__ import annotations

from .task_planner import TaskPlanner, TaskSpec, TaskDomain
from .model_selector import ModelSelector, FreeModel, ModelPick
from .cost_calculator import CostCalculator, CostEstimate
from .ai_manager import AIManager, AIResult

__all__ = [
    "TaskPlanner",
    "TaskSpec",
    "TaskDomain",
    "ModelSelector",
    "FreeModel",
    "ModelPick",
    "CostCalculator",
    "CostEstimate",
    "AIManager",
    "AIResult",
]