"""Log-stream reader/store for server 2 (dashboard analyst sidecar).

Reads the single-line complete stream from BlackBird Core (NDJSON, one JSON
object per line; same schema as ``blackbird.live.log_stream``).  Keeps an
append-only file plus a persistent data tree (source → kind counts) so the
tree survives retention pruning.  Duplicate ids are rejected.

This module is standalone (stdlib only) so the sidecar folder can run alone.
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path
from typing import Any, Optional

STREAM_VERSION = 1
LEVELS = ("debug", "info", "warn", "error")
MEANINGS = ("profit", "loss", "risk", "onduty", "veto", "error", "quiet", "unknown")
MAX_ID_LEN = 96
MAX_KIND_LEN = 64
MAX_SOURCE_LEN = 48
MAX_DATA_CHARS = 4000


def _env_int(key: str, default: int) -> int:
    try:
        return int((os.environ.get(key) or "").strip() or default)
    except (TypeError, ValueError):
        return default


def keep_limit() -> int:
    """Max retained stream lines; 0 = keep all (default)."""
    return max(0, _env_int("ANALYST_STREAM_KEEP", 0))


def _iso_ms(ts: float) -> str:
    whole = int(math.floor(ts))
    ms = int(round((ts - whole) * 1000.0))
    if ms >= 1000:
        whole += 1
        ms = 0
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(whole)) + f".{ms:03d}Z"


def _meaning_for(kind: str, data: dict) -> str:
    if kind in ("trade_closed", "model_free_outcome"):
        pnl = data.get("pnl")
        if isinstance(pnl, bool) or pnl is None:
            return "unknown"
        try:
            num = float(pnl)
        except (TypeError, ValueError):
            return "unknown"
        return "profit" if num > 0 else ("loss" if num < 0 else "unknown")
    if kind == "risk":
        if data.get("halted") is True:
            return "risk"
        for used, lim in (("drawdown_pct", "drawdown_limit_pct"),
                          ("daily_loss_pct", "daily_limit_pct")):
            try:
                if data.get(used) is not None and data.get(lim) not in (None, 0):
                    if float(data[used]) / float(data[lim]) >= 0.5:
                        return "risk"
            except (TypeError, ValueError, ZeroDivisionError):
                pass
        if data.get("equity") is None and data.get("drawdown_pct") is None:
            return "quiet"
        return "onduty"
    if kind in ("engine_error", "watch_error", "error"):
        return "error"
    if kind in ("proposal_vetoed", "veto"):
        return "veto"
    if kind == "watch_quiet":
        return "quiet"
    if kind == "onduty_state":
        return "onduty" if data.get("to") else "quiet"
    if kind in ("trade_opened", "proposal_allowed", "watch_note", "advisor_call"):
        return "onduty"
    return "unknown"


def parse_line(raw: Any) -> Optional[dict]:
    """Validate one stream line (str/bytes/dict).  ``None`` = rejected."""
    obj: Any = raw
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if isinstance(raw, str):
        text = raw.strip()
        if not text or "\n" in text or "\r" in text:
            return None
        try:
            obj = json.loads(text)
        except (ValueError, TypeError):
            return None
    if not isinstance(obj, dict):
        return None
    if obj.get("v") not in (None, STREAM_VERSION):
        return None
    ident = obj.get("id")
    if not isinstance(ident, str) or not ident.strip() or len(ident) > MAX_ID_LEN:
        return None
    ts_raw = obj.get("ts")
    if isinstance(ts_raw, bool) or ts_raw is None:
        return None
    try:
        ts = float(ts_raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(ts) or ts <= 0:
        return None
    kind = obj.get("kind")
    if not isinstance(kind, str) or not kind.strip() or len(kind) > MAX_KIND_LEN:
        return None
    source = obj.get("source")
    if source is None:
        source = "core"
    if not isinstance(source, str) or not source.strip() or len(source) > MAX_SOURCE_LEN:
        return None
    level = obj.get("level")
    if level is None:
        level = "error" if kind in ("engine_error", "watch_error", "error") else "info"
    if level not in LEVELS:
        return None
    data = obj.get("data")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return None
    try:
        if len(json.dumps(data, ensure_ascii=False, default=str)) > MAX_DATA_CHARS:
            return None
    except (TypeError, ValueError):
        return None
    meaning = obj.get("meaning")
    if meaning not in MEANINGS:
        meaning = _meaning_for(kind, data)
    time_s = obj.get("time")
    if not isinstance(time_s, str) or not time_s.strip():
        time_s = _iso_ms(ts)
    return {
        "v": STREAM_VERSION,
        "id": ident.strip(),
        "ts": round(ts, 3),
        "time": time_s.strip()[:40],
        "source": source.strip(),
        "kind": kind.strip(),
        "level": level,
        "meaning": meaning,
        "data": data,
    }


def _empty_tree() -> dict:
    return {"total": 0, "sources": {}, "kinds": {}}


class StreamStore:
    """Append-only log stream + persistent source/kind data tree."""

    def __init__(self, base: Path):
        self.dir = Path(base)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "stream.jsonl"
        self.tree_path = self.dir / "stream_tree.json"
        self._ids: set[str] = set()
        self._tree: dict = _empty_tree()
        self._load()

    # ---- persistence ----
    def _load(self) -> None:
        try:
            if self.tree_path.exists():
                data = json.loads(self.tree_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    tree = _empty_tree()
                    tree["total"] = int(data.get("total") or 0)
                    for key in ("sources", "kinds"):
                        part = data.get(key)
                        if isinstance(part, dict):
                            tree[key] = {
                                str(a): {str(b): int(c) for b, c in inner.items() if isinstance(inner, dict)}
                                if key == "sources" else int(inner)
                                for a, inner in part.items()
                            }
                    self._tree = tree
        except (OSError, ValueError, TypeError):
            self._tree = _empty_tree()
        try:
            if self.path.exists():
                with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                    for raw in fh:
                        rec = parse_line(raw)
                        if rec is not None:
                            self._ids.add(rec["id"])
        except OSError:
            pass

    def _save_tree(self) -> None:
        try:
            tmp = self.tree_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._tree, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.tree_path)
        except OSError:
            pass

    def _count(self, rec: dict, delta: int = 1) -> None:
        tree = self._tree
        tree["total"] = max(0, int(tree.get("total", 0)) + delta)
        src = tree["sources"].setdefault(rec["source"], {})
        src[rec["kind"]] = max(0, int(src.get(rec["kind"], 0)) + delta)
        kinds = tree["kinds"]
        kinds[rec["kind"]] = max(0, int(kinds.get(rec["kind"], 0)) + delta)

    def _prune(self) -> None:
        cap = keep_limit()
        if cap <= 0:
            return
        rows = self.read_lines(limit=None)
        if len(rows) <= cap:
            return
        keep = rows[-cap:]
        try:
            tmp = self.path.with_suffix(".tmp")
            with tmp.open("w", encoding="utf-8") as fh:
                for rec in keep:
                    fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str) + "\n")
            tmp.replace(self.path)
        except OSError:
            return
        self._ids = {rec["id"] for rec in keep}

    # ---- writes ----
    def append_lines(self, raw_lines: Any) -> int:
        """Accept canonical lines (str/dict) or a list of them; returns accepted."""
        if isinstance(raw_lines, (str, bytes, bytearray, dict)):
            raw_lines = [raw_lines]
        if not isinstance(raw_lines, list):
            return 0
        accepted = 0
        to_write: list[dict] = []
        for raw in raw_lines[:500]:
            rec = parse_line(raw)
            if rec is None or rec["id"] in self._ids:
                continue
            self._ids.add(rec["id"])
            to_write.append(rec)
            self._count(rec, 1)
            accepted += 1
        if not to_write:
            return 0
        try:
            with self.path.open("a", encoding="utf-8") as fh:
                for rec in to_write:
                    fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str) + "\n")
        except OSError:
            for rec in to_write:
                self._count(rec, -1)
                self._ids.discard(rec["id"])
            return 0
        self._save_tree()
        self._prune()
        return accepted

    # ---- reads ----
    def read_lines(self, limit: Optional[int] = None) -> list[dict]:
        rows: list[dict] = []
        try:
            if not self.path.exists():
                return []
            with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    rec = parse_line(raw)
                    if rec is not None:
                        rows.append(rec)
        except OSError:
            return []
        if limit:
            return rows[-max(1, int(limit)):]
        return rows

    def count(self) -> int:
        return len(self.read_lines(limit=None))

    def tree(self) -> dict:
        return {
            "total": int(self._tree.get("total", 0)),
            "sources": {k: dict(v) for k, v in self._tree.get("sources", {}).items()},
            "kinds": dict(self._tree.get("kinds", {})),
        }


__all__ = ["StreamStore", "parse_line", "keep_limit", "MEANINGS", "STREAM_VERSION"]
