"""Witness — واحد Read-only که قیمت‌ها را از منابع مستقل چک می‌کند."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class WitnessResult:
    ok: bool
    spread: float
    detail: str


class Witness:
    """قیمت ورودی/خروجی را از دو منبع مستقل (مثل Bybit و Binance) مقایسه می‌کند."""

    def __init__(self, max_spread: float = 0.003) -> None:
        self.max_spread = max_spread   # ۰.۳٪
        self._last_price: float | None = None
        self._last_source: str = "internal"

    def verify(self, price_a: float, price_b: float) -> WitnessResult:
        spread = abs(price_a - price_b) / max(1e-9, price_a)
        ok = spread <= self.max_spread
        return WitnessResult(ok=ok, spread=spread,
                             detail=f"spread={spread:.4f} {'OK' if ok else 'تجاوز'}.")

    def price(self, symbol: str) -> dict | None:
        """قیمت مرجع از منبع دوم (شاهد). در حالت سنتیک، همان قیمت داخلی است."""
        if self._last_price is None:
            return None
        return {"price": self._last_price, "source": self._last_source}

    def set_price(self, price: float, source: str = "witness") -> None:
        """تنظیم قیمت مرجع (برای تست/شبیه‌سازی منبع دوم)."""
        self._last_price = float(price)
        self._last_source = source