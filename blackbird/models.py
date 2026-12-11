"""مدل‌های داده مشترک بین همه لایه‌ها (فقط standard library)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class Bias(str, Enum):
    """نقش/بایاس تحلیل‌گر — برای شورای متضاد."""
    AGGRESSIVE = "AGGRESSIVE"      # تهاجمی
    CONSERVATIVE = "CONSERVATIVE"  # محافظه‌کار
    TECHNICAL = "TECHNICAL"        # تکنیکال
    DEVIL = "DEVIL"                # مخالف‌خوان
    QUANT = "QUANT"                # کمی


class Verdict(str, Enum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    ABSTAIN = "ABSTAIN"


@dataclass
class MarketData:
    """داده ورودی بازار از MarketHub."""
    symbol: str
    price: float
    vwap: float
    trend: str            # "up" | "down" | "range"
    timestamp: float = 0.0


@dataclass
class Proposal:
    """پیشنهاد کاشف — rationale اجباری است."""
    scout: str
    side: Side
    symbol: str
    entry: float
    stop: float
    target: float
    rationale: str
    confidence: float = 0.5   # 0..1

    def __post_init__(self) -> None:
        if not self.rationale or not self.rationale.strip():
            raise ValueError("Proposal.rationale cannot be empty")


@dataclass
class Vote:
    voter: str
    bias: Bias
    verdict: Verdict
    note: str = ""


@dataclass
class Decision:
    """دستور عملیاتی صادرشده توسط Commander."""
    proposal: Optional[Proposal]
    approved: bool
    risk_multiplier: float
    reason: str
    hibernation: bool = False


@dataclass
class Order:
    symbol: str
    side: Side
    quantity: float
    price: float
    maker: bool = True
    filled: bool = False
    slippage: float = 0.0


@dataclass
class AuditReport:
    auditor: str
    ok: bool
    detail: str
    severity: str = "info"   # info | warning | critical


@dataclass
class JournalEntry:
    index: int
    kind: str
    payload: str
    prev_hash: str
    hash: str = ""


@dataclass
class Account:
    """وضعیت سرمایه — منبع حقیقت برای هسته و KillSwitch.
    پیش‌فرض‌ها با قانون اساسی (بخش ۷) هم‌راستا هستند:
      - ضرر روزانه ۴٪
      - دراوداون کشنده ۱۲٪
    """
    equity: float
    start_of_day_equity: float
    peak_equity: float
    daily_loss_limit: float = 0.04   # ۴٪ — قانون اساسی
    total_loss_limit: float = 0.12   # ۱۲٪ — قانون اساسی (Kill Switch)
    halted: bool = False
    # وضعیت ریسک درون‌روزی — این فیلدها توسط چرخهٔ حیات نگه‌داری می‌شوند
    trades_today: int = 0
    day_key: str = ""
    consecutive_losses: int = 0
    cooldown_until: float = 0.0