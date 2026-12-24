"""Store BlackBird events, batch them, ask a free model for a short Persian
interpretation, persist the result and produce a safe layout hint.

Stdlib only. Keys are read from environment variables and are never written
to disk or included in logs/replies. When no model/key is available, a
rule-based Persian fallback uses only real counts from the batch.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

from .layout import PANEL_SIZES, PANEL_WHITELIST, sanitize_layout_hint
from .stream import StreamStore

try:
    from blackbird.live import semantic as _semantic
except Exception:  # pragma: no cover - standalone folder fallback
    _semantic = None  # type: ignore

DEFAULT_MODEL_CHAIN = (
    "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
    "@cf/ibm-granite/granite-4.0-h-micro",
    "@cf/mistral/mistral-7b-instruct-v0.2-lora",
)
MAX_BATCH_EVENTS = 200
MAX_EVENT_DATA_CHARS = 4000
MAX_SUMMARY_CHARS = 400
MAX_HIGHLIGHTS = 3
MAX_HIGHLIGHT_CHARS = 180

_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def _env(key: str, default: str = "") -> str:
    return (os.environ.get(key) or "").strip() or default


def _env_float(key: str, default: float) -> float:
    try:
        return float(_env(key, str(default)))
    except (TypeError, ValueError):
        return default


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except (TypeError, ValueError):
        return default


def data_dir() -> Path:
    return Path(_env("ANALYST_DATA_DIR", "var/analyst")).expanduser()


def interval_sec() -> float:
    return max(5.0, _env_float("ANALYST_INTERVAL_SEC", 60.0))


def model_timeout() -> float:
    return max(1.0, min(60.0, _env_float("ANALYST_TIMEOUT", 12.0)))


def model_chain() -> list[str]:
    raw = _env("ANALYST_MODEL_CHAIN", ",".join(DEFAULT_MODEL_CHAIN))
    out: list[str] = []
    for name in raw.split(","):
        name = name.strip()
        if name and name not in out:
            out.append(name)
    return out


def _iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts)))


def clean_event(raw: Any, now: Optional[float] = None) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or raw.get("type") or raw.get("event") or "").strip()[:64]
    if not kind:
        return None
    ts_raw = raw.get("ts")
    try:
        ts = float(ts_raw) if ts_raw is not None and not isinstance(ts_raw, bool) else None
    except (TypeError, ValueError):
        ts = None
    if ts is None or ts != ts or ts <= 0:
        ts = time.time() if now is None else float(now)
    data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
    text = json.dumps(data, ensure_ascii=False, default=str)
    if len(text) > MAX_EVENT_DATA_CHARS:
        data = {"truncated": text[:MAX_EVENT_DATA_CHARS]}
    return {"ts": ts, "kind": kind, "data": data,
            "received_at": time.time() if now is None else float(now)}


class Store:
    def __init__(self, base: Optional[Path] = None):
        self.dir = Path(base) if base is not None else data_dir()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.events_path = self.dir / "events.jsonl"
        self.interpretations_path = self.dir / "interpretations.jsonl"
        self.state_path = self.dir / "state.json"
        self.stream = StreamStore(self.dir)

    @staticmethod
    def _read_jsonl(path: Path) -> list[dict]:
        out: list[dict] = []
        try:
            if not path.exists():
                return out
            with path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except (json.JSONDecodeError, ValueError):
                        continue
                    if isinstance(item, dict):
                        out.append(item)
        except OSError:
            pass
        return out

    @staticmethod
    def _append_jsonl(path: Path, item: dict) -> bool:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")
            return True
        except OSError:
            return False

    def append_events(self, raw_events: Any, now: Optional[float] = None) -> int:
        if isinstance(raw_events, dict):
            raw_events = [raw_events]
        if not isinstance(raw_events, list):
            return 0
        accepted = 0
        for raw in raw_events[:50]:
            ev = clean_event(raw, now=now)
            if ev is None:
                continue
            if self._append_jsonl(self.events_path, ev):
                accepted += 1
        return accepted

    def read_events(self) -> list[dict]:
        return self._read_jsonl(self.events_path)

    def append_stream(self, raw_lines: Any) -> int:
        """Store complete single-line log-stream records (deduped, bounded)."""
        return self.stream.append_lines(raw_lines)

    def read_stream(self, limit: Optional[int] = None) -> list[dict]:
        return self.stream.read_lines(limit=limit)

    def stream_count(self) -> int:
        return self.stream.count()

    def stream_tree(self) -> dict:
        return self.stream.tree()

    def event_count(self) -> int:
        return len(self.read_events())

    def append_interpretation(self, rec: dict) -> bool:
        return self._append_jsonl(self.interpretations_path, rec)

    def read_interpretations(self, limit: Optional[int] = None) -> list[dict]:
        rows = self._read_jsonl(self.interpretations_path)
        if limit:
            return rows[-max(1, int(limit)):]
        return rows

    def get_cursor(self) -> int:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            val = data.get("cursor") if isinstance(data, dict) else 0
            return max(0, int(val or 0))
        except (OSError, ValueError, TypeError):
            return 0

    def _write_state(self, **values: Any) -> None:
        data: dict = {}
        try:
            loaded = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError, TypeError):
            data = {}
        data.update(values)
        data["updated_at"] = time.time()
        try:
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError:
            pass

    def set_cursor(self, cursor: int) -> None:
        self._write_state(cursor=int(cursor))

    def get_stream_cursor(self) -> int:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            val = data.get("stream_cursor") if isinstance(data, dict) else 0
            return max(0, int(val or 0))
        except (OSError, ValueError, TypeError):
            return 0

    def set_stream_cursor(self, cursor: int) -> None:
        self._write_state(stream_cursor=int(cursor))

    def latest_layout(self) -> Optional[dict]:
        for row in reversed(self.read_interpretations()):
            layout = sanitize_layout_hint(row.get("layout"))
            if layout is not None:
                return layout
        return None


def _post_json(url: str, body: dict, headers: dict, timeout: float) -> tuple[int, Any]:
    req = urllib.request.Request(
        url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers, method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(1_000_000).decode("utf-8", "replace")
            try:
                return int(resp.status), json.loads(raw)
            except ValueError:
                return int(resp.status), {"text": raw}
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": type(exc).__name__}


def _extract_text(data: Any) -> str:
    if isinstance(data, str):
        return data
    if not isinstance(data, dict):
        return ""
    result = data.get("result") if isinstance(data.get("result"), dict) else data
    for key in ("response", "text", "output"):
        val = result.get(key)
        if isinstance(val, str) and val.strip():
            return val
    choices = data.get("choices") or result.get("choices")
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            return msg["content"]
    return ""


def call_model(prompt: str, *, transport: Optional[Callable[[str, str], Any]] = None,
               chain: Optional[list[str]] = None) -> tuple[str, Optional[str], str]:
    """Return (text, model_name, error). Never raises; key never returned."""
    chain = list(chain or model_chain())
    if transport is not None:
        last_err = ""
        for model in chain:
            try:
                res = transport(model, prompt)
            except Exception as exc:  # noqa: BLE001
                last_err = type(exc).__name__
                continue
            if isinstance(res, tuple) and len(res) >= 2:
                status, body = res[0], res[1]
                if isinstance(status, int) and status != 200:
                    last_err = f"HTTP {status}"
                    continue
                text = _extract_text(body) if not isinstance(body, str) else body
            else:
                text = _extract_text(res)
            if isinstance(text, str) and text.strip():
                return text.strip(), model, ""
            last_err = "empty_reply"
        return "", None, last_err or "no_answer"
    llm_url = _env("ANALYST_LLM_URL").rstrip("/")
    llm_key = _env("ANALYST_LLM_KEY")
    cf_account = _env("ANALYST_CF_ACCOUNT_ID")
    cf_token = _env("ANALYST_CF_API_TOKEN") or _env("CLOUDFLARE_API_TOKEN")
    timeout = model_timeout()
    last_err = ""
    if llm_url and llm_key:
        model = _env("ANALYST_LLM_MODEL") or chain[0]
        status, data = _post_json(
            llm_url + "/chat/completions",
            {"model": model, "temperature": 0.2, "max_tokens": 450,
             "messages": [{"role": "user", "content": prompt}]},
            {"Content-Type": "application/json", "Authorization": "Bearer " + llm_key},
            timeout,
        )
        text = _extract_text(data)
        if 200 <= status < 300 and text.strip():
            return text.strip(), model, ""
        return "", None, (data.get("error") if isinstance(data, dict) else "") or f"HTTP {status}"
    if cf_account and cf_token:
        for model in chain:
            status, data = _post_json(
                f"https://api.cloudflare.com/client/v4/accounts/{cf_account}/ai/run/{model}",
                {"messages": [{"role": "user", "content": prompt}],
                 "temperature": 0.2, "max_tokens": 450},
                {"Content-Type": "application/json", "Authorization": "Bearer " + cf_token},
                timeout,
            )
            text = _extract_text(data)
            if 200 <= status < 300 and text.strip():
                return text.strip(), model, ""
            last_err = f"HTTP {status}" if status else (data.get("error") if isinstance(data, dict) else "network")
        return "", None, last_err or "no_workers_ai"
    return "", None, "no_model_key"


def _extract_json(text: str) -> Optional[dict]:
    raw = str(text or "")
    decoder = json.JSONDecoder()
    idx = raw.find("{")
    while idx != -1:
        try:
            obj, _end = decoder.raw_decode(raw[idx:])
        except (json.JSONDecodeError, ValueError):
            obj = None
        if isinstance(obj, dict):
            return obj
        idx = raw.find("{", idx + 1)
    return None


def _clean_str(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()[:limit]


def parse_model_text(text: str) -> Optional[dict]:
    """Parse a model answer into summary/highlights/layout. None if unusable."""
    raw = str(text or "").strip()
    if not raw:
        return None
    obj = _extract_json(raw)
    if isinstance(obj, dict):
        summary = _clean_str(
            obj.get("summary_fa") or obj.get("summary") or obj.get("interpretation_fa"),
            MAX_SUMMARY_CHARS,
        )
        if not summary:
            return None
        highlights: list[str] = []
        raw_hl = obj.get("highlights_fa") or obj.get("highlights") or []
        if isinstance(raw_hl, list):
            for item in raw_hl:
                h = _clean_str(item, MAX_HIGHLIGHT_CHARS)
                if h:
                    highlights.append(h)
                if len(highlights) >= MAX_HIGHLIGHTS:
                    break
        layout_raw = obj.get("layout") if "layout" in obj else obj.get("layout_hint")
        layout = sanitize_layout_hint(layout_raw) if layout_raw is not None else None
        return {"summary_fa": summary, "highlights_fa": highlights,
                "layout": layout,
                "layout_rejected": layout_raw is not None and layout is None}
    plain = re.sub(r"```.*?```", " ", raw, flags=re.S)
    plain = _clean_str(plain, MAX_SUMMARY_CHARS)
    if not plain:
        return None
    return {"summary_fa": plain, "highlights_fa": [], "layout": None, "layout_rejected": False}


def summarize_events(events: list[dict]) -> dict:
    by_kind: dict[str, int] = {}
    closed_pnl = 0.0
    closed_n = 0
    symbols: dict[str, int] = {}
    errors = 0
    for ev in events:
        if not isinstance(ev, dict):
            continue
        kind = str(ev.get("kind") or "event")
        by_kind[kind] = by_kind.get(kind, 0) + 1
        data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        sym = data.get("symbol")
        if isinstance(sym, str) and sym.strip():
            symbols[sym.strip().upper()] = symbols.get(sym.strip().upper(), 0) + 1
        if kind == "trade_closed":
            closed_n += 1
            try:
                closed_pnl += float(data.get("pnl") or 0.0)
            except (TypeError, ValueError):
                pass
        if kind in ("watch_error", "engine_error", "error"):
            errors += 1
    return {"total": len([e for e in events if isinstance(e, dict)]),
            "by_kind": by_kind, "closed_trades": closed_n,
            "closed_pnl": round(closed_pnl, 4),
            "symbols": dict(sorted(symbols.items(), key=lambda kv: -kv[1])[:6]),
            "errors": errors}


def _fa(n: Any) -> str:
    return str(n).translate(_FA_DIGITS)


def fallback_interpretation(events: list[dict], summary: Optional[dict] = None) -> dict:
    s = summary if summary is not None else summarize_events(events)
    counts = s["by_kind"]
    parts = []
    if s["closed_trades"]:
        sign = "+" if s["closed_pnl"] >= 0 else ""
        parts.append(f"{_fa(s['closed_trades'])} معامله بسته شد (سود خالص {sign}{_fa(round(s['closed_pnl'], 2))} دلار)")
    if counts.get("proposal_vetoed") or counts.get("proposal_allowed"):
        parts.append(f"دیده‌بان {_fa(counts.get('proposal_allowed', 0))} اجازه و {_fa(counts.get('proposal_vetoed', 0))} وتو ثبت کرد")
    if counts.get("watch_note") or counts.get("watch_quiet"):
        parts.append(f"بازرسی‌ها: {_fa(counts.get('watch_note', 0))} یادداشت و {_fa(counts.get('watch_quiet', 0))} بی‌خبری")
    if counts.get("advisor_call"):
        parts.append(f"مشاور {_fa(counts.get('advisor_call', 0))} بار پاسخ داد")
    if s["errors"]:
        parts.append(f"{_fa(s['errors'])} خطا ثبت شد")
    if not parts:
        parts.append(f"{_fa(s['total'])} رویداد در این بازه ثبت شد")
    summary_fa = "در این بازه: " + "؛ ".join(parts) + "."
    highlights: list[str] = []
    if s["symbols"]:
        top = list(s["symbols"].items())[:2]
        highlights.append("نمادهای فعال: " + "، ".join(f"{sym} ({_fa(n)})" for sym, n in top))
    if counts.get("watch_note"):
        highlights.append(f"{_fa(counts['watch_note'])} یادداشت دیده‌بان برای بررسی")
    if s["errors"]:
        highlights.append(f"{_fa(s['errors'])} خطا در این دسته رویدادها")
    return {"summary_fa": summary_fa[:MAX_SUMMARY_CHARS],
            "highlights_fa": highlights[:MAX_HIGHLIGHTS]}


def fallback_layout(summary: dict) -> Optional[dict]:
    counts = summary.get("by_kind") or {}
    errors = int(summary.get("errors") or 0)
    if errors > 0:
        panels = [{"id": "analyst", "order": 0, "visible": True, "size": "lg"},
                  {"id": "onduty", "order": 1, "visible": True, "size": "md"},
                  {"id": "advisor", "order": 2, "visible": True, "size": "md"},
                  {"id": "openpos", "order": 3, "visible": True, "size": "sm"},
                  {"id": "metrics", "order": 4, "visible": True, "size": "sm"},
                  {"id": "hero", "order": 5, "visible": True, "size": "sm"}]
        reason = "خطا در رویدادها دیده شد؛ پنل تحلیل بالا آمد."
    elif counts.get("proposal_vetoed") or counts.get("watch_note"):
        panels = [{"id": "analyst", "order": 0, "visible": True, "size": "md"},
                  {"id": "onduty", "order": 1, "visible": True, "size": "md"},
                  {"id": "advisor", "order": 2, "visible": True, "size": "md"},
                  {"id": "openpos", "order": 3, "visible": True, "size": "md"},
                  {"id": "hero", "order": 4, "visible": True, "size": "sm"},
                  {"id": "metrics", "order": 5, "visible": True, "size": "sm"}]
        reason = "یادداشت یا وتوی دیده‌بان دیده شد؛ وضعیت کشیک بالاتر آمد."
    else:
        panels = [{"id": "analyst", "order": 0, "visible": True, "size": "md"},
                  {"id": "onduty", "order": 1, "visible": True, "size": "md"},
                  {"id": "advisor", "order": 2, "visible": True, "size": "md"},
                  {"id": "openpos", "order": 3, "visible": True, "size": "md"},
                  {"id": "hero", "order": 4, "visible": True, "size": "sm"},
                  {"id": "metrics", "order": 5, "visible": True, "size": "sm"}]
        reason = "چیدمان پیشنهادی بر اساس رویدادهای این بازه."
    return sanitize_layout_hint({"panels": panels, "reason_fa": reason})


def build_prompt(events: list[dict], summary: dict) -> str:
    compact = []
    for ev in events[-60:]:
        if isinstance(ev, dict):
            compact.append({"ts": _iso(ev.get("ts")), "kind": ev.get("kind"), "data": ev.get("data")})
    ids = "، ".join(PANEL_WHITELIST)
    sizes = "، ".join(PANEL_SIZES)
    return (
        "تو تحلیل‌گر کوتاه داشبورد BlackBird هستی (فقط کاغذی/Paper). "
        "رویدادهای زیر را بخوان و فقط یک شیء JSON فارسی برگردان، بدون توضیح اضافه:\n"
        '{"summary_fa":"حداکثر دو جمله فارسی دربارهٔ وضعیت واقعی این بازه",'
        '"highlights_fa":["حداکثر سه نکته کوتاه فارسی"],'
        '"layout":{"panels":[{"id":"analyst","order":0,"visible":true,"size":"md"}],"reason_fa":"دلیل کوتاه"}}\n'
        f"برای layout فقط این شناسه‌ها مجاز است: {ids}. "
        f"size فقط یکی از این‌ها: {sizes}. order عدد صحیح ۰ تا ۱۰۰. visible فقط true/false. "
        "هیچ رنگ، کد یا پنل جدیدی پیشنهاد نده. اگر خطا زیاد بود پنل analyst را اول و بزرگ‌تر بگذار. "
        "فقط از اعداد موجود در داده استفاده کن و چیزی نساز.\n"
        "خلاصه شمارش: " + json.dumps(summary, ensure_ascii=False) + "\n"
        "رویدادها: " + json.dumps(compact, ensure_ascii=False, default=str)[:9000]
    )


def _meaning_for_summary(summary: dict) -> str:
    if _semantic is not None:
        return _semantic.meaning_for_analysis(summary)
    counts = summary.get("by_kind") or {}
    if int(summary.get("errors") or 0) > 0:
        return "error"
    if counts.get("trade_closed"):
        pnl = float(summary.get("closed_pnl") or 0.0)
        if pnl > 0:
            return "profit"
        if pnl < 0:
            return "loss"
    if counts.get("proposal_vetoed"):
        return "veto"
    return "onduty" if summary.get("total") else "quiet"


def interpret_batch(events: list[dict], *, transport: Optional[Callable[[str, str], Any]] = None,
                    chain: Optional[list[str]] = None, now: Optional[float] = None) -> dict:
    """Produce one interpretation record (model answer or Persian fallback)."""
    now = time.time() if now is None else float(now)
    summary = summarize_events(events)
    prompt = build_prompt(events, summary)
    text, model, err = call_model(prompt, transport=transport, chain=chain)
    parsed = parse_model_text(text) if text else None
    layout = None
    if parsed:
        layout = parsed.get("layout")
        rec = {"ts": now, "time": _iso(now), "summary_fa": parsed["summary_fa"],
               "highlights_fa": parsed["highlights_fa"], "layout": layout,
               "layout_rejected": bool(parsed.get("layout_rejected")),
               "events_count": len([e for e in events if isinstance(e, dict)]),
               "counts": summary["by_kind"], "source": "model", "model": model, "error": None,
               "meaning": _meaning_for_summary(summary)}
        if layout is None:
            fb_layout = fallback_layout(summary)
            if fb_layout is not None and not parsed.get("layout_rejected"):
                rec["layout"] = fb_layout
        return rec
    fb = fallback_interpretation(events, summary)
    return {"ts": now, "time": _iso(now), "summary_fa": fb["summary_fa"],
            "highlights_fa": fb["highlights_fa"], "layout": fallback_layout(summary),
            "layout_rejected": False,
            "events_count": len([e for e in events if isinstance(e, dict)]),
            "counts": summary["by_kind"], "source": "fallback", "model": None,
            "error": err or "invalid_model_reply",
            "meaning": _meaning_for_summary(summary)}


def run_batch(store: Store, *, transport: Optional[Callable[[str, str], Any]] = None,
              chain: Optional[list[str]] = None, now: Optional[float] = None,
              max_events: int = MAX_BATCH_EVENTS) -> Optional[dict]:
    """Interpret the next unprocessed batch and persist it."""
    events = store.read_events()
    cursor = store.get_cursor()
    batch = events[cursor:cursor + max(1, int(max_events))]
    if batch:
        rec = interpret_batch(batch, transport=transport, chain=chain, now=now)
        store.append_interpretation(rec)
        store.set_cursor(cursor + len(batch))
        return rec
    # Server 2 may receive only the single-line log stream (no /api/events).
    stream_cursor = store.get_stream_cursor()
    stream_batch = store.read_stream()[stream_cursor:stream_cursor + max(1, int(max_events))]
    if not stream_batch:
        return None
    as_events = [{"ts": r.get("ts"), "kind": r.get("kind"), "data": r.get("data") or {}} for r in stream_batch]
    rec = interpret_batch(as_events, transport=transport, chain=chain, now=now)
    store.append_interpretation(rec)
    store.set_stream_cursor(stream_cursor + len(stream_batch))
    return rec


def _clean_meaning(value: Any) -> str:
    if _semantic is not None:
        return _semantic.sanitize_key(value, "unknown")
    return value if value in ("profit", "loss", "risk", "onduty", "veto", "error", "quiet", "unknown") else "unknown"


def dashboard_payload(store: Store, *, limit: int = 5, now: Optional[float] = None) -> dict:
    now = time.time() if now is None else float(now)
    interpretations = store.read_interpretations(limit=max(1, min(10, int(limit))))
    clean: list[dict] = []
    for rec in interpretations:
        if not isinstance(rec, dict):
            continue
        clean.append({
            "ts": rec.get("ts") if isinstance(rec.get("ts"), (int, float)) else None,
            "time": rec.get("time"),
            "summary_fa": str(rec.get("summary_fa") or "")[:MAX_SUMMARY_CHARS],
            "highlights_fa": [str(h)[:MAX_HIGHLIGHT_CHARS] for h in (rec.get("highlights_fa") or [])][:MAX_HIGHLIGHTS],
            "source": rec.get("source"), "model": rec.get("model"),
            "events_count": rec.get("events_count"),
            "layout_rejected": bool(rec.get("layout_rejected")),
            "meaning": _clean_meaning(rec.get("meaning")),
        })
    return {"ok": True, "available": True, "generated_at": now,
            "interpretations": clean, "layout": store.latest_layout(),
            "events_stored": store.event_count(), "cursor": store.get_cursor()}


__all__ = [
    "Store", "clean_event", "parse_model_text", "fallback_interpretation",
    "fallback_layout", "interpret_batch", "run_batch", "dashboard_payload",
    "call_model", "summarize_events", "build_prompt", "model_chain", "interval_sec",
]
