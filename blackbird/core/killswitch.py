"""قفل اضطراری (Kill Switch) — مستقیم به سرمایه وصل است.

یک منبع حقیقت: `Account.halted`. هیچ لایه‌ای نمی‌تواند آن را دور بزند.
"""

from __future__ import annotations

from ..models import Account


class KillSwitch:
    """در صورت عبور از حد ضرر روزانه یا دراوداون کل، فعالیت را متوقف می‌کند."""

    def __init__(self, account: Account) -> None:
        self.account = account

    def update_equity(self, equity: float) -> None:
        a = self.account
        a.equity = float(equity)
        if a.peak_equity <= 0:
            a.peak_equity = a.equity
        if a.start_of_day_equity <= 0:
            a.start_of_day_equity = a.equity
        a.peak_equity = max(a.peak_equity, a.equity)
        self._check()

    def _check(self) -> None:
        a = self.account
        if a.start_of_day_equity <= 0 or a.peak_equity <= 0:
            return
        daily_loss = (a.start_of_day_equity - a.equity) / a.start_of_day_equity
        total_loss = (a.peak_equity - a.equity) / a.peak_equity
        if daily_loss >= a.daily_loss_limit or total_loss >= a.total_loss_limit:
            a.halted = True

    @property
    def active(self) -> bool:
        return self.account.halted

    def halt(self) -> None:
        self.account.halted = True

    def reset_day(self, equity: float) -> None:
        """آغاز روز جدید: خط پایهٔ ضرر روزانه صفر می‌شود (دراوداون باقی است)."""
        self.account.start_of_day_equity = float(equity)
        self.account.equity = float(equity)
        self.account.trades_today = 0
        self.account.consecutive_losses = 0
        self.account.cooldown_until = 0.0
        self.account.halted = False
