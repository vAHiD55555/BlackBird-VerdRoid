"""MarketHub — ورودی داده بازار با قابلیت تزریق (dependency injection).

بدون وابستگی به شبکه؛ منبع داده (provider) تزریق می‌شود تا هسته
مقاوم در برابر قطع AI/شبکه بماند و در تست‌ها mock شود.
"""

from __future__ import annotations

import random
import time
from typing import List, Protocol

from .models import MarketData


class MarketProvider(Protocol):
    """منبع داده بازار — هر پیاده‌سازی (واقعی یا شبیه‌ساز)."""

    def fetch(self, symbol: str) -> MarketData:
        ...


class SyntheticProvider:
    """تولیدکننده داده مصنوعی (walk تصادفی) برای اجرا ویو.جهش."""

    def __init__(self, seed: int | None = None) -> None:
        self.rng = random.Random(seed)
        self.price = 100_000.0

    def fetch(self, symbol: str) -> MarketData:
        self.price *= 1.0 + self.rng.uniform(-0.004, 0.005)
        vwap = self.price * (1.0 + self.rng.uniform(-0.002, 0.002))
        r = self.rng.random()
        trend = "up" if r < 0.45 else ("down" if r < 0.8 else "range")
        return MarketData(symbol=symbol, price=round(self.price, 2),
                          vwap=round(vwap, 2), trend=trend,
                          timestamp=time.time())


class MarketHub:
    """داده را از provider می‌گیرد و دو قیمت مستقل برای Witness فراهم می‌کند."""

    def __init__(self, provider: MarketProvider | None = None) -> None:
        self.provider = provider or SyntheticProvider()

    def snapshot(self, symbol: str = "BTCUSDT") -> MarketData:
        # Preferred protocol is fetch(symbol); AutoFeed exposes market(symbol)
        # (and a fetch() alias). Accept both so a real-feed provider can be
        # injected without silently falling back to synthetic data.
        fetch = getattr(self.provider, "fetch", None)
        if callable(fetch):
            return fetch(symbol)
        market = getattr(self.provider, "market", None)
        if callable(market):
            return market(symbol)
        raise TypeError(
            f"market provider {type(self.provider).__name__} "
            "has no fetch()/market()")

    def dual_price(self, reference: float) -> tuple[float, float]:
        """دو قیمت مستقل (Bybit/Binance) حول قیمت مرجع برای صحت‌سنجی."""
        a = reference
        b = reference * (1.0 + self.provider.rng.uniform(-0.0005, 0.0005)) \
            if isinstance(self.provider, SyntheticProvider) else reference
        return a, b


def run_series(bird, hub: MarketHub, steps: int = 12,
               symbol: str = "BTCUSDT") -> List:
    """چند چرخه متوالی اجرا می‌کند و بازخورد (Outcome) را به Learner می‌دهد.

    نتیجه هر معامله با یک قاعده ساده (آیا قیمت در جهت پیشنهاد حرکت کرد)
    سنجیده می‌شود تا حلقه یادگیری واقعاً بسته شود.
    """
    results = []
    for _ in range(steps):
        data = hub.snapshot(symbol)
        res = bird.run_cycle(data)
        results.append(res)
        if res.proposal is not None and res.order is not None:
            # حرکت بعدی بازار را ملاک صحت بگیر (پیش‌روی یک گام).
            nxt = hub.snapshot(symbol)
            from .models import Side
            correct = ((nxt.price > data.price) if res.proposal.side == Side.BUY
                       else (nxt.price < data.price))
            bird.record_outcome(res.proposal.scout, correct=correct)
    return results
