"""قرارداد بروکر — هر پیاده‌سازی (کاغذی/واقعی) همین واسط را دارد."""

from __future__ import annotations

from typing import Optional, Protocol

from ...models import Order


class Broker(Protocol):
    name: str
    live: bool

    def available(self) -> float:
        """ موجودی قابل استفاده (quote). """

    def equity(self, mark: float) -> float:
        """ کل سرمایه با قیمت مارک. """

    def position(self) -> Optional[dict]:
        """ پوزیشن باز: {qty, entry, opened} یا None. """

    def submit(self, order: Order) -> Order:
        """ ثبت سفارش (Maker ترجیحی) و اجرای شبیه/واقعی. """

    def close(self, qty: float, mark: float, reason: str) -> float:
        """ بستن پوزیشن و پرداخت سود/زیان (برحسب quote). """