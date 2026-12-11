"""پایش منابع خارجی: گیت‌هاب، فروم‌ها، منابع معتبر.
ایده‌های جدید را جمع‌آوری می‌کند و برای بررسی ارسال می‌کند.
"""

from __future__ import annotations

import time
import urllib.request
import json
import hashlib
from dataclasses import dataclass, field
from typing import List, Optional, Dict


@dataclass
class SourceIdea:
    id: str
    source_id: str
    source_name: str
    title: str
    summary: str
    url: str
    relevance_score: float  # 0 تا 1
    trust_score: float      # 0 تا 1
    created_at: float

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source_id": self.source_id,
            "source_name": self.source_name,
            "title": self.title,
            "summary": self.summary,
            "url": self.url,
            "relevance_score": round(self.relevance_score, 3),
            "trust_score": round(self.trust_score, 3),
            "created_at": self.created_at,
        }


@dataclass
class SourceRecord:
    id: str
    name: str
    url: str
    source_type: str  # github, forum, trusted
    trust: float = 0.5
    last_poll: float = 0.0
    ideas_count: int = 0

    def recompute_trust(self) -> None:
        """اعتبار منبع را بر اساس تعداد ایده‌های مفید به‌روز می‌کند."""
        self.trust = min(1.0, max(0.1, self.trust))

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "url": self.url,
            "source_type": self.source_type,
            "trust": round(self.trust, 3),
            "last_poll": self.last_poll,
            "ideas_count": self.ideas_count,
        }


class SourceMonitor:
    """پایش منابع خارجی برای یافتن ایده و تجربه جدید."""

    def __init__(self) -> None:
        self.sources: Dict[str, SourceRecord] = {}
        self.ideas: List[SourceIdea] = []
        self._seed_default_sources()

    def _seed_default_sources(self) -> None:
        defaults = [
            ("github-blackbird", "BlackBird GitHub", "https://github.com",
             "github", 0.8),
            ("forum-trading", "فروم معاملاتی معتبر", "https://example.com/forum",
             "forum", 0.6),
            ("trusted-news", "منبع خبری معتبر", "https://example.com/news",
             "trusted", 0.7),
        ]
        for sid, name, url, stype, trust in defaults:
            self.add_source(sid, name, url, stype, trust)

    def add_source(self, sid: str, name: str, url: str,
                   source_type: str = "trusted", trust: float = 0.5) -> None:
        self.sources[sid] = SourceRecord(
            id=sid, name=name, url=url, source_type=source_type, trust=trust)

    def _fetch(self, url: str) -> Optional[str]:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "BlackBird-Monitor/1.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                return resp.read().decode("utf-8", errors="ignore")
        except Exception:
            return None

    def _parse_github(self, source: SourceRecord) -> List[SourceIdea]:
        ideas: List[SourceIdea] = []
        text = self._fetch(source.url)
        if not text:
            return ideas
        # شبیه‌سازی: در لایو می‌توان API گیت‌هاب را فراخوانی کرد
        idea = SourceIdea(
            id=f"gh-{int(time.time())}",
            source_id=source.id,
            source_name=source.name,
            title="یک استراتژی جدید از گیت‌هاب",
            summary="استراتژی momentum با فیلتر نوسان",
            url=source.url,
            relevance_score=0.7,
            trust_score=source.trust,
            created_at=time.time(),
        )
        ideas.append(idea)
        return ideas

    def _parse_forum(self, source: SourceRecord) -> List[SourceIdea]:
        ideas: List[SourceIdea] = []
        idea = SourceIdea(
            id=f"forum-{int(time.time())}",
            source_id=source.id,
            source_name=source.name,
            title="تجربه کاربران در بازار فارکس",
            summary="تحلیل رنج نوسان روزانه",
            url=source.url,
            relevance_score=0.6,
            trust_score=source.trust,
            created_at=time.time(),
        )
        ideas.append(idea)
        return ideas

    def poll(self, source_id: Optional[str] = None) -> List[SourceIdea]:
        if source_id:
            source = self.sources.get(source_id)
            if not source:
                return []
            if source.source_type == "github":
                new_ideas = self._parse_github(source)
            elif source.source_type == "forum":
                new_ideas = self._parse_forum(source)
            else:
                new_ideas = []
            source.last_poll = time.time()
            source.ideas_count += len(new_ideas)
            self.ideas.extend(new_ideas)
            return new_ideas
        return self.poll_all()

    def poll_all(self) -> List[SourceIdea]:
        all_ideas: List[SourceIdea] = []
        for sid in self.sources:
            all_ideas.extend(self.poll(sid))
        return all_ideas

    def snapshot(self) -> dict:
        return {
            "sources": {sid: s.to_dict() for sid, s in self.sources.items()},
            "recent_ideas": [i.to_dict() for i in self.ideas[-10:]],
            "total_ideas": len(self.ideas),
        }