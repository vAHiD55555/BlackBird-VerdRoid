"""سلسله‌مراتب خطا (Crisis Protocol) و حالت Hibernation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List


@dataclass
class CrisisReport:
    level: str          # federation | council | employer
    message: str
    consensus: bool = False


class CrisisProtocol:
    """اگر فرمانده خطا کند: گزارش به فدراسیون -> شورا -> کارفرما.
    در صورت عدم اجماع -> Hibernation."""

    ORDER = ["federation", "council", "employer"]

    def __init__(self) -> None:
        self.hibernating = False
        self.reports: List[CrisisReport] = []

    def escalate(self, message: str, consensus: bool = False) -> bool:
        """خروجی: آیا وارد Hibernation شد؟"""
        for level in self.ORDER:
            self.reports.append(CrisisReport(level=level, message=message,
                                              consensus=consensus))
        if not consensus:
            self.hibernating = True
        return self.hibernating

    def resolve(self) -> None:
        self.hibernating = False