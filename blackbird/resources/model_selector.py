"""جستجو و انتخاب مدل‌های رایگان بر اساس ویژگی‌های مورد نیاز."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class FreeModel:
    id: str
    name: str
    provider: str  # huggingface, ollama, local-rule, etc.
    features: list[str] = field(default_factory=list)
    context_window: int = 4096
    cost_per_1k_tokens_usd: float = 0.0
    free_tier_limit: Optional[float] = None  # ماهانه (دلار)
    url: str = ""
    enabled: bool = True

    def matches(self, features: list[str], min_context: int) -> bool:
        if not self.enabled:
            return False
        if self.context_window < min_context:
            return False
        return all(f in self.features for f in features)


@dataclass
class ModelPick:
    model: FreeModel
    score: float
    reason: str


class ModelSelector:
    """جستجو بین مدل‌های رایگان و انتخاب بهترین بر اساس ویژگی‌ها و هزینه."""

    def __init__(self) -> None:
        self._models: dict[str, FreeModel] = {}
        self._seed_defaults()

    def _seed_defaults(self) -> None:
        defaults = [
            FreeModel(
                id="ollama-llama3",
                name="Llama 3 (اولاما محلی)",
                provider="ollama",
                features=["reasoning", "code", "analysis", "summary"],
                context_window=8192,
                cost_per_1k_tokens_usd=0.0,
                free_tier_limit=None,
                url="http://localhost:11434",
                enabled=True,
            ),
            FreeModel(
                id="hf-mistral-7b",
                name="Mistral 7B (هگینگ فیس)",
                provider="huggingface",
                features=["reasoning", "analysis", "summary"],
                context_window=8192,
                cost_per_1k_tokens_usd=0.0,
                free_tier_limit=10.0,
                url="https://huggingface.co/mistralai/Mistral-7B-Instruct-v0.1",
                enabled=True,
            ),
            FreeModel(
                id="hf-code-llama",
                name="Code Llama (هگینگ فیس)",
                provider="huggingface",
                features=["code", "reasoning"],
                context_window=16384,
                cost_per_1k_tokens_usd=0.0,
                free_tier_limit=10.0,
                url="https://huggingface.co/codellama/CodeLlama-7b-Instruct-hf",
                enabled=True,
            ),
        ]
        for m in defaults:
            self._models[m.id] = m

    def add_model(self, model: FreeModel) -> None:
        self._models[model.id] = model

    def select(self, features: list[str], min_context: int = 4096,
               max_cost_usd: float = 0.002) -> Optional[ModelPick]:
        """بهترین مدل رایگان را بر اساس ویژگی‌ها، اندازه متن و هزینه انتخاب می‌کند."""
        cands = [
            m for m in self._models.values()
            if m.matches(features, min_context) and m.cost_per_1k_tokens_usd <= max_cost_usd
        ]
        if not cands:
            return None
        # اولویت: هزینه کم‌تر، پنجره بزرگ‌تر، provider محلی
        cands.sort(key=lambda m: (m.cost_per_1k_tokens_usd, -m.context_window,
                                  0 if m.provider in ("local", "ollama") else 1))
        best = cands[0]
        reason = "بدون هزینه (محلی/قاعده)" if best.provider in ("local", "ollama") \
            else f"رایگان ({best.provider})"
        return ModelPick(model=best, score=1.0, reason=reason)

    def snapshot(self) -> dict:
        return {
            "total": len(self._models),
            "enabled": sum(1 for m in self._models.values() if m.enabled),
            "models": [
                {"id": m.id, "name": m.name, "provider": m.provider,
                 "context": m.context_window, "cost": m.cost_per_1k_tokens_usd,
                 "enabled": m.enabled}
                for m in self._models.values()
            ],
        }