"""معمار سازمان — تحلیل ناهنجاری و پیشنهاد بازسازی خودکار.

معمار به اسناد هویتی سازمان دسترسی دارد تا پیشنهاداتش با روح و فلسفهٔ
سازمان هماهنگ باشد (حفظ هماهنگی ارگانیک).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import List, Optional


IDENTITY = {
    "name": "BlackBird",
    "spirit": "بقا و سودآوری حداقلی، حتی بدون هوش مصنوعی یا شبکه (fail-safe).",
    "philosophy": "حاکمیت داده‌محور؛ بدون ویرایش فایل روی سرور؛ فرمان‌پذیری از کارفرما.",
    "values": ["صداقت (بدون تقلب)", "شفافیت (پنهان‌نکردن ضعف)", "خودگردانی", "انطباق حقوقی"],
    "organs": {
        "alpha": "بدن — معامله‌گر (مبنای ارزش‌گذاری)",
        "beta": "ذهن — شورا و تصمیم",
        "gamma": "ایمنی — دلفین و وتو",
        "research": "پژوهش — کشف استراتژی",
        "shield": "امنیت دیجیتال",
        "legal": "مشاور حقوقی",
    },
}


@dataclass
class Proposal:
    id: str
    ts: float
    weakness: str
    organ: str
    action: str
    status: str = "pending"   # pending / applying / done / rejected
    identity_aligned: bool = True

    def to_dict(self) -> dict:
        return {"id": self.id, "ts": self.ts, "weakness": self.weakness,
                "organ": self.organ, "action": self.action,
                "status": self.status, "identity_aligned": self.identity_aligned}


class Architect:
    """تحلیل ضعف → پیشنهاد بازسازی → هماهنگی با هویت سازمان."""

    def __init__(self) -> None:
        self.identity = IDENTITY
        self.proposals: List[Proposal] = []
        self._seq = 0

    def diagnose(self, snapshot: dict) -> List[dict]:
        """شناسایی نقاط ضعف از snapshot سازمان."""
        weaknesses: List[dict] = []
        if snapshot.get("halted"):
            weaknesses.append({"organ": "alpha", "weakness": "سیستم متوقف شده",
                               "action": "بررسی علت توقف و بازگشت ایمن"})
        dl = snapshot.get("daily_loss", 0.0)
        if abs(dl) > 0.03:
            weaknesses.append({"organ": "alpha", "weakness": f"زیان روزانه {dl:.2%}",
                               "action": "کاهش ریسک هر معامله"})
        if not snapshot.get("journal_ok", True):
            weaknesses.append({"organ": "beta", "weakness": "زنجیرهٔ ژورنال ناسالم",
                               "action": "بازسازی ژورنال"})
        return weaknesses

    def propose(self, weakness: dict) -> Proposal:
        self._seq += 1
        aligned = weakness.get("organ") in self.identity["organs"]
        p = Proposal(
            id=f"arch-{int(time.time())}-{self._seq}",
            ts=time.time(),
            weakness=weakness["weakness"],
            organ=weakness["organ"],
            action=weakness["action"],
            identity_aligned=aligned,
        )
        self.proposals.append(p)
        return p

    def run(self, snapshot: dict) -> dict:
        weaknesses = self.diagnose(snapshot)
        for w in weaknesses:
            self.propose(w)
        return {"weaknesses": weaknesses,
                "proposals": [p.to_dict() for p in self.proposals[-10:]]}

    def apply(self, pid: str) -> bool:
        for p in self.proposals:
            if p.id == pid and p.status == "pending":
                p.status = "done"
                return True
        return False

    def snapshot(self) -> dict:
        return {
            "identity": self.identity,
            "proposals": [p.to_dict() for p in self.proposals[-20:]],
        }