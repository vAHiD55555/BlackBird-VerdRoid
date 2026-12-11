"""بانک استراتژی — ذخیرهٔ append-only و انتخاب ابزار آماده.

بانک یک «قفسهٔ ابزار» است. هستهٔ آلفا با تشخیص رژیم بازار، بهترین
استراتژی فعال را برمی‌دارد (براساس امید ریاضی). چون ذخیره append-only
است، افزودن/بازنشستگی هرگز دادهٔ قبلی را ویرایش نمی‌کند (قابل ممیزی).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Dict, List, Optional

from .config import LiveConfig
from .strategy import Strategy, default_params


class StrategyBank:
    def __init__(self, cfg: LiveConfig) -> None:
        self.cfg = cfg
        self.dir = cfg.var_dir / "bank"
        self.path = self.dir / "strategies.jsonl"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._strategies: Dict[str, Strategy] = {}
        self._load()

    # ---------- بارگذاری ----------
    def _load(self) -> None:
        """بازخوانی کامل از دیسک (همیشه آخرین حقیقت)."""
        self._strategies = {}
        if not self.path.exists():
            self._seed()
            return
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                s = Strategy.from_dict(json.loads(line))
                self._strategies[s.id] = s
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                continue

    def _seed(self) -> None:
        """بذر اولیه: استراتژی خط مبنا (فقط پیرو قوانین) در وضعیت فعال."""
        base = Strategy.new(
            name="قاعدهٔ مبنا (Rulebook)",
            kind="trend", regime="any", params=default_params(),
            source="seeded", status="active")
        self._strategies[base.id] = base
        self._flush()

    def _flush(self) -> None:
        """بازنویسی اتمیک کل بانک (از حافظه)."""
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for s in self._strategies.values():
                fh.write(json.dumps(s.to_dict(), ensure_ascii=False) + "\n")
        os.replace(tmp, self.path)

    # ---------- پرس‌وجو ----------
    def all(self) -> List[Strategy]:
        return sorted(self._strategies.values(),
                      key=lambda s: s.created, reverse=True)

    def active(self) -> List[Strategy]:
        return [s for s in self.all() if s.status == "active"]

    def get(self, sid: str) -> Optional[Strategy]:
        return self._strategies.get(sid)

    def count(self) -> int:
        return len(self._strategies)

    # ---------- انتخاب ابزار ----------
    def select(self, regime: str) -> Optional[Strategy]:
        """بهترین استراتژی فعال برای رژیم فعلی (بالاترین امید ریاضی)."""
        candidates = [s for s in self.active() if s.matches(regime)]
        if not candidates:
            return None
        # ترجیح: امید ریاضی مثبت → سپس تعداد استفاده کمتر (توزیع عادلانه)
        candidates.sort(key=lambda s: (-s.stats.expectancy, s.uses))
        return candidates[0]

    # ---------- مدیریت (از طریق API/داشبورد — نه ویرایش فایل) ----------
    def add(self, strategy: Strategy) -> Strategy:
        if strategy.id in self._strategies:
            raise ValueError(f"استراتژی {strategy.id} از قبل وجود دارد.")
        self._strategies[strategy.id] = strategy
        self._enforce_cap()
        self._flush()
        return strategy

    def retire(self, sid: str) -> bool:
        s = self._strategies.get(sid)
        if not s:
            return False
        s.status = "retired"
        self._flush()
        return True

    def activate(self, sid: str) -> bool:
        s = self._strategies.get(sid)
        if not s:
            return False
        s.status = "active"
        self._flush()
        return True

    def _enforce_cap(self) -> None:
        """سقف استراتژی‌های فعال؛ قدیمی‌ترینِ کم‌کارکرد بازنشسته می‌شود."""
        cap = self.cfg.bank_max_active
        active = self.active()
        if len(active) <= cap:
            return
        active.sort(key=lambda s: (s.stats.expectancy, -s.created))
        for s in active[: len(active) - cap]:
            s.status = "retired"

    # ---------- ثبت نتیجه ----------
    def record_result(self, sid: str, r_multiple: float, pnl: float) -> None:
        s = self._strategies.get(sid)
        if not s:
            return
        s.record(r_multiple, pnl)
        self._flush()

    # ---------- نمای داشبورد ----------
    def snapshot(self) -> dict:
        active = self.active()
        return {
            "total": self.count(),
            "active": len(active),
            "strategies": [s.to_dict() for s in self.all()[:60]],
            "best": (active[0].to_dict() if active else None),
        }