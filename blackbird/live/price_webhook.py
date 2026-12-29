"""Signed price webhook sender (HMAC-SHA256, retry 3 times, drop-with-log).

The feed process is fail-open when the URL is unset: it logs and keeps
running. Trading decisions stay fail-closed: stale/failed price data must
never create an entry.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Optional

URL_ENV = "BLACKBIRD_PRICE_WEBHOOK_URL"
SECRET_ENV = "BLACKBIRD_PRICE_WEBHOOK_SECRET"
SIGNATURE_HEADER = "X-BlackBird-Signature"
SIGNATURE_ALG_HEADER = "X-BlackBird-Signature-Alg"
DEFAULT_RETRIES = 3
DEFAULT_BACKOFF = 0.5

logger = logging.getLogger("blackbird.price_webhook")


def iso_utc(ts: Optional[float] = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ",
                         time.gmtime(float(ts if ts is not None else time.time())))


def build_price_payload(*, symbol: str, timeframe: str, last_close: float,
                        candle_timestamps: list, indicators: dict,
                        source: str, processed_at: Optional[str] = None,
                        stale: bool = False) -> Dict[str, Any]:
    """Build the exact signed payload for one processed price cycle."""
    return {
        "symbol": str(symbol).upper(),
        "timeframe": str(timeframe),
        "last_close": float(last_close),
        "candle_timestamps": list(candle_timestamps),
        "indicators": dict(indicators or {}),
        "processed_at": processed_at or iso_utc(),
        "source": str(source or "unknown"),
        "stale": bool(stale),
    }


def encode_payload(payload: Dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"),
                      sort_keys=True).encode("utf-8")


def sign_body(secret: str, body: bytes | str) -> str:
    raw = body.encode("utf-8") if isinstance(body, str) else bytes(body)
    return hmac.new(str(secret or "").encode("utf-8"), raw,
                    hashlib.sha256).hexdigest()


def verify_signature(secret: str, body: bytes | str, signature: str) -> bool:
    given = str(signature or "").strip()
    if given.lower().startswith("sha256="):
        given = given.split("=", 1)[1]
    expected = sign_body(secret, body)
    return hmac.compare_digest(expected, given)


def _default_poster(url: str, body: bytes, headers: Dict[str, str],
                    timeout: float) -> int:
    req = urllib.request.Request(url, data=body, method="POST")
    for key, value in headers.items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
            return int(getattr(resp, "status", 200) or 200)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}") from exc


def deliver_price_webhook(url: Optional[str], secret: Optional[str],
                          payload: Dict[str, Any], *,
                          retries: int = DEFAULT_RETRIES,
                          backoff: float = DEFAULT_BACKOFF,
                          timeout: float = 8.0,
                          poster: Optional[Callable[[str, bytes, Dict[str, str], float], Any]] = None,
                          sleeper: Optional[Callable[[float], None]] = None,
                          log: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """POST one signed payload; retry ``retries`` times with backoff.

    Returns a result dict. It never raises: after the last failed retry the
    payload is dropped with a log line, and the feed process continues.
    """
    log = log or logger
    sleeper = sleeper or time.sleep
    url = (url if url is not None else os.environ.get(URL_ENV, "")).strip()
    if secret is None:
        secret = os.environ.get(SECRET_ENV, "")
    if not url:
        log.warning("price webhook URL is unset (%s); feed continues fail-open", URL_ENV)
        return {"delivered": False, "skipped": True, "attempts": 0,
                "reason": "url_unset", "error": ""}

    body = encode_payload(payload)
    signature = sign_body(secret or "", body)
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "BlackBird-Feed/1.0",
        SIGNATURE_HEADER: signature,
        SIGNATURE_ALG_HEADER: "HMAC-SHA256",
    }
    post = poster or _default_poster
    retries = max(0, int(retries))
    total_attempts = retries + 1
    last_error = ""
    for attempt in range(1, total_attempts + 1):
        try:
            result = post(url, body, headers, timeout)
            status = result if isinstance(result, int) else getattr(result, "status", 200)
            if isinstance(status, int) and not (200 <= status < 300):
                raise RuntimeError(f"HTTP {status}")
            return {"delivered": True, "skipped": False, "attempts": attempt,
                    "status": status, "reason": "", "error": ""}
        except Exception as exc:  # noqa: BLE001 - drop after retries, never crash feed
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < total_attempts:
                delay = max(0.0, float(backoff)) * (2 ** (attempt - 1))
                log.warning("price webhook attempt %d/%d failed: %s; retry in %.2fs",
                            attempt, total_attempts, last_error, delay)
                sleeper(delay)
    log.error("price webhook dropped after %d attempts: %s",
              total_attempts, last_error)
    return {"delivered": False, "skipped": False,
            "attempts": total_attempts, "reason": "dropped", "error": last_error}


def webhook_settings() -> tuple[str, str]:
    return (os.environ.get(URL_ENV, "").strip(),
            os.environ.get(SECRET_ENV, "").strip())
