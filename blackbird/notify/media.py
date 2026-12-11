"""رسانه و خبر — واحد شنود برای انگریبرد.

هدف: اشراف حداکثری به بازارها و حواشی مربوطه.
- ثبت منابع خبری با اعتبار (trust) و ارزش (value)
- رتبه‌بندی مداوم منابع
- شنود خبرهای مربوط به بازار (سنتتیک/لایو)
- هشدار به انگریبرد و سازمان در صورت خبر مهم
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Optional

from ..security.sanitize import sanitize_title, sanitize_text, UnsafeContent


@dataclass
class NewsSource:
    """یک منبع خبری با شاخص‌های اعتبار و ارزش."""
    id: str
    name: str
    url: str
    category: str = "market"          # market / macro / legal / social
    trust: float = 0.5                # ۰ تا ۱ — اعتبار
    value: float = 0.5                # ۰ تا ۱ — ارزش برای سازمان
    weight: float = 1.0               # وزن محاسبه شده (trust * value)
    last_seen: float = 0.0
    hits: int = 0

    def recompute_weight(self) -> None:
        self.weight = round(max(0.0, min(1.0, self.trust)) * max(0.0, min(1.0, self.value)), 3)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "url": self.url,
            "category": self.category,
            "trust": self.trust,
            "value": self.value,
            "weight": self.weight,
            "last_seen": self.last_seen,
            "hits": self.hits,
        }


@dataclass
class NewsItem:
    """یک خبر شنونده‌شده."""
    id: str
    source_id: str
    title: str
    text: str
    ts: float
    market_impact: float = 0.0        # ۰ تا ۱ — اثر بر بازار
    category: str = "market"
    acknowledged: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source_id": self.source_id,
            "title": self.title,
            "text": self.text,
            "ts": self.ts,
            "market_impact": self.market_impact,
            "category": self.category,
            "acknowledged": self.acknowledged,
        }


class MediaMonitor:
    """شنود خبر و رتبه‌بندی منابع برای انگریبرد."""

    def __init__(self) -> None:
        self.sources: dict[str, NewsSource] = {}
        self.items: list[NewsItem] = []
        self.max_items = 500          # محدودیت سخت (از ۲۰۰ به ۵۰۰)
        self._seed_default_sources()

    # ---------- منابع ----------
    def _seed_default_sources(self) -> None:
        defaults = [
            ("src-coindesk", "CoinDesk", "https://www.coindesk.com", "market", 0.7, 0.6),
            ("src-cointelegraph", "Cointelegraph", "https://cointelegraph.com", "market", 0.65, 0.55),
            ("src-bloomberg", "Bloomberg", "https://www.bloomberg.com", "macro", 0.85, 0.8),
            ("src-reuters", "Reuters", "https://www.reuters.com", "macro", 0.9, 0.75),
            ("src-bybit-ann", "Bybit Announcements", "https://announcements.bybit.com", "market", 0.75, 0.7),
            ("src-forexfactory", "ForexFactory", "https://www.forexfactory.com", "macro", 0.7, 0.65),
        ]
        for sid, name, url, cat, trust, value in defaults:
            s = NewsSource(id=sid, name=name, url=url, category=cat, trust=trust, value=value)
            s.recompute_weight()
            self.sources[sid] = s

    def add_source(self, sid: str, name: str, url: str, category: str = "market",
                   trust: float = 0.5, value: float = 0.5) -> NewsSource:
        s = NewsSource(id=sid, name=name, url=url, category=category, trust=trust, value=value)
        s.recompute_weight()
        self.sources[sid] = s
        return s

    def update_trust(self, sid: str, trust: float) -> bool:
        if sid not in self.sources:
            return False
        self.sources[sid].trust = max(0.0, min(1.0, trust))
        self.sources[sid].recompute_weight()
        return True

    def update_value(self, sid: str, value: float) -> bool:
        if sid not in self.sources:
            return False
        self.sources[sid].value = max(0.0, min(1.0, value))
        self.sources[sid].recompute_weight()
        return True

    # ---------- شنود خبر ----------
    def ingest(self, source_id: str, title: str, text: str,
               market_impact: float = 0.0, category: str = "market") -> NewsItem:
        """خبر را ingest می‌کند؛ اگر نامعتبر باشد، استثنا می‌دهد."""
        if source_id not in self.sources:
            raise KeyError(f"source {source_id} not registered")

        # پاک‌سازی امنیتی — اگر خطرناک بود، کل خبر رد می‌شود
        try:
            clean_title = sanitize_title(title)
            clean_text = sanitize_text(text)
        except UnsafeContent:
            raise UnsafeContent(f"خبر مشکوک از {source_id} — رد شد")

        if not clean_title:
            raise UnsafeContent(f"خبر خالی از {source_id} — رد شد")

        src = self.sources[source_id]
        src.last_seen = time.time()
        src.hits += 1
        nid = hashlib.sha256(f"{source_id}:{clean_title}:{time.time()}".encode()).hexdigest()[:16]
        item = NewsItem(
            id=nid, source_id=source_id, title=clean_title, text=clean_text,
            ts=time.time(), market_impact=max(0.0, min(1.0, market_impact)), category=category,
        )
        self.items.append(item)
        if len(self.items) > self.max_items:
            self.items = self.items[-self.max_items:]
        return item

    def synthetic_pulse(self, symbol: str = "BTCUSDT", price: float = 100000.0) -> Optional[NewsItem]:
        """تولید یک خبر سنتتیک برای تست/شکل‌دهی (بدن expert برای لایو جایگزین می‌شود)."""
        import random
        rng = random.Random(int(time.time()) // 3600)
        sid = rng.choice(list(self.sources.keys()))
        templates = [
            (f"{symbol} شکست مرز {price:,.0f} دلار", 0.4),
            (f"نحوه واکنش {symbol} به خبر macro", 0.2),
            (f"هشدار نوسان در {symbol}", 0.6),
            (f"حجم معاملات {symbol} افزایش یافت", 0.3),
        ]
        title, impact = rng.choice(templates)
        return self.ingest(sid, title, f"خبر شنونده‌شده برای {symbol} با قیمت {price:,.0f}.", impact, "market")

    # ---------- رتبه‌بندی ----------
    def ranked_sources(self) -> list[NewsSource]:
        return sorted(self.sources.values(), key=lambda s: s.weight, reverse=True)

    def top_sources(self, n: int = 5) -> list[NewsSource]:
        return self.ranked_sources()[:n]

    # ----------snapshot ----------
    def snapshot(self) -> dict:
        recent = [it.to_dict() for it in self.items[-10:]]
        return {
            "sources": [s.to_dict() for s in self.ranked_sources()],
            "recent": recent,
            "total_items": len(self.items),
            "top_source": self.top_sources(1)[0].to_dict() if self.sources else None,
        }
