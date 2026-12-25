"""Single-line complete log stream for BlackBird Core (server 1).

Every important core event (trade open/close, proposal/veto, Gemini watch,
Workers AI advisor, risk, errors, on-duty state changes) becomes one fixed
JSON line with a unique ``id`` and a UTC ``time``:

    {"v":1,"id":"...","ts":1735000000.123,"time":"2025-...Z",
     "source":"core","kind":"trade_closed","level":"info",
     "meaning":"profit","data":{...}}

The same line goes to:
  * a local append-only file (``BLACKBIRD_LOG_STREAM_PATH``), read by the
    light "log only" page on BotKeep;
  * the second server through ``analyst_forward`` (non-blocking, best effort).

When the second-server URL is empty the stream still exists locally and the
old dashboard keeps working exactly as before.
"""
from __future__ import annotations

import itertools
import json
import math
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Iterable, Optional

from . import semantic

STREAM_VERSION = 1
LEVELS = ("debug", "info", "warn", "error")
MAX_DATA_CHARS = 4000
MAX_ID_LEN = 96
MAX_KIND_LEN = 64
MAX_SOURCE_LEN = 48
MAX_RECENT = 1000

_LEVEL_BY_KIND = {
    "trade_opened": "info",
    "trade_closed": "info",
    "proposal_allowed": "info",
    "proposal_vetoed": "warn",
    "watch_note": "info",
    "watch_quiet": "debug",
    "watch_error": "error",
    "advisor_call": "info",
    "model_free_outcome": "info",
    "risk": "warn",
    "engine_error": "error",
    "error": "error",
    "onduty_state": "info",
}

_SEQ = itertools.count(1)
_LOCK = threading.Lock()


def _iso_ms(ts: float) -> str:
    whole = int(math.floor(ts))
    ms = int(round((ts - whole) * 1000.0))
    if ms >= 1000:
        whole += 1
        ms = 0
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(whole)) + f".{ms:03d}Z"


def new_id(ts: Optional[float] = None) -> str:
    """Unique, sortable id: hex timestamp + pid + sequence + random suffix."""
    ts = time.time() if ts is None else float(ts)
    with _LOCK:
        seq = next(_SEQ)
    return f"{int(ts * 1000):x}-{os.getpid():x}-{seq:x}-{os.urandom(2).hex()}"


def level_for(kind: str) -> str:
    return _LEVEL_BY_KIND.get(str(kind or ""), "info")


def _clean_data(data: Any) -> dict:
    if not isinstance(data, dict):
        return {}
    try:
        text = json.dumps(data, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return {}
    if len(text) > MAX_DATA_CHARS:
        return {"truncated": text[:MAX_DATA_CHARS]}
    return data


def format_record(kind: str, data: Optional[dict] = None, *,
                  source: str = "core", ts: Optional[float] = None,
                  event_id: Optional[str] = None,
                  level: Optional[str] = None,
                  meaning: Optional[str] = None) -> dict:
    """Build one canonical stream record (never raises for bad optional data)."""
    now = float(time.time() if ts is None else ts)
    if not math.isfinite(now) or now <= 0:
        now = time.time()
    k = str(kind or "event").strip()[:MAX_KIND_LEN] or "event"
    src = str(source or "core").strip()[:MAX_SOURCE_LEN] or "core"
    clean = _clean_data(data)
    lv = level if level in LEVELS else level_for(k)
    mn = meaning if semantic.is_known(meaning) else semantic.meaning_for_event(k, clean)
    return {
        "v": STREAM_VERSION,
        "id": str(event_id or new_id(now))[:MAX_ID_LEN],
        "ts": round(now, 3),
        "time": _iso_ms(now),
        "source": src,
        "kind": k,
        "level": lv,
        "meaning": mn,
        "data": clean,
    }


def to_line(record: dict) -> str:
    """Serialise one record to a single line (no raw newlines)."""
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
    return line.replace("\r", " ").replace("\n", " ")


def _finite_ts(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num <= 0:
        return None
    return num


def parse_line(raw: Any) -> Optional[dict]:
    """Parse and validate one stream line (str/bytes/dict).  ``None`` = reject."""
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
    ts = _finite_ts(obj.get("ts"))
    if ts is None:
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
        level = level_for(kind)
    if level not in LEVELS:
        return None
    data = obj.get("data")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return None
    meaning = obj.get("meaning")
    if not semantic.is_known(meaning):
        meaning = semantic.meaning_for_event(kind, data)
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


# ---------------------------------------------------------------------------
# environment / mode
# ---------------------------------------------------------------------------
def remote_url() -> str:
    """Second-server (dashboard) base URL.  Empty = old local behavior."""
    return (os.environ.get("BLACKBIRD_DASHBOARD_URL") or "").strip().rstrip("/")


def log_only_requested() -> bool:
    return (os.environ.get("BLACKBIRD_LOG_ONLY") or "").strip() == "1"


def forward_url() -> str:
    """URL used to push the stream to the second server.

    ``BLACKBIRD_ANALYST_URL`` is the existing forwarder endpoint; a second-server
    URL, when set, wins for stream pushes as well.
    """
    return remote_url() or (os.environ.get("BLACKBIRD_ANALYST_URL") or "").strip().rstrip("/")


def dashboard_mode() -> str:
    """``log_only`` when the dashboard moved to server 2 (or forced), else ``local``."""
    return "log_only" if (remote_url() or log_only_requested()) else "local"


def local_path() -> Path:
    raw = (os.environ.get("BLACKBIRD_LOG_STREAM_PATH") or "").strip()
    return Path(raw).expanduser() if raw else Path("var") / "logs" / "stream.jsonl"


def append_line(line: Any, path: Optional[Path] = None) -> bool:
    """Append one pre-formatted line (or record) to the local stream file."""
    if isinstance(line, dict):
        line = to_line(line)
    if not isinstance(line, str) or not line.strip():
        return False
    target = Path(path) if path is not None else local_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(line.strip() + "\n")
        return True
    except OSError:
        return False


def read_recent(limit: int = 200, path: Optional[Path] = None) -> list[dict]:
    """Read the newest ``limit`` valid stream records (oldest first)."""
    try:
        n = max(1, min(MAX_RECENT, int(limit)))
    except (TypeError, ValueError):
        n = 200
    target = Path(path) if path is not None else local_path()
    rows: deque = deque(maxlen=n)
    try:
        if not target.exists():
            return []
        with target.open("r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                rec = parse_line(raw)
                if rec is not None:
                    rows.append(rec)
    except OSError:
        return []
    return list(rows)


def read_lines(limit: int = 200, path: Optional[Path] = None) -> list[str]:
    return [to_line(rec) for rec in read_recent(limit=limit, path=path)]


def iter_lines(path: Optional[Path] = None) -> Iterable[dict]:
    target = Path(path) if path is not None else local_path()
    try:
        if not target.exists():
            return []
        out = []
        with target.open("r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                rec = parse_line(raw)
                if rec is not None:
                    out.append(rec)
        return out
    except OSError:
        return []


def emit(kind: str, data: Optional[dict] = None, *, source: str = "core",
         ts: Optional[float] = None) -> dict:
    """Record one event locally and (best effort) push it to server 2."""
    rec = format_record(kind, data, source=source, ts=ts)
    line = to_line(rec)
    append_line(line)
    try:
        from . import analyst_forward
        analyst_forward.forward_record(rec)
    except Exception:  # noqa: BLE001 - logging must never break trading
        pass
    return rec


__all__ = [
    "STREAM_VERSION", "LEVELS", "new_id", "level_for", "format_record",
    "to_line", "parse_line", "remote_url", "log_only_requested",
    "forward_url", "dashboard_mode", "local_path", "append_line",
    "read_recent", "read_lines", "iter_lines", "emit",
]
