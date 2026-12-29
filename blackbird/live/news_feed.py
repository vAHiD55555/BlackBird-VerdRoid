"""Standalone news feed reader: fetch RSS/Atom, dedupe, write small JSONL.

No keys. The dashboard never fetches feeds; it only reads the JSONL/status
files written by scripts/run_feed_news.py.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable, Iterable, List, Optional

DEFAULT_FEEDS = (
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "https://cointelegraph.com/rss",
)
_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


def iso_utc(ts: Optional[float] = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ",
                         time.gmtime(float(ts if ts is not None else time.time())))


def _text(value) -> str:
    if value is None:
        return ""
    raw = str(value)
    raw = _TAG_RE.sub(" ", raw)
    return _SPACE_RE.sub(" ", html.unescape(raw)).strip()


def _local(tag: str) -> str:
    return str(tag or "").split("}", 1)[-1].lower()


def _child_text(node, names) -> str:
    for child in list(node):
        if _local(child.tag) in names:
            return _text(child.text)
    return ""


def _child_attr(node, names, attr="href") -> str:
    for child in list(node):
        if _local(child.tag) in names:
            val = child.get(attr) or child.text
            if val:
                return str(val).strip()
    return ""


def item_id(source: str, title: str, link: str = "") -> str:
    basis = f"{source}|{title.strip().lower()}|{link.strip()}"
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]


def parse_feed(text: str, source: str, url: str = "",
               fetched_at: Optional[float] = None) -> List[dict]:
    """Parse RSS 2.0 or Atom XML into normalized news items."""
    fetched_at = float(fetched_at if fetched_at is not None else time.time())
    if not text or not text.strip():
        return []
    try:
        root = ET.fromstring(text.strip())
    except ET.ParseError:
        return []
    source_name = source or url
    items: List[dict] = []
    # RSS: rss/channel/item ; Atom: feed/entry
    nodes = []
    if _local(root.tag) == "rss":
        for node in root.iter():
            if _local(node.tag) == "item":
                nodes.append(node)
                continue
            if _local(node.tag) == "channel":
                title = _child_text(node, ("title",))
                if title:
                    source_name = title
    elif _local(root.tag) == "feed":
        title = _child_text(root, ("title",))
        if title:
            source_name = title
        nodes = [n for n in root.iter() if _local(n.tag) == "entry"]
    else:
        nodes = [n for n in root.iter() if _local(n.tag) == "item"]
    for node in nodes:
        title = _child_text(node, ("title",))
        if not title:
            continue
        summary = _child_text(node, ("description", "summary", "content"))
        link = _child_attr(node, ("link",), "href") or _child_text(node, ("link",))
        published = (_child_text(node, ("pubdate", "published", "updated", "date")))
        items.append({
            "id": item_id(source_name, title, link),
            "title": title[:300],
            "summary": summary[:600],
            "source": source_name[:120],
            "source_url": url,
            "url": link[:500],
            "published_at": published[:80],
            "fetched_at": iso_utc(fetched_at),
            "fetched_at_ts": fetched_at,
        })
    return items


# Common alias for callers/tests.
parse_rss = parse_feed


def read_jsonl(path: Path) -> List[dict]:
    out: List[dict] = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except (ValueError, json.JSONDecodeError):
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def write_jsonl(path: Path, items: Iterable[dict]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
    os.replace(tmp, path)


def dedupe_items(existing: Iterable[dict], incoming: Iterable[dict],
                 max_items: int = 200) -> tuple[List[dict], int]:
    """Merge newest first, drop duplicate ids and duplicate titles."""
    seen_ids = set()
    seen_titles = set()
    merged: List[dict] = []
    for item in list(incoming)[::-1] + list(existing):
        if not isinstance(item, dict):
            continue
        title = _text(item.get("title")).lower()
        iid = str(item.get("id") or item_id(str(item.get("source") or ""),
                                             title, str(item.get("url") or "")))
        if not title or iid in seen_ids or title in seen_titles:
            continue
        seen_ids.add(iid)
        seen_titles.add(title)
        row = dict(item)
        row["id"] = iid
        merged.append(row)
        if len(merged) >= max(1, int(max_items)):
            break
    added = max(0, len(merged) - min(len(merged), len([i for i in existing if isinstance(i, dict)])))
    # More precise count of incoming ids that were not already present.
    existing_ids = {str(i.get("id") or "") for i in existing if isinstance(i, dict)}
    existing_titles = {_text(i.get("title")).lower() for i in existing if isinstance(i, dict)}
    new_count = 0
    for item in incoming:
        if not isinstance(item, dict):
            continue
        iid = str(item.get("id") or item_id(str(item.get("source") or ""),
                                             _text(item.get("title")),
                                             str(item.get("url") or "")))
        title = _text(item.get("title")).lower()
        if title and iid not in existing_ids and title not in existing_titles:
            new_count += 1
    return merged, new_count


def default_feeds() -> List[str]:
    raw = (os.environ.get("BLACKBIRD_NEWS_FEEDS") or "").strip()
    if raw:
        return [u.strip() for u in re.split(r"[,\s]+", raw) if u.strip()]
    return list(DEFAULT_FEEDS)


def _fetch_text(url: str, timeout: float = 8.0) -> str:
    req = urllib.request.Request(url, method="GET")
    req.add_header("User-Agent", "BlackBird-NewsFeed/1.0 (+rss)")
    req.add_header("Accept", "application/rss+xml, application/atom+xml, application/xml, text/xml")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(2_000_000)
    return raw.decode("utf-8", "replace")


class NewsFeedReader:
    def __init__(self, feeds: Optional[List[str]] = None,
                 state_path: Optional[Path] = None,
                 timeout: float = 8.0,
                 fetch_text: Optional[Callable[[str, float], str]] = None,
                 clock: Optional[Callable[[], float]] = None,
                 max_items: int = 200) -> None:
        self.feeds = list(feeds) if feeds is not None else default_feeds()
        self.state_path = Path(state_path or (Path("var") / "news_feed.jsonl"))
        self.timeout = float(timeout)
        self.fetch_text = fetch_text or _fetch_text
        self.clock = clock or time.time
        self.max_items = int(max_items)

    def refresh(self) -> dict:
        now = float(self.clock())
        existing = read_jsonl(self.state_path)
        incoming: List[dict] = []
        errors: List[dict] = []
        ok_sources: List[str] = []
        for url in self.feeds:
            try:
                text = self.fetch_text(url, self.timeout)
                items = parse_feed(text, source="", url=url, fetched_at=now)
                if items:
                    incoming.extend(items)
                    ok_sources.append(items[0].get("source") or url)
                else:
                    errors.append({"url": url, "error": "empty or invalid feed"})
            except Exception as exc:  # one bad source must not stop the rest
                errors.append({"url": url, "error": f"{type(exc).__name__}: {exc}"})
        merged, new_count = dedupe_items(existing, incoming, self.max_items)
        if incoming:
            write_jsonl(self.state_path, merged)
        return {
            "ok": bool(ok_sources) or (not self.feeds),
            "fetched_at": now,
            "items": merged,
            "total": len(merged),
            "new_items": new_count,
            "sources": ok_sources,
            "errors": errors,
        }
