"""کاشف‌ها (Scouts): الگوها را یافته و Proposal با Rationale می‌سازند."""

from __future__ import annotations

from typing import List

from ..models import MarketData, Proposal, Side


class Scout:
    """کاشف پایه. هر زیرکلاس یک الگو را می‌شناسد."""

    name = "scout"

    def scan(self, data: MarketData) -> Proposal | None:
        raise NotImplementedError


class TrendScout(Scout):
    name = "trend-scout"

    def scan(self, data: MarketData) -> Proposal | None:
        if data.trend not in ("up", "down"):
            return None
        side = Side.BUY if data.trend == "up" else Side.SELL
        stop = data.price * (0.98 if side == Side.BUY else 1.02)
        target = data.price * (1.04 if side == Side.BUY else 0.96)
        return Proposal(
            scout=self.name, side=side, symbol=data.symbol,
            entry=data.price, stop=stop, target=target,
            rationale=f"روند {data.trend} شناسایی شد؛ ورود در جهت روند.",
            confidence=0.6,
        )


class RangeScout(Scout):
    name = "range-scout"

    def scan(self, data: MarketData) -> Proposal | None:
        if data.trend != "range":
            return None
        side = Side.BUY if data.price < data.vwap else Side.SELL
        stop = data.price * (0.99 if side == Side.BUY else 1.01)
        target = data.vwap
        return Proposal(
            scout=self.name, side=side, symbol=data.symbol,
            entry=data.price, stop=stop, target=target,
            rationale="بازگشت به VWAP در محدوده بدون روند.",
            confidence=0.5,
        )


class VWAPScout(Scout):
    name = "vwap-scout"

    def scan(self, data: MarketData) -> Proposal | None:
        dev = abs(data.price - data.vwap) / data.vwap
        if dev < 0.005:
            return None
        side = Side.BUY if data.price < data.vwap else Side.SELL
        stop = data.price * (0.985 if side == Side.BUY else 1.015)
        return Proposal(
            scout=self.name, side=side, symbol=data.symbol,
            entry=data.price, stop=stop, target=data.vwap,
            rationale=f"انحراف {dev:.2%} از VWAP؛ بازگشت میانگین.",
            confidence=min(0.9, dev * 10),
        )


DEFAULT_SCOUTS: List[Scout] = [TrendScout(), RangeScout(), VWAPScout()]