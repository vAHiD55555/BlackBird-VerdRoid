"""ژورنال دیسکی — همان زنجیرهٔ Hash، اما append-only روی فایل.

هر هسته ژورنال خودش را دارد: var/journal/<core>.jsonl
 صحت کل زنجیره با verify() قابل بررسی است (ممیزی آینده).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List

from ..evolution.journal import Journal
from ..models import JournalEntry
from .config import LiveConfig


class DiskJournal:
    def __init__(self, cfg: LiveConfig, core: str) -> None:
        self.cfg = cfg
        self.core = core
        self.path: Path = cfg.var_dir / "journal" / f"{core}.jsonl"
        self.journal = Journal()
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        for line_number, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                raise RuntimeError(f"Journal corruption: blank record at line {line_number}")
            try:
                d = json.loads(line)
                self.journal.entries.append(JournalEntry(
                    index=int(d["index"]), kind=str(d["kind"]),
                    payload=str(d["payload"]), prev_hash=str(d["prev_hash"]),
                    hash=str(d["hash"])))
            except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                raise RuntimeError(f"Journal corruption at line {line_number}") from exc
        if not self.journal.verify():
            raise RuntimeError(f"Journal hash chain verification failed: {self.path}")

    def append(self, kind: str, payload: dict) -> JournalEntry:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        entry = self.journal.append(kind, payload)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"index": entry.index, "kind": entry.kind,
                                 "payload": entry.payload,
                                 "prev_hash": entry.prev_hash,
                                 "hash": entry.hash}, ensure_ascii=False) + "\n")
        return entry

    def verify(self) -> bool:
        return self.journal.verify()

    def count(self) -> int:
        return len(self.journal.entries)

    def tail(self, n: int = 30) -> List[dict]:
        return self.journal.tolist()[-n:]