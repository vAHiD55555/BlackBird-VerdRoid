"""Gemini on-duty watcher for BlackBird (paper only, opt-in).

Two small layers, both behind one flag (``BLACKBIRD_GEMINI_ONDUTY=1``):

  * watch — every engine cycle (or every N cycles) send a compact state
    summary to the on-duty Gemini model and ask for a tiny JSON note:
    ``{"watch":"QUIET"|"NOTE","note":"...","confidence":0..1}``.
    Only NOTE is written to the journal.  QUIET is only counted.  The
    watch layer never touches a trade.

  * veto — when the rules gate produces a new-entry proposal, ask the
    on-duty model for ``{"verdict":"ALLOW"|"VETO","reason":"...",
    "confidence":0..1}``.  VETO blocks ONLY this new paper entry (the
    engine skips the trade this cycle).  It never closes a position and
    never moves a stop or target.  Fail-open: timeout, error, cap,
    interval skip or unparsable answer = ALLOW, logged.

Primary model is ``gemma-4-31b-it`` with a free fallback chain
(``gemini-3.1-flash-lite`` then ``gemini-3.5-flash-lite``).  On HTTP 429 or
503 the call is retried once after a short backoff, then the next model is
tried.  Missing key, disabled flag, halted engine, daily cap or minimum
interval between calls all skip the call.  The API key is read from
``GEMINI_API_KEY`` only and is never logged.  An optional region proxy is
configured with ``GEMINI_BASE_URL`` and ``GEMINI_PROXY_TOKEN`` (the proxy
token is sent as a bearer header and is never logged).
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_PRIMARY_MODEL = "gemma-4-31b-it"
DEFAULT_FALLBACK_MODELS = ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite")
DEFAULT_DAILY_CAP = 1200
DEFAULT_MIN_INTERVAL = 45.0
DEFAULT_WATCH_EVERY = 1
DEFAULT_TIMEOUT = 12.0
DEFAULT_BACKOFF = 1.5
RETRY_STATUSES = (429, 503)
MAX_REPLY_TOKENS = 200

# Shared agreement between Buffy (operator) and Gemini (on-duty watcher), 2026-12-23.
# Both prompts carry the same facts so Gemini judges by the real rules of the
# strategy instead of by trade count or vague market opinions.
AGREEMENT = (
    "AGREEMENT WITH THE OPERATOR: BlackBird runs ONE simple rule in paper: six "
    "USDT perpetuals, take the coin with the strongest 30-day return; BUY if it "
    "is positive, SELL if negative; stop 3xATR(14), target 2R, hold up to 7 days; "
    "risk 0.5% of equity per trade; one position at a time. Backtest 297 days: "
    "67 trades, win rate 38-50%, average about +0.4R after fees. Losses are "
    "normal; the edge is in the average. Trade count alone is NOT danger and "
    "NOT a reason to VETO; while flat the rule re-checks the same signal every "
    "cycle. VETO only for real danger: stale or absurd price data, missing or "
    "inverted stop/target, proposal on the wrong side for the rule, drawdown "
    "near the limit, halted engine, or equity far below start. Otherwise ALLOW. "
)

WATCH_PROMPT = (
    "You are BlackBird's on-duty watcher (paper trading only). "
    "Review the compact state below. Reply with ONE JSON object only, no prose: "
    '{"watch":"QUIET"|"NOTE","note":"max 12 words","confidence":0.0}. '
    "Use NOTE only for something that needs attention. Use QUIET when nothing "
    "looks wrong. Do not give trading actions. " + AGREEMENT + "STATE:\n"
)

VETO_PROMPT = (
    "You are BlackBird's on-duty risk watcher (paper trading only). "
    "A new paper entry is proposed. VETO blocks this new entry only; you "
    "cannot close or change any position. " + AGREEMENT + "Reply with ONE JSON "
    "object only, no prose: "
    '{"verdict":"ALLOW"|"VETO","reason":"max 12 words","confidence":0.0}. '
    "PROPOSAL:\n"
)

_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# environment / config
# ---------------------------------------------------------------------------
def _env(key: str, default: str = "") -> str:
    return (os.environ.get(key) or "").strip() or default


def _env_flag(key: str) -> bool:
    return _env(key).lower() in ("1", "true", "yes", "y", "on")


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(_env(key, str(default)))
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    """Master flag.  Default off."""
    return _env_flag("BLACKBIRD_GEMINI_ONDUTY")


def api_key() -> str:
    """Read the key from the environment only.  Never log or write it."""
    return _env("GEMINI_API_KEY")


def base_url() -> str:
    """API base URL.  Optional region proxy via GEMINI_BASE_URL."""
    return _env("GEMINI_BASE_URL", BASE_URL).rstrip("/")


def proxy_token() -> str:
    """Optional bearer token for the region proxy.  Never log it."""
    return _env("GEMINI_PROXY_TOKEN")


def endpoint_url(model: str) -> str:
    return f"{base_url()}/models/{model}:generateContent"


def model_chain() -> list[str]:
    primary = _env("BLACKBIRD_GEMINI_ONDUTY_PRIMARY_MODEL", DEFAULT_PRIMARY_MODEL)
    raw = _env("BLACKBIRD_GEMINI_ONDUTY_FALLBACK_MODELS",
               ",".join(DEFAULT_FALLBACK_MODELS))
    out: list[str] = []
    for name in [primary] + [x.strip() for x in raw.split(",")]:
        if name and name not in out:
            out.append(name)
    return out


def daily_cap() -> int:
    return max(0, _env_int("BLACKBIRD_GEMINI_ONDUTY_DAILY_CAP", DEFAULT_DAILY_CAP))


def min_interval() -> float:
    return max(0.0, _env_float("BLACKBIRD_GEMINI_ONDUTY_MIN_INTERVAL",
                               DEFAULT_MIN_INTERVAL))


def watch_every() -> int:
    return max(1, _env_int("BLACKBIRD_GEMINI_ONDUTY_WATCH_EVERY",
                           DEFAULT_WATCH_EVERY))


def timeout_seconds() -> float:
    return max(1.0, _env_float("BLACKBIRD_GEMINI_ONDUTY_TIMEOUT", DEFAULT_TIMEOUT))


def retry_backoff() -> float:
    return max(0.0, _env_float("BLACKBIRD_GEMINI_ONDUTY_BACKOFF", DEFAULT_BACKOFF))


def journal_path(cfg: Any = None) -> Path:
    raw = _env("BLACKBIRD_GEMINI_ONDUTY_JOURNAL")
    if raw:
        return Path(raw).expanduser()
    var_dir = getattr(cfg, "var_dir", None) if cfg is not None else None
    base = Path(var_dir) if var_dir else Path("var")
    name = ("gemini_onduty_forex.jsonl"
            if str(getattr(cfg, "broker", "") or "").lower() == "forex_paper"
            else "gemini_onduty.jsonl")
    return base / "journal" / name


def state_path(cfg: Any = None) -> Path:
    raw = _env("BLACKBIRD_GEMINI_ONDUTY_STATE")
    if raw:
        return Path(raw).expanduser()
    return journal_path(cfg).with_name("gemini_onduty_state.json")


# ---------------------------------------------------------------------------
# small persistent state (call cap, interval, counters, last verdict/note)
# ---------------------------------------------------------------------------
def _today(now: Optional[float] = None) -> str:
    ts = time.time() if now is None else float(now)
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def _default_state() -> dict:
    return {
        "day": _today(), "calls_today": 0, "last_call_ts": 0.0,
        "cycles": 0, "watch_quiet": 0, "watch_note": 0, "watch_errors": 0,
        "watch_skipped": 0, "veto_allow": 0, "veto_veto": 0,
        "watch_last_error": None, "last_watch": None,
        "last_note": None, "last_veto": None,
    }


def _load_state(cfg: Any = None) -> dict:
    state = _default_state()
    try:
        raw = json.loads(state_path(cfg).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            state.update(raw)
    except (OSError, ValueError):
        pass
    if state.get("day") != _today():
        state["day"] = _today()
        state["calls_today"] = 0
    return state


def _save_state(state: dict, cfg: Any = None) -> None:
    try:
        target = state_path(cfg)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        pass


def _append_journal(record: dict, cfg: Any = None) -> None:
    try:
        target = journal_path(cfg)
        target.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            with target.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass


def _reserve_call(cfg: Any, state: dict, now: float) -> str:
    """Check guard rails and reserve one logical call.  Returns error or ''."""
    if not enabled():
        return "disabled"
    if state.get("day") != _today(now):
        state["day"] = _today(now)
        state["calls_today"] = 0
    cap = daily_cap()
    if cap > 0 and int(state.get("calls_today", 0)) >= cap:
        return "daily_cap"
    last = float(state.get("last_call_ts", 0.0) or 0.0)
    gap = min_interval()
    if last and gap > 0 and (now - last) < gap:
        return "min_interval"
    state["calls_today"] = int(state.get("calls_today", 0)) + 1
    state["last_call_ts"] = float(now)
    return ""


# ---------------------------------------------------------------------------
# Gemini REST client (stdlib only)
# ---------------------------------------------------------------------------
def _extract_text(body: Any) -> str:
    """Join every text part of the first candidate."""
    if not isinstance(body, dict):
        return ""
    candidates = body.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return ""
    content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        return ""
    texts = [str(p.get("text") or "") for p in parts if isinstance(p, dict)]
    return "\n".join(t for t in texts if t)


def extract_json_object(text: str) -> Optional[dict]:
    """Strictly extract one JSON object from model text.

    gemma sometimes adds a reasoning sentence before the JSON.  We scan for
    '{' and use raw_decode; the first decoded dict wins.  Non-dict JSON and
    unparsable text return None.
    """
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


def _http_post(model: str, payload: dict, key: str,
               timeout: float) -> tuple[int, dict]:
    """One POST to generateContent.  Returns (status, body).  Never logs key."""
    url = endpoint_url(model)
    headers = {"Content-Type": "application/json",
               "x-goog-api-key": key,
               "User-Agent": "BlackBird-Core/gemini-onduty"}
    bearer = proxy_token()
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            raw = resp.read(1_000_000).decode("utf-8", "replace")
            try:
                return int(resp.status), json.loads(raw)
            except ValueError:
                return int(resp.status), {}
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(4_000).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            raw = ""
        body: Any = {}
        try:
            body = json.loads(raw)
        except ValueError:
            body = {"error": raw[:200]}
        return int(exc.code), body if isinstance(body, dict) else {}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return 0, {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}


def _error_text(body: Any) -> str:
    if not isinstance(body, dict):
        return ""
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or err.get("status") or "")[:200]
    if isinstance(err, str):
        return err[:200]
    return str(body.get("error_description") or "")[:200]


def _normalise_response(res: Any) -> tuple[int, dict]:
    if isinstance(res, tuple) and len(res) == 2:
        status, body = res
        return int(status), body if isinstance(body, dict) else {}
    if isinstance(res, dict):
        status = int(res.get("status", 200))
        body = res.get("body", res)
        return status, body if isinstance(body, dict) else {}
    return 0, {}


def call_gemini_meta(
    prompt: str,
    *,
    transport: Optional[Callable[[str, dict], Any]] = None,
    key: Optional[str] = None,
    models: Optional[list[str]] = None,
    timeout: Optional[float] = None,
    sleep: Optional[Callable[[float], None]] = None,
    backoff: Optional[float] = None,
) -> tuple[Optional[dict], dict]:
    """Ask the model chain for one JSON object.

    Returns ``(parsed_dict_or_None, meta)``.  ``meta`` has model, latency_ms,
    error and attempts.  The key is never included in meta.
    """
    meta: dict = {"ok": False, "model": None, "latency_ms": 0.0,
                  "error": "", "attempts": []}
    api = (api_key() if key is None else key) or ""
    if not api:
        meta["error"] = "missing_api_key"
        return None, meta
    chain = list(models or model_chain())
    wait = retry_backoff() if backoff is None else max(0.0, float(backoff))
    to = timeout_seconds() if timeout is None else float(timeout)
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.1,
                             "maxOutputTokens": MAX_REPLY_TOKENS},
    }
    started_all = time.time()
    for model in chain:
        for attempt in (1, 2):
            started = time.time()
            if transport is not None:
                try:
                    status, body = _normalise_response(transport(model, payload))
                except Exception as exc:  # noqa: BLE001
                    status, body = 0, {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
            else:
                status, body = _http_post(model, payload, api, to)
            lat = round((time.time() - started) * 1000.0, 1)
            meta["model"] = model
            meta["attempts"].append({"model": model, "status": status,
                                     "latency_ms": lat})
            if status == 200:
                data = extract_json_object(_extract_text(body))
                if isinstance(data, dict):
                    meta.update(ok=True, model=model,
                                latency_ms=round((time.time() - started_all) * 1000.0, 1),
                                error="")
                    return data, meta
                meta["error"] = "invalid_json"
                break  # try next model
            detail = _error_text(body)
            meta["error"] = (f"HTTP {status}: {detail}" if status and detail
                             else f"HTTP {status}" if status
                             else f"network: {detail or 'error'}")
            if status in RETRY_STATUSES and attempt == 1:
                if sleep is not None:
                    sleep(wait)
                elif wait > 0:
                    time.sleep(wait)
                continue
            break
    meta["latency_ms"] = round((time.time() - started_all) * 1000.0, 1)
    return None, meta


def call_gemini(prompt: str, **kwargs: Any) -> Optional[dict]:
    """Return the parsed JSON dict, or None on any failure."""
    return call_gemini_meta(prompt, **kwargs)[0]


# ---------------------------------------------------------------------------
# layer A: always-on watch (log/counter only, no trading action)
# ---------------------------------------------------------------------------
def _compact(data: Any, limit: int = 4000) -> str:
    try:
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"),
                          default=str)
    except (TypeError, ValueError):
        text = str(data)
    return text[:limit]


def _confidence(value: Any) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return 0.0
    if f != f:  # NaN
        return 0.0
    return max(0.0, min(1.0, round(f, 3)))


def watch_check(cfg: Any, summary: Optional[dict] = None, *,
                transport: Optional[Callable[[str, dict], Any]] = None,
                key: Optional[str] = None,
                models: Optional[list[str]] = None,
                sleep: Optional[Callable[[float], None]] = None,
                now: Optional[float] = None) -> Optional[dict]:
    """One watch call.  Returns the NOTE record, or None (QUIET/skip/error)."""
    if not enabled():
        return None
    summary = summary if isinstance(summary, dict) else {}
    now_ts = time.time() if now is None else float(now)
    with _LOCK:
        state = _load_state(cfg)
        state["cycles"] = int(state.get("cycles", 0)) + 1
        cycle_no = state["cycles"]
    every = watch_every()
    if every > 1 and (cycle_no % every) != 0:
        with _LOCK:
            _save_state(state, cfg)
        return None
    if summary.get("halted"):
        with _LOCK:
            state["watch_skipped"] = int(state.get("watch_skipped", 0)) + 1
            _save_state(state, cfg)
        return None
    with _LOCK:
        state = _load_state(cfg)
        err = _reserve_call(cfg, state, now_ts)
        if err:
            state["watch_skipped"] = int(state.get("watch_skipped", 0)) + 1
            _save_state(state, cfg)
            return None
        _save_state(state, cfg)

    prompt = WATCH_PROMPT + _compact(summary)
    data, meta = call_gemini_meta(prompt, transport=transport, key=key,
                                  models=models, sleep=sleep)
    symbol = str(summary.get("active_symbol") or summary.get("symbol") or "")
    latency_ms = float(meta.get("latency_ms") or 0.0)
    model_name = str(meta.get("model") or "")
    if not isinstance(data, dict):
        err_text = str(meta.get("error") or "no_answer")[:200]
        err_record = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
            "kind": "watch_error", "symbol": symbol, "watch": "ERROR",
            "verdict": "ERROR", "error": err_text, "reason": err_text,
            "model": model_name, "latency_ms": round(latency_ms, 1),
        }
        with _LOCK:
            state = _load_state(cfg)
            state["watch_errors"] = int(state.get("watch_errors", 0)) + 1
            state["watch_last_error"] = err_text
            _save_state(state, cfg)
        _append_journal(err_record, cfg)
        _forward("watch_error", err_record)
        return None
    watch = str(data.get("watch") or "").strip().upper()
    confidence = _confidence(data.get("confidence"))
    note = str(data.get("note") or data.get("reason") or "").strip()[:200]
    if watch not in ("QUIET", "NOTE"):
        err_text = f"invalid_watch:{watch[:40]}"
        err_record = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
            "kind": "watch_error", "symbol": symbol, "watch": "ERROR",
            "verdict": "ERROR", "error": err_text, "reason": err_text,
            "model": model_name, "latency_ms": round(latency_ms, 1),
        }
        with _LOCK:
            state = _load_state(cfg)
            state["watch_errors"] = int(state.get("watch_errors", 0)) + 1
            state["watch_last_error"] = err_text
            _save_state(state, cfg)
        _append_journal(err_record, cfg)
        _forward("watch_error", err_record)
        return None
    record = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
        "kind": "watch", "symbol": symbol, "watch": watch,
        "verdict": watch, "reason": note, "confidence": confidence,
        "model": model_name, "latency_ms": round(latency_ms, 1),
    }
    with _LOCK:
        state = _load_state(cfg)
        state["watch_last_error"] = None
        state["last_watch"] = record
        if watch == "QUIET":
            state["watch_quiet"] = int(state.get("watch_quiet", 0)) + 1
            _save_state(state, cfg)
            # Journal QUIET too: journal is the single source for counters.
            _append_journal(record, cfg)
            _forward("watch_quiet", record)
            return None
        state["watch_note"] = int(state.get("watch_note", 0)) + 1
        state["last_note"] = record
        _save_state(state, cfg)
    _append_journal(record, cfg)
    _forward("watch_note", record)
    return record


maybe_watch = watch_check


# ---------------------------------------------------------------------------
# layer B: entry veto (blocks new entries only, fail-open)
# ---------------------------------------------------------------------------
def proposal_dict(proposal: Any) -> dict:
    """Normalise a Proposal object or dict to a small plain dict."""
    if isinstance(proposal, dict):
        raw = proposal
    else:
        raw = {}
        for name in ("scout", "symbol", "entry", "stop", "target",
                     "rationale", "confidence"):
            val = getattr(proposal, name, None)
            if val is not None:
                raw[name] = val
        side = getattr(proposal, "side", None)
        if side is not None:
            raw["side"] = getattr(side, "value", side)
    out: dict = {}
    for name in ("scout", "side", "symbol", "entry", "stop", "target",
                 "rationale", "confidence"):
        if name in raw and raw[name] is not None:
            out[name] = raw[name]
    return out


def build_gate_state(*, symbol: str = "", mark: float = 0.0,
                     equity: float = 0.0, trades_today: int = 0,
                     halted: bool = False,
                     open_position: Any = None) -> dict:
    pos = None
    if isinstance(open_position, dict) and open_position:
        pos = {k: open_position.get(k)
               for k in ("symbol", "side", "entry", "stop", "target", "bars")
               if open_position.get(k) is not None}
    return {
        "mode": "paper", "symbol": symbol,
        "equity": round(float(equity or 0.0), 2),
        "price": float(mark or 0.0),
        "halted": bool(halted),
        "trades_today": int(trades_today or 0),
        "open_position": pos,
    }


def veto_check(
    cfg: Any,
    proposal: Any,
    state_summary: Optional[dict] = None,
    *,
    symbol: str = "",
    transport: Optional[Callable[[str, dict], Any]] = None,
    key: Optional[str] = None,
    models: Optional[list[str]] = None,
    sleep: Optional[Callable[[float], None]] = None,
    now: Optional[float] = None,
) -> dict:
    """Ask the on-duty model to ALLOW or VETO one new paper entry.

    Always returns a dict with verdict ALLOW or VETO.  Fail-open: any error,
    skip or unparsable answer returns ALLOW with a logged reason.
    """
    if not enabled():
        return {"verdict": "ALLOW", "reason": "disabled", "confidence": 0.0,
                "model": "", "latency_ms": 0.0, "skipped": True}
    now_ts = time.time() if now is None else float(now)
    summary = state_summary if isinstance(state_summary, dict) else {}
    prop = proposal_dict(proposal)
    sym = str(symbol or prop.get("symbol") or summary.get("symbol") or "")

    def fail_open(reason: str, model_name: str = "", latency_ms: float = 0.0) -> dict:
        record = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
            "kind": "veto", "symbol": sym, "verdict": "ALLOW",
            "reason": reason, "confidence": 0.0,
            "model": model_name, "latency_ms": round(latency_ms, 1),
            "fail_open": True,
        }
        with _LOCK:
            state = _load_state(cfg)
            state["veto_allow"] = int(state.get("veto_allow", 0)) + 1
            state["last_veto"] = record
            _save_state(state, cfg)
        _append_journal(record, cfg)
        _forward("proposal_allowed", record)
        return {"verdict": "ALLOW", "reason": reason, "confidence": 0.0,
                "model": model_name, "latency_ms": round(latency_ms, 1),
                "fail_open": True}

    if summary.get("halted"):
        return fail_open("fail_open:halted_skip")
    with _LOCK:
        state = _load_state(cfg)
        err = _reserve_call(cfg, state, now_ts)
        if err:
            _save_state(state, cfg)
        else:
            _save_state(state, cfg)
    if err:
        return fail_open(f"fail_open:{err}")

    prompt = VETO_PROMPT + _compact(prop, 1500) + "\nSTATE:\n" + _compact(summary)
    data, meta = call_gemini_meta(prompt, transport=transport, key=key,
                                  models=models, sleep=sleep)
    model_name = str(meta.get("model") or "")
    latency_ms = float(meta.get("latency_ms") or 0.0)
    if not isinstance(data, dict):
        return fail_open(f"fail_open:{meta.get('error') or 'no_answer'}",
                         model_name, latency_ms)
    verdict = str(data.get("verdict") or "").strip().upper()
    if verdict not in ("ALLOW", "VETO"):
        return fail_open("fail_open:invalid_verdict", model_name, latency_ms)
    reason = str(data.get("reason") or "").strip()[:240]
    confidence = _confidence(data.get("confidence"))
    record = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
        "kind": "veto", "symbol": sym, "verdict": verdict,
        "reason": reason, "confidence": confidence,
        "model": model_name, "latency_ms": round(latency_ms, 1),
    }
    with _LOCK:
        state = _load_state(cfg)
        key_counter = "veto_veto" if verdict == "VETO" else "veto_allow"
        state[key_counter] = int(state.get(key_counter, 0)) + 1
        state["last_veto"] = record
        _save_state(state, cfg)
    _append_journal(record, cfg)
    _forward("proposal_vetoed" if verdict == "VETO" else "proposal_allowed", record)
    return {"verdict": verdict, "reason": reason, "confidence": confidence,
            "model": model_name, "latency_ms": round(latency_ms, 1)}


# ---------------------------------------------------------------------------
# journal as the single source for lifetime counters
# ---------------------------------------------------------------------------
_JOURNAL_COUNTER_KEYS = ("watch_quiet", "watch_note", "watch_errors",
                         "veto_allow", "veto_veto")
_COUNTER_WINDOWS = {
    "calls_today": "today (resets 00:00 UTC = 03:30 Tehran)",
    "watch_quiet": "lifetime",
    "watch_note": "lifetime",
    "watch_errors": "lifetime",
    "veto_allow": "lifetime",
    "veto_veto": "lifetime",
    "watch_skipped": "lifetime (state file; skips are not model calls)",
}


def _read_journal(cfg: Any = None) -> list[dict]:
    rows: list[dict] = []
    try:
        target = journal_path(cfg)
        if not target.exists():
            return rows
        with target.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if isinstance(item, dict):
                    rows.append(item)
    except OSError:
        pass
    return rows


def journal_stats(cfg: Any = None, *, state: Optional[dict] = None,
                  now: Optional[float] = None) -> dict:
    """Count decisions from the journal (single source of truth).

    A one-time ``kind: baseline`` row absorbs legacy state-file counters that
    were never journaled before this fix (old quiet watches / errors), so the
    journal keeps both consistency and history.
    """
    rows = _read_journal(cfg)
    counts = {key: 0 for key in _JOURNAL_COUNTER_KEYS}
    last_watch = last_note = last_veto = last_error = None
    has_baseline = False
    for rec in rows:
        kind = str(rec.get("kind") or "").strip().lower()
        if kind == "baseline":
            has_baseline = True
            base = rec.get("counts") if isinstance(rec.get("counts"), dict) else {}
            for key in _JOURNAL_COUNTER_KEYS:
                val = base.get(key)
                if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                    counts[key] += int(val)
        elif kind == "watch":
            watch = str(rec.get("watch") or rec.get("verdict") or "").strip().upper()
            if watch == "NOTE":
                counts["watch_note"] += 1
                last_note = rec
            elif watch == "QUIET":
                counts["watch_quiet"] += 1
            last_watch = rec
        elif kind == "watch_error":
            counts["watch_errors"] += 1
            last_error = rec
        elif kind == "veto":
            verdict = str(rec.get("verdict") or "").strip().upper()
            if verdict == "VETO":
                counts["veto_veto"] += 1
            else:
                counts["veto_allow"] += 1
            last_veto = rec
    if state is not None and not has_baseline:
        excess = {}
        for key in _JOURNAL_COUNTER_KEYS:
            try:
                state_val = int(state.get(key, 0) or 0)
            except (TypeError, ValueError):
                state_val = 0
            gap = state_val - counts[key]
            if gap > 0:
                excess[key] = gap
        if excess:
            ts_now = time.time() if now is None else float(now)
            baseline = {
                "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts_now)),
                "kind": "baseline", "counts": excess,
                "note": "legacy state counters before quiet/error journaling",
            }
            _append_journal(baseline, cfg)
            for key, gap in excess.items():
                counts[key] += gap
            rows.append(baseline)
    return {
        "counts": counts,
        "last_watch": last_watch,
        "last_note": last_note,
        "last_veto": last_veto,
        "last_error": last_error,
        "rows": len(rows),
    }


def _forward(kind: str, record: dict) -> None:
    try:
        from . import analyst_forward
        analyst_forward.forward_event(kind, record)
    except Exception:  # noqa: BLE001 - forwarding is best effort
        pass


# ---------------------------------------------------------------------------
# status visibility
# ---------------------------------------------------------------------------
def status_payload(cfg: Any = None) -> dict:
    """Small dict for the existing engine status JSON.  Never has the key.

    Lifetime counters come from the journal; ``calls_today`` is the only
    today-window counter (resets at 00:00 UTC = 03:30 Tehran).
    """
    state = _load_state(cfg)
    jstats = journal_stats(cfg, state=state)
    counts = jstats["counts"]
    watch_last = state.get("last_watch") or jstats.get("last_watch")
    last_note = state.get("last_note") or jstats.get("last_note")
    last_veto = state.get("last_veto") or jstats.get("last_veto")
    last_error = jstats.get("last_error")
    return {
        "enabled": enabled(),
        "calls_today": int(state.get("calls_today", 0)),
        "daily_cap": daily_cap(),
        "min_interval_sec": min_interval(),
        "watch_every": watch_every(),
        "watch_quiet": int(counts["watch_quiet"]),
        "watch_note": int(counts["watch_note"]),
        "watch_errors": int(counts["watch_errors"]),
        "watch_last_error": state.get("watch_last_error") or None,
        "watch_skipped": int(state.get("watch_skipped", 0)),
        "veto_allow": int(counts["veto_allow"]),
        "veto_veto": int(counts["veto_veto"]),
        "last_watch": watch_last,
        "last_note": last_note,
        "last_veto": last_veto,
        "last_error": last_error,
        "models": model_chain(),
        "market": ("forex" if str(getattr(cfg, "broker", "") or "").lower() == "forex_paper" else "crypto"),
        "counters_source": "journal",
        "journal_rows": jstats["rows"],
        "counters_window": dict(_COUNTER_WINDOWS),
        "today": {
            "day": state.get("day"),
            "calls_today": int(state.get("calls_today", 0)),
            "daily_cap": daily_cap(),
            "window": "today",
            "resets_fa": "۰۰:۰۰ UTC = ۰۳:۳۰ تهران",
        },
        "lifetime": {
            "watch_quiet": int(counts["watch_quiet"]),
            "watch_note": int(counts["watch_note"]),
            "watch_errors": int(counts["watch_errors"]),
            "veto_allow": int(counts["veto_allow"]),
            "veto_veto": int(counts["veto_veto"]),
            "watch_skipped": int(state.get("watch_skipped", 0)),
            "window": "lifetime",
            "source": "journal",
        },
    }


__all__ = [
    "enabled", "api_key", "base_url", "proxy_token", "endpoint_url",
    "model_chain", "daily_cap", "min_interval",
    "watch_every", "journal_path", "state_path", "call_gemini",
    "call_gemini_meta", "extract_json_object", "watch_check", "maybe_watch",
    "veto_check", "proposal_dict", "build_gate_state", "status_payload",
    "journal_stats",
]
