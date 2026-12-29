"""Rotating advisor roster for paper-only decisions.

Two advisor members are configured:

* ``gemini``     fixed member, model from ``GEMINI_MODEL`` (default
                 ``gemini-2.5-flash``) and key from ``GEMINI_API_KEY``.
* ``workers-ai`` rotating pool from ``CF_WORKERS_AI_MODELS`` (comma list),
                 credentials from ``CF_ACCOUNT_ID`` / ``CF_API_TOKEN``.

One workers model is selected per decision cycle (round-robin, persisted in
the advisor state file).  Every call has a hard timeout and max-token cap and
makes a single attempt; rate limits set a short cooldown so failures skip the
cycle instead of bursting retries.

If Gemini fails the cycle returns a ``skip`` decision unless
``BLACKBIRD_ALLOW_SOLO_ADVISOR=1``.  Each decision appends one JSON line to
``$BLACKBIRD_VAR_DIR/advisor_decisions.jsonl`` (default ``/var``).

Paper only.  Secrets are read from the environment and redacted from logs.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_WORKERS_MODEL = "@cf/ibm-granite/granite-4.0-h-micro"
DEFAULT_TIMEOUT = 20.0
DEFAULT_MAX_TOKENS = 128
DEFAULT_RATE_LIMIT_BACKOFF = 0.5
MAX_LOG_RAW_CHARS = 2000

SYSTEM_PROMPT = (
    "You are an advisor for BlackBird paper trading. "
    "Given the candle context, reply with JSON only, no prose: "
    '{"signal":"BUY|SELL|HOLD","confidence":0.0,"reason":"max 15 words"}. '
    "No prices, stops, targets, size or leverage. "
    "If the picture is unclear, answer HOLD. Paper only."
)

_APPEND_LOCK = threading.RLock()
_STATE_LOCK = threading.RLock()
_SLEEP: Callable[[float], None] = time.sleep


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on", "y")


def _env(name: str, default: str = "", env: Optional[Mapping[str, str]] = None) -> str:
    source = env if env is not None else os.environ
    value = source.get(name)
    if value is None:
        return default
    return str(value).strip()


def roster_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Roster advisor is opt-in for the paper engine."""
    return _truthy(_env("BLACKBIRD_ADVISOR_ROSTER", "", env))


def allow_solo_advisor(env: Optional[Mapping[str, str]] = None) -> bool:
    return _truthy(_env("BLACKBIRD_ALLOW_SOLO_ADVISOR", "", env))


def gemini_model(env: Optional[Mapping[str, str]] = None) -> str:
    return _env("GEMINI_MODEL", DEFAULT_GEMINI_MODEL, env) or DEFAULT_GEMINI_MODEL


def gemini_api_key(env: Optional[Mapping[str, str]] = None) -> str:
    return _env("GEMINI_API_KEY", "", env)


def workers_models(env: Optional[Mapping[str, str]] = None) -> list[str]:
    raw = _env("CF_WORKERS_AI_MODELS", "", env)
    models = [part.strip() for part in raw.replace(";", ",").split(",")
              if part.strip()]
    return models or [DEFAULT_WORKERS_MODEL]


def cf_account_id(env: Optional[Mapping[str, str]] = None) -> str:
    return (_env("CF_ACCOUNT_ID", "", env)
            or _env("CLOUDFLARE_ACCOUNT_ID", "", env))


def cf_api_token(env: Optional[Mapping[str, str]] = None) -> str:
    return (_env("CF_API_TOKEN", "", env)
            or _env("CLOUDFLARE_API_TOKEN", "", env))


def _var_dir_override(var_dir: Optional[Any] = None) -> Optional[Path]:
    return Path(var_dir) if var_dir not in (None, "") else None


def default_var_dir(env: Optional[Mapping[str, str]] = None,
                    var_dir: Optional[Any] = None) -> Path:
    if var_dir not in (None, ""):
        return Path(var_dir)
    raw = _env("BLACKBIRD_VAR_DIR", "", env)
    return Path(raw) if raw else Path("/var")


def decisions_log_path(var_dir: Optional[Any] = None,
                       env: Optional[Mapping[str, str]] = None) -> Path:
    return default_var_dir(env, var_dir) / "advisor_decisions.jsonl"


def roster_state_path(var_dir: Optional[Any] = None,
                      env: Optional[Mapping[str, str]] = None) -> Path:
    return default_var_dir(env, var_dir) / "advisor_roster_state.json"


def _read_json(path: Path) -> dict:
    try:
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _short_model_name(model: str) -> str:
    name = str(model or "").strip()
    if not name:
        return "unknown"
    tail = name.rsplit("/", 1)[-1]
    head = re.split(r"[-_.]", tail, maxsplit=1)[0].strip().lower()
    return head or tail.lower()


def _member_label(member: str, model: str) -> str:
    if member == "gemini":
        return "gemini"
    return _short_model_name(model)


def _candle_value(candle: Any, key: str, default: float = 0.0) -> float:
    if isinstance(candle, Mapping):
        val = candle.get(key, default)
    else:
        val = getattr(candle, key, default)
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def build_messages(symbol: str, interval: str,
                   candles: Optional[Sequence[Any]] = None) -> list[dict]:
    rows = list(candles or [])[-12:]
    lines = []
    for idx, c in enumerate(rows):
        lines.append(
            f"{idx}|{_candle_value(c, 'ts'):.0f}|"
            f"{_candle_value(c, 'open'):.6f}|{_candle_value(c, 'high'):.6f}|"
            f"{_candle_value(c, 'low'):.6f}|{_candle_value(c, 'close'):.6f}|"
            f"{_candle_value(c, 'volume'):.4f}")
    user = (
        f"symbol={symbol} interval={interval} bars={len(rows)} "
        "columns=i|ts|open|high|low|close|volume\n" + "\n".join(lines) +
        "\nReturn the JSON now.")
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def parse_answer(text: str) -> dict:
    raw = str(text or "").strip()
    obj: Optional[dict] = None
    match = re.search(r"\{[\s\S]*\}", raw)
    if match:
        try:
            candidate = json.loads(match.group(0))
            if isinstance(candidate, dict):
                obj = candidate
        except (ValueError, TypeError):
            obj = None
    signal = ""
    confidence = 0.0
    reason = ""
    if obj is not None:
        signal = str(obj.get("signal") or obj.get("side") or
                     obj.get("direction") or obj.get("decision") or
                     "").strip().upper()
        reason = str(obj.get("reason") or obj.get("rationale") or "").strip()
        try:
            confidence = float(obj.get("confidence", 0.0) or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence > 1.0 and confidence <= 100.0:
            confidence /= 100.0
        confidence = max(0.0, min(1.0, confidence))
    if signal not in ("BUY", "SELL", "HOLD", "SKIP"):
        found = re.search(r"\b(BUY|SELL|HOLD|SKIP)\b", raw.upper())
        signal = found.group(1) if found else ""
        if not reason:
            reason = re.sub(r"\s+", " ", raw).strip()[:160]
    reason = re.sub(r"\s+", " ", reason).strip()[:200]
    if reason == "":
        reason = "no reason given" if signal else ""
    return {"signal": signal or None, "confidence": round(confidence, 4),
            "reason": reason}


def _extract_text(result: Any) -> str:
    if isinstance(result, str):
        return result
    if not isinstance(result, dict):
        return ""
    if isinstance(result.get("response"), str):
        return result["response"]
    if isinstance(result.get("output_text"), str):
        return result["output_text"]
    choices = result.get("choices")
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            return msg["content"]
    if isinstance(result.get("text"), str):
        return result["text"]
    parts = result.get("parts")
    if isinstance(parts, list):
        return "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
    candidates = result.get("candidates")
    if isinstance(candidates, list) and candidates:
        content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
        if isinstance(content, dict):
            ps = content.get("parts")
            if isinstance(ps, list):
                return "".join(str(p.get("text", "")) for p in ps if isinstance(p, dict))
    return ""


def _is_rate_limit(status: Optional[int], error: Any) -> bool:
    if status == 429:
        return True
    text = str(error or "").lower()
    return "429" in text or "rate limit" in text or "too many requests" in text


def _redact_text(value: Any, secrets: Sequence[str]) -> str:
    text = str(value or "")
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    text = re.sub(r"(?i)(key|token|authorization)=([^&\s]+)", r"\1=[redacted]", text)
    text = re.sub(r"(?i)Bearer\s+[A-Za-z0-9._\-]+", "Bearer [redacted]", text)
    return text


def _redact_record(value: Any, secrets: Sequence[str]) -> Any:
    if isinstance(value, dict):
        return {k: _redact_record(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_record(v, secrets) for v in value]
    if isinstance(value, str):
        return _redact_text(value, secrets)
    return value


class AdvisorRoster:
    """One roster decision: fixed Gemini + rotating Workers AI model."""

    def __init__(self, *, var_dir: Optional[Any] = None,
                 env: Optional[Mapping[str, str]] = None,
                 gemini_transport: Optional[Callable[[str, dict], Any]] = None,
                 workers_transport: Optional[Callable[[str, dict], Any]] = None,
                 now_fn: Optional[Callable[[], float]] = None,
                 sleep_fn: Optional[Callable[[float], None]] = None) -> None:
        self.var_dir = _var_dir_override(var_dir)
        self._env = env
        self.gemini_transport = gemini_transport
        self.workers_transport = workers_transport
        self._now = now_fn or time.time
        self._sleep = sleep_fn or _SLEEP

    # ---------- environment ----------
    def _get(self, name: str, default: str = "") -> str:
        return _env(name, default, self._env)

    def _timeout(self) -> float:
        try:
            return max(0.1, float(self._get("BLACKBIRD_ADVISOR_TIMEOUT",
                                            str(DEFAULT_TIMEOUT))))
        except ValueError:
            return DEFAULT_TIMEOUT

    def _max_tokens(self) -> int:
        try:
            return max(1, int(self._get("BLACKBIRD_ADVISOR_MAX_TOKENS",
                                        str(DEFAULT_MAX_TOKENS))))
        except ValueError:
            return DEFAULT_MAX_TOKENS

    def _backoff(self) -> float:
        try:
            return max(0.0, float(self._get("BLACKBIRD_ADVISOR_RATE_LIMIT_BACKOFF",
                                            str(DEFAULT_RATE_LIMIT_BACKOFF))))
        except ValueError:
            return DEFAULT_RATE_LIMIT_BACKOFF

    def _log_path(self) -> Path:
        return decisions_log_path(self.var_dir, self._env)

    def _state_path(self) -> Path:
        return roster_state_path(self.var_dir, self._env)

    # ---------- state / rotation ----------
    def _next_workers_model(self) -> str:
        pool = workers_models(self._env)
        if not pool:
            return ""
        path = self._state_path()
        with _STATE_LOCK:
            state = _read_json(path)
            try:
                index = int(state.get("workers_index", 0) or 0) % len(pool)
            except (TypeError, ValueError):
                index = 0
            model = pool[index]
            state["workers_index"] = (index + 1) % len(pool)
            state["workers_cycle"] = int(state.get("workers_cycle", 0) or 0) + 1
            _write_json(path, state)
        return model

    def _in_cooldown(self, provider: str) -> bool:
        state = _read_json(self._state_path())
        until = float((state.get("backoff") or {}).get(provider, 0.0) or 0.0)
        return self._now() < until

    def _mark_rate_limit(self, provider: str) -> None:
        wait = self._backoff()
        if wait <= 0:
            return
        path = self._state_path()
        with _STATE_LOCK:
            state = _read_json(path)
            backoff = dict(state.get("backoff") or {})
            backoff[provider] = self._now() + wait
            state["backoff"] = backoff
            _write_json(path, state)

    # ---------- HTTP calls ----------
    def _gemini_url(self, model: str) -> str:
        return (f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model}:generateContent")

    def _call_gemini(self, model: str, messages: list[dict]) -> dict:
        provider = "gemini"
        key = gemini_api_key(self._env)
        started = time.time()
        if not key:
            return {"ok": False, "text": "", "latency_ms": 0.0, "status": None,
                    "error": "missing_gemini_api_key", "rate_limited": False}
        if self._in_cooldown(provider):
            return {"ok": False, "text": "", "latency_ms": 0.0, "status": 429,
                    "error": "rate_limited_cooldown", "rate_limited": True}
        text_prompt = "\n\n".join(str(m.get("content", "")) for m in messages)
        cap = self._max_tokens()
        timeout = self._timeout()
        payload = {
            "contents": [{"role": "user", "parts": [{"text": text_prompt}]}],
            "generationConfig": {"maxOutputTokens": cap, "temperature": 0.1},
        }
        status: Optional[int] = None
        try:
            if self.gemini_transport is not None:
                data = self.gemini_transport(model, payload)
            else:
                req = urllib.request.Request(
                    self._gemini_url(model),
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json",
                             "x-goog-api-key": key,
                             "User-Agent": "BlackBird-Core/advisor-roster"},
                    method="POST")
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    status = getattr(resp, "status", None) or 200
                    data = json.loads(resp.read(1_000_000).decode("utf-8"))
            latency_ms = round((time.time() - started) * 1000.0, 1)
            if not isinstance(data, dict):
                return {"ok": False, "text": "", "latency_ms": latency_ms,
                        "status": status, "error": "invalid_response",
                        "rate_limited": False}
            err = data.get("error")
            if err:
                err_status = (err.get("code") if isinstance(err, dict) else None) or status
                err_text = (err.get("message") if isinstance(err, dict) else str(err)) or "gemini_error"
                rate = _is_rate_limit(err_status, err_text)
                if rate:
                    self._mark_rate_limit(provider)
                    self._sleep(self._backoff())
                return {"ok": False, "text": "", "latency_ms": latency_ms,
                        "status": err_status,
                        "error": f"HTTP {err_status}: {err_text}" if err_status else err_text,
                        "rate_limited": rate}
            text = _extract_text(data).strip()
            ok = bool(text)
            return {"ok": ok, "text": text, "latency_ms": latency_ms,
                    "status": status or 200,
                    "error": "" if ok else "empty_reply",
                    "rate_limited": False}
        except urllib.error.HTTPError as exc:
            latency_ms = round((time.time() - started) * 1000.0, 1)
            try:
                body = exc.read(500).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                body = ""
            rate = _is_rate_limit(exc.code, body)
            if rate:
                self._mark_rate_limit(provider)
                self._sleep(self._backoff())
            return {"ok": False, "text": "", "latency_ms": latency_ms,
                    "status": exc.code,
                    "error": f"HTTP {exc.code}: {body[:200]}",
                    "rate_limited": rate}
        except Exception as exc:  # noqa: BLE001 - advisor failures never raise
            return {"ok": False, "text": "",
                    "latency_ms": round((time.time() - started) * 1000.0, 1),
                    "status": status,
                    "error": f"{type(exc).__name__}: {str(exc)[:160]}",
                    "rate_limited": False}

    def _workers_url(self, account_id: str, model: str) -> str:
        return (f"https://api.cloudflare.com/client/v4/accounts/"
                f"{account_id}/ai/run/{model}")

    def _call_workers(self, model: str, messages: list[dict]) -> dict:
        provider = "workers-ai"
        started = time.time()
        if not model:
            return {"ok": False, "text": "", "latency_ms": 0.0, "status": None,
                    "error": "no_workers_ai_models", "rate_limited": False}
        account = cf_account_id(self._env)
        token = cf_api_token(self._env)
        if not account or not token:
            return {"ok": False, "text": "", "latency_ms": 0.0, "status": None,
                    "error": "missing_cloudflare_credentials",
                    "rate_limited": False}
        if self._in_cooldown(provider):
            return {"ok": False, "text": "", "latency_ms": 0.0, "status": 429,
                    "error": "rate_limited_cooldown", "rate_limited": True}
        cap = self._max_tokens()
        timeout = self._timeout()
        payload = {"messages": messages, "max_tokens": cap,
                   "temperature": 0.1}
        status: Optional[int] = None
        try:
            if self.workers_transport is not None:
                data = self.workers_transport(model, payload)
            else:
                req = urllib.request.Request(
                    self._workers_url(account, model),
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Authorization": f"Bearer {token}",
                             "Content-Type": "application/json",
                             "User-Agent": "BlackBird-Core/advisor-roster"},
                    method="POST")
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    status = getattr(resp, "status", None) or 200
                    data = json.loads(resp.read(1_000_000).decode("utf-8"))
            latency_ms = round((time.time() - started) * 1000.0, 1)
            if not isinstance(data, dict):
                return {"ok": False, "text": "", "latency_ms": latency_ms,
                        "status": status, "error": "invalid_response",
                        "rate_limited": False}
            errors = data.get("errors")
            explicit_error = data.get("error")
            if data.get("success") is False or explicit_error or (errors and not data.get("result")):
                detail: Any = explicit_error or errors or "workers_ai_error"
                err_status = status
                if isinstance(detail, list) and detail:
                    first = detail[0]
                    if isinstance(first, dict):
                        err_status = first.get("code") or err_status
                    detail = detail[0]
                elif isinstance(detail, dict):
                    err_status = detail.get("code") or err_status
                err_text = json.dumps(detail, ensure_ascii=False)[:240] if not isinstance(detail, str) else detail
                rate = _is_rate_limit(err_status, err_text)
                if rate:
                    self._mark_rate_limit(provider)
                    self._sleep(self._backoff())
                return {"ok": False, "text": "", "latency_ms": latency_ms,
                        "status": err_status,
                        "error": f"HTTP {err_status}: {err_text}" if err_status else err_text,
                        "rate_limited": rate}
            result = data.get("result")
            if isinstance(result, dict) and isinstance(result.get("result"), dict):
                result = result.get("result")
            text = _extract_text(result if result is not None else data).strip()
            ok = bool(text)
            return {"ok": ok, "text": text, "latency_ms": latency_ms,
                    "status": status or 200,
                    "error": "" if ok else "empty_reply",
                    "rate_limited": False}
        except urllib.error.HTTPError as exc:
            latency_ms = round((time.time() - started) * 1000.0, 1)
            try:
                body = exc.read(500).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                body = ""
            rate = _is_rate_limit(exc.code, body)
            if rate:
                self._mark_rate_limit(provider)
                self._sleep(self._backoff())
            return {"ok": False, "text": "", "latency_ms": latency_ms,
                    "status": exc.code,
                    "error": f"HTTP {exc.code}: {body[:200]}",
                    "rate_limited": rate}
        except Exception as exc:  # noqa: BLE001 - advisor failures never raise
            return {"ok": False, "text": "",
                    "latency_ms": round((time.time() - started) * 1000.0, 1),
                    "status": status,
                    "error": f"{type(exc).__name__}: {str(exc)[:160]}",
                    "rate_limited": False}

    # ---------- decision ----------
    def _member_record(self, member: str, model: str, reply: dict) -> dict:
        ok = bool(reply.get("ok"))
        raw = str(reply.get("text", "") or "")
        parsed = parse_answer(raw) if ok else {"signal": None, "confidence": 0.0,
                                               "reason": ""}
        return {
            "member": member,
            "model": model,
            "raw": raw[:MAX_LOG_RAW_CHARS],
            "signal": parsed.get("signal") if ok else None,
            "confidence": float(parsed.get("confidence", 0.0) or 0.0),
            "reason": str(parsed.get("reason") or ""),
            "latency_ms": float(reply.get("latency_ms", 0.0) or 0.0),
            "error": str(reply.get("error", "") or ""),
        }

    def decide(self, symbol: str, candles: Optional[Sequence[Any]] = None, *,
               cycle_id: Optional[Any] = None, interval: str = "60",
               messages: Optional[list[dict]] = None,
               now: Optional[float] = None,
               write_log: bool = True) -> dict:
        now_ts = float(now) if now is not None else float(self._now())
        if cycle_id is None:
            cycle_id = f"{int(now_ts * 1000)}"
        cycle_id = str(cycle_id)
        prompt = messages if messages is not None else build_messages(
            symbol, interval, candles)

        g_model = gemini_model(self._env)
        g_reply = self._call_gemini(g_model, prompt)
        g_record = self._member_record("gemini", g_model, g_reply)

        w_model = self._next_workers_model()
        allow_solo = allow_solo_advisor(self._env)
        if not g_reply.get("ok") and not allow_solo:
            w_record = {
                "member": "workers-ai", "model": w_model, "raw": "",
                "signal": None, "confidence": 0.0, "reason": "",
                "latency_ms": 0.0,
                "error": "skipped_gemini_failed",
            }
        else:
            w_reply = self._call_workers(w_model, prompt)
            w_record = self._member_record("workers-ai", w_model, w_reply)

        members = [g_record, w_record]
        g_ok = bool(g_record["signal"])
        w_ok = bool(w_record["signal"])
        g_sig = str(g_record["signal"] or "").upper()
        w_sig = str(w_record["signal"] or "").upper()

        answered = []
        if g_ok:
            answered.append("gemini")
        if w_ok:
            answered.append(_member_label("workers-ai", w_model))
        roster = "+".join(answered) if answered else "none"

        if not g_reply.get("ok"):
            if not allow_solo:
                final_decision = "skip"
                combine_rule = "gemini_required_skip"
            elif w_ok:
                final_decision = w_sig
                combine_rule = "allow_solo_workers"
            else:
                final_decision = "skip"
                combine_rule = "no_advisor_answered"
        elif not w_ok:
            final_decision = g_sig
            combine_rule = "gemini_only_workers_failed"
        elif g_sig and w_sig and g_sig == w_sig:
            final_decision = g_sig
            combine_rule = "unanimous"
        else:
            final_decision = "skip"
            combine_rule = "disagreement_skip"

        secrets = [gemini_api_key(self._env), cf_api_token(self._env),
                   cf_account_id(self._env)]
        record = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                       time.gmtime(now_ts)),
            "symbol": str(symbol),
            "cycle_id": cycle_id,
            "roster": roster,
            "members": members,
            "final_decision": final_decision,
            "combine_rule": combine_rule,
        }
        record = _redact_record(record, secrets)
        if write_log:
            self._append_log(record)
        return record

    def _append_log(self, record: dict) -> bool:
        target = self._log_path()
        try:
            with _APPEND_LOCK:
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False,
                                        default=str) + "\n")
            return True
        except OSError:
            return False


def run_roster_decision(symbol: str, candles: Optional[Sequence[Any]] = None, *,
                        cycle_id: Optional[Any] = None, interval: str = "60",
                        var_dir: Optional[Any] = None,
                        env: Optional[Mapping[str, str]] = None,
                        gemini_transport: Optional[Callable[[str, dict], Any]] = None,
                        workers_transport: Optional[Callable[[str, dict], Any]] = None,
                        now: Optional[float] = None,
                        write_log: bool = True) -> dict:
    return AdvisorRoster(var_dir=var_dir, env=env,
                         gemini_transport=gemini_transport,
                         workers_transport=workers_transport).decide(
        symbol, candles, cycle_id=cycle_id, interval=interval,
        now=now, write_log=write_log)


# ---------------------------------------------------------------------------
# JSONL reading + per-roster performance (used by CLI and dashboard)
# ---------------------------------------------------------------------------
def resolve_decisions_path(path: Optional[Any] = None,
                           env: Optional[Mapping[str, str]] = None) -> Path:
    if path not in (None, ""):
        return Path(path)
    for name in ("BLACKBIRD_ADVISOR_DECISIONS",
                 "BLACKBIRD_ADVISOR_DECISIONS_LOG",
                 "BLACKBIRD_ADVISOR_DECISIONS_PATH",
                 "ADVISOR_DECISIONS_LOG",
                 "ADVISOR_DECISIONS_PATH"):
        raw = _env(name, "", env)
        if raw:
            return Path(raw)
    return decisions_log_path(None, env)


def read_decisions(path: Optional[Any] = None,
                   env: Optional[Mapping[str, str]] = None) -> list[dict]:
    target = resolve_decisions_path(path, env)
    out: list[dict] = []
    try:
        if not target.exists():
            return out
        with target.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if isinstance(item, dict):
                    out.append(item)
    except OSError:
        return []
    return out


def load_closed_by_cycle(path: Optional[Any] = None,
                         state_path: Optional[Any] = None,
                         env: Optional[Mapping[str, str]] = None) -> dict[str, dict]:
    """Load closed trades keyed by trade id (the proposal/cycle id)."""
    decisions_path = resolve_decisions_path(path, env)
    candidates: list[Path] = []
    if state_path not in (None, ""):
        candidates.append(Path(state_path))
    raw_state = _env("BLACKBIRD_LIVE_STATE", "", env)
    if raw_state:
        candidates.append(Path(raw_state))
    candidates.append(decisions_path.parent / "live_state.json")
    candidates.append(decisions_path.parent / "live_state_forex.json")
    var_env = _env("BLACKBIRD_VAR_DIR", "", env)
    if var_env:
        candidates.append(Path(var_env) / "live_state.json")
    candidates.append(Path("/var/live_state.json"))
    out: dict[str, dict] = {}
    seen: set[Path] = set()
    for candidate in candidates:
        try:
            key = candidate.resolve()
        except OSError:
            key = candidate
        if key in seen:
            continue
        seen.add(key)
        data = _read_json(candidate)
        closed = data.get("closed")
        if not isinstance(closed, list):
            continue
        for trade in closed:
            if not isinstance(trade, dict):
                continue
            tid = str(trade.get("id") or trade.get("cycle_id") or "")
            if tid:
                out[tid] = trade
    return out


def summarize_decisions(path: Optional[Any] = None,
                        state_path: Optional[Any] = None,
                        env: Optional[Mapping[str, str]] = None) -> list[dict]:
    """Aggregate advisor JSONL per roster pair."""
    records = read_decisions(path, env)
    trades = load_closed_by_cycle(path, state_path, env)
    groups: dict[str, dict] = {}
    for rec in records:
        roster = str(rec.get("roster") or "unknown")
        g = groups.setdefault(roster, {
            "roster": roster, "decisions": 0, "pair_decisions": 0,
            "agreed": 0, "wins": 0, "losses": 0, "matched_trades": 0,
            "fee_sum": 0.0, "net_pnl": 0.0,
        })
        g["decisions"] += 1
        members = rec.get("members") or []
        signals = []
        for member in members:
            if not isinstance(member, dict):
                continue
            sig = member.get("signal")
            if sig not in (None, "") and str(member.get("error") or "") == "":
                signals.append(str(sig).strip().upper())
        if len(signals) >= 2:
            g["pair_decisions"] += 1
            if len(set(signals)) == 1:
                g["agreed"] += 1

        cycle_id = str(rec.get("cycle_id") or "")
        trade_rows = []
        if isinstance(rec.get("trade"), dict):
            trade_rows.append(rec["trade"])
        elif isinstance(rec.get("closed"), dict):
            trade_rows.append(rec["closed"])
        elif isinstance(rec.get("outcome"), dict) and (
                "pnl" in rec["outcome"] or "fee" in rec["outcome"]):
            trade_rows.append(rec["outcome"])
        if not trade_rows and cycle_id and cycle_id in trades:
            trade_rows.append(trades[cycle_id])
        for trade in trade_rows:
            try:
                pnl = float(trade.get("pnl", 0.0) or 0.0)
                fee = float(trade.get("fee", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            g["matched_trades"] += 1
            g["fee_sum"] += fee
            g["net_pnl"] += pnl
            if pnl > 0:
                g["wins"] += 1
            elif pnl < 0:
                g["losses"] += 1

    rows: list[dict] = []
    for roster in sorted(groups):
        g = groups[roster]
        pair_n = int(g["pair_decisions"])
        matched = int(g["matched_trades"])
        rows.append({
            "roster": roster,
            "decisions": int(g["decisions"]),
            "agreement_rate": round(g["agreed"] / pair_n, 4) if pair_n else 0.0,
            "wins": int(g["wins"]),
            "losses": int(g["losses"]),
            "avg_fee": round(g["fee_sum"] / matched, 8) if matched else 0.0,
            "net_pnl": round(float(g["net_pnl"]), 6),
        })
    return rows


def format_table(rows: Sequence[Mapping[str, Any]]) -> str:
    headers = ["roster", "decisions", "agreement", "wins", "losses",
               "avg_fee", "net_pnl"]
    data = []
    for row in rows:
        data.append([
            str(row.get("roster", "unknown")),
            str(int(row.get("decisions", 0) or 0)),
            f"{float(row.get('agreement_rate', 0.0) or 0.0):.2%}",
            str(int(row.get("wins", 0) or 0)),
            str(int(row.get("losses", 0) or 0)),
            f"{float(row.get('avg_fee', 0.0) or 0.0):.6f}",
            f"{float(row.get('net_pnl', 0.0) or 0.0):.4f}",
        ])
    widths = [len(h) for h in headers]
    for row in data:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    def line(cells: Sequence[str]) -> str:
        return "  ".join(str(c).ljust(widths[i]) for i, c in enumerate(cells))
    out = [line(headers), line(["-" * w for w in widths])]
    out.extend(line(row) for row in data)
    return "\n".join(out)


decide = run_roster_decision
