"""تحلیل فرصت‌های سرمایه‌گذاری — پیش‌بینی و امتیاز شانس هر نماد."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class Opportunity:
    symbol: str
    score: float          # ۰ تا ۱۰۰
    regime: str           # trend / range / toxic
    direction: str        # up / down / neutral
    reason: str
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {"symbol": self.symbol, "score": round(self.score, 1),
                "regime": self.regime, "direction": self.direction,
                "reason": self.reason, "ts": self.ts}


class OpportunityScanner:
    """رصد بازارها و رتبه‌بندی شانس سرمایه‌گذاری."""

    def __init__(self, feed=None) -> None:
        self.feed = feed
        self._cache: dict[str, Opportunity] = {}

    def score_symbol(self, symbol: str, candles: Optional[list] = None) -> Opportunity:
        if candles is None and self.feed is not None:
            try:
                candles = self.feed.candles(symbol, "5", 120)
            except Exception:
                candles = None
        if not candles or len(candles) < 20:
            return Opportunity(symbol, 0.0, "unknown", "neutral", "دادهٔ کافی نیست")

        closes = [c.close for c in candles]
        atrs = [c.high - c.low for c in candles[-14:]]
        atr_pct = (sum(atrs) / len(atrs)) / closes[-1] if closes[-1] else 0.0

        # رژیم
        if atr_pct > 0.03:
            regime = "toxic"
        elif atr_pct < 0.008:
            regime = "range"
        else:
            regime = "trend"

        # روند با EMA سریع/کند
        fast = sum(closes[-12:]) / 12
        slow = sum(closes[-48:]) / 48 if len(closes) >= 48 else sum(closes) / len(closes)
        direction = "up" if fast > slow * 1.001 else "down" if fast < slow * 0.999 else "neutral"

        # امتیاز: رژیم trend + روند مشخص + نوسان سالم
        score = 50.0
        if regime == "trend":
            score += 25
        elif regime == "toxic":
            score -= 30
        if direction != "neutral":
            score += 15
        if 0.008 <= atr_pct <= 0.03:
            score += 10
        score = max(0.0, min(100.0, score))

        reason = f"رژیم {regime}، روند {direction}، نوسان {atr_pct:.2%}"
        opp = Opportunity(symbol, score, regime, direction, reason)
        self._cache[symbol] = opp
        return opp

    def scan(self, symbols: List[str]) -> List[Opportunity]:
        out = [self.score_symbol(s) for s in symbols]
        out.sort(key=lambda o: o.score, reverse=True)
        return out

    def snapshot(self, symbols: Optional[List[str]] = None) -> dict:
        syms = symbols or list(self._cache.keys()) or ["BTCUSDT"]
        opps = self.scan(syms)
        return {
            "opportunities": [o.to_dict() for o in opps],
            "best": opps[0].to_dict() if opps else None,
        }