"""زنجیره ژورنال با Hash (append-only) برای ممیزی آینده."""

from __future__ import annotations

import hashlib
import json
from typing import List

from ..models import JournalEntry


class Journal:
    """تمام تصمیمات/رأی‌ها/مشاهدات را غیرقابل تغییر ثبت می‌کند."""

    GENESIS = "0" * 64

    def __init__(self) -> None:
        self.entries: List[JournalEntry] = []

    def append(self, kind: str, payload: dict) -> JournalEntry:
        prev_hash = self.entries[-1].hash if self.entries else self.GENESIS
        index = len(self.entries)
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        raw = f"{index}|{kind}|{body}|{prev_hash}".encode("utf-8")
        h = hashlib.sha256(raw).hexdigest()
        entry = JournalEntry(index=index, kind=kind,
                             payload=body, prev_hash=prev_hash, hash=h)
        self.entries.append(entry)
        return entry

    def verify(self) -> bool:
        prev = self.GENESIS
        for e in self.entries:
            if e.prev_hash != prev:
                return False
            raw = f"{e.index}|{e.kind}|{e.payload}|{e.prev_hash}".encode("utf-8")
            if hashlib.sha256(raw).hexdigest() != e.hash:
                return False
            prev = e.hash
        return True

    def tolist(self) -> List[dict]:
        """خروجی JSON-serializable برای داشبورد/API."""
        return [{"index": e.index, "kind": e.kind, "payload": e.payload,
                 "prev_hash": e.prev_hash, "hash": e.hash}
                for e in self.entries]