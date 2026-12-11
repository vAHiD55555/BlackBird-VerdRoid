"""واحد اجرا / Broker شبیه‌سازی‌شده (ترجیحاً Maker)."""

from __future__ import annotations

from ..models import Order, Side


class ExecutionUnit:
    """سفارش را شبیه‌سازی می‌کند؛ تأخیر و لغزش را مدل می‌کند."""

    def __init__(self, maker_fee: float = 0.0002, taker_fee: float = 0.0006,
                 base_latency_ms: float = 12.0) -> None:
        self.maker_fee = maker_fee
        self.taker_fee = taker_fee
        self.base_latency_ms = base_latency_ms

    def submit(self, order: Order) -> Order:
        # شبیه‌سازی: سفارش Maker با احتمال بالا پر می‌شود.
        order.maker = order.maker
        order.filled = True
        fee = self.maker_fee if order.maker else self.taker_fee
        order.slippage = fee
        return order

    def latency(self, load: float = 0.0) -> float:
        """JEV (Execution Vector): تأخیر برحسب میلی‌ثانیه."""
        return self.base_latency_ms * (1.0 + max(0.0, load))