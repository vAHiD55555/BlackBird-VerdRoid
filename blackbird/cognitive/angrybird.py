"""AngryBird — واحد تهاجمی در حال بلوغ با سیستم امتیازدهی."""

from __future__ import annotations

from ..models import MarketData, Proposal, Side


class AngryBird:
    """پیش‌بینی شبیخون بازار. با رسیدن امتیاز به ۷۵٪ بالغ می‌شود و
    حق رأی در شورا پیدا می‌کند."""

    MATURITY_THRESHOLD = 75.0

    def __init__(self) -> None:
        self.score = 0.0
        self.mature = False

    def predict(self, data: MarketData) -> Proposal | None:
        # شبیخون: حرکت تند خلاف روند جاری.
        if data.trend == "up":
            side = Side.SELL
        elif data.trend == "down":
            side = Side.BUY
        else:
            return None
        stop = data.price * (1.01 if side == Side.SELL else 0.99)
        target = data.price * (0.97 if side == Side.SELL else 1.03)
        return Proposal(
            scout="angry-bird", side=side, symbol=data.symbol,
            entry=data.price, stop=stop, target=target,
            rationale="پیش‌بینی شبیخون بازار (بازگشت ناگهانی).",
            confidence=0.55,
        )

    def reward(self, points: float) -> None:
        if self.mature:
            return
        self.score = max(0.0, min(100.0, self.score + points))
        if self.score >= self.MATURITY_THRESHOLD:
            self.mature = True

    @property
    def voting_right(self) -> bool:
        return self.mature