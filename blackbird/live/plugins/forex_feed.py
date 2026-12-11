"""پلاگین جای فید فارکس — اتصال واقعی در feeds.FrankfurterFeed است.

این پلاگین فقط یک اسلات آگاه از فارکس است: ریسک را تغییر نمی‌دهد (۱.۰)
و هیچ سفارشی ثبت نمی‌کند. ثبت آن فقط وقتی نماد فارکس انتخاب شده باشد
انجام می‌شود (register_defaults در plugins/__init__.py).
"""
from __future__ import annotations

from . import PluginBase, PluginManifest


class ForexFeedPlugin(PluginBase):
    """اسلات فارکس: بدون اثر روی ریسک؛ فید واقعی مرجع از FrankfurterFeed می‌آید."""

    manifest = PluginManifest(
        name="forex-feed",
        version="0.1.0",
        api_version=1,
        description="Forex reference-feed (Frankfurter) slot. Daily reference rates, Paper only.",
        permissions=["data"],
        priority=60,
    )

    def risk_overlay(self, symbol: str, price: float) -> float:
        return 1.0

    def on_report(self):
        return "forex-feed: Frankfurter reference slot (daily rates, paper only, no live broker)"
