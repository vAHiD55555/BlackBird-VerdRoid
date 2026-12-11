"""پایش بار پردازشی هسته‌ها و بررسی ارتقاء هفتگی.

هر هسته (آلفا، بتا، گاما) بار پردازشی خود را ثبت می‌کند؛ مانیتور
بار را محاسبه می‌کند و اگر بار núcleو زیر آستانه باشد، پیشنهاد ارتقاء
را برای بررسی ارسال می‌کند.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

CORES = ("alpha", "beta", "gamma")

# آستانه بار کم (اگر کمتر از این باشد هسته به عنوان "نزدیک به بیکار" علامت‌گذاری می‌شود)
LOW_LOAD_THRESHOLD = 0.30  # ۳۰٪
WEEK_UPGRADE_CHECK_SECONDS = 7 * 24 * 60 * 60  # یک هفته


@dataclass
class CoreLoad:
    name: str
    cycles: int = 0
    work_seconds: float = 0.0
    last_heartbeat: float = 0.0
    queue_depth: int = 0
    errors: int = 0
    upgrades_pending: int = 0
    last_upgrade_check: float = 0.0

    @property
    def load_ratio(self) -> float:
        """بار پردازشی ۰ تا ۱ (بیشتر = پرکاربتر)."""
        if self.work_seconds <= 0:
            return 0.0
        return min(1.0, self.cycles / max(1.0, self.work_seconds))

    @property
    def is_underutilized(self) -> bool:
        return self.load_ratio < LOW_LOAD_THRESHOLD

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "cycles": self.cycles,
            "work_seconds": round(self.work_seconds, 3),
            "load_ratio": round(self.load_ratio, 4),
            "queue_depth": self.queue_depth,
            "errors": self.errors,
            "upgrades_pending": self.upgrades_pending,
            "underutilized": self.is_underutilized,
            "last_heartbeat": self.last_heartbeat,
            "last_upgrade_check": self.last_upgrade_check,
        }


class CoreLoadMonitor:
    """پایش بار سه هسته و تشخیص نیاز به ارتقاء."""

    def __init__(self) -> None:
        self.loads: Dict[str, CoreLoad] = {name: CoreLoad(name) for name in CORES}
        self._cycle_start: Dict[str, float] = {}

    # ---------- ثبت بار ----------
    def heartbeat(self, core: str) -> None:
        if core in self.loads:
            self.loads[core].last_heartbeat = time.time()

    def cycle_start(self, core: str) -> None:
        self._cycle_start[core] = time.time()

    def cycle_end(self, core: str, work_done: int = 1, errors: int = 0) -> None:
        if core not in self.loads:
            return
        start = self._cycle_start.pop(core, None)
        if start is None:
            return
        elapsed = time.time() - start
        load = self.loads[core]
        load.cycles += work_done
        load.work_seconds += elapsed
        load.errors += errors

    def set_queue_depth(self, core: str, depth: int) -> None:
        if core in self.loads:
            self.loads[core].queue_depth = depth

    # ---------- بررسی ارتقاء هفتگی ----------
    def due_for_upgrade_check(self, core: str) -> bool:
        load = self.loads.get(core)
        if load is None:
            return False
        now = time.time()
        if load.last_upgrade_check == 0:
            return True
        return (now - load.last_upgrade_check) >= WEEK_UPGRADE_CHECK_SECONDS

    def mark_upgrade_checked(self, core: str) -> None:
        if core in self.loads:
            self.loads[core].last_upgrade_check = time.time()

    def underutilized_cores(self) -> List[str]:
        return [c for c, l in self.loads.items() if l.is_underutilized]

    def snapshot(self) -> dict:
        return {
            "cores": {name: l.to_dict() for name, l in self.loads.items()},
            "underutilized": self.underutilized_cores(),
            "needs_upgrade_check": [
                c for c in CORES if self.due_for_upgrade_check(c)
            ],
        }

    def to_dict(self) -> dict:
        return self.snapshot()


# نمونه یکتای مانیتور بار (singleton)
LOAD_MONITOR = CoreLoadMonitor()