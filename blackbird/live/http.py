"""کلاینت HTTP کوچک (فقط standard library) + امضای HMAC."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional, Callable

UA = "BlackBird/1.0 (+rule-first)"


class LiveError(RuntimeError):
    """هر خطای زیرساخت زنده (شبکه/بروکر/فید)."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status

    @property
    def retryable(self) -> bool:
        # 408, 425, 429, 5xx, network/timeout
        return self.status is None or self.status >= 500 or self.status in (408, 425, 429)


RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


def _request(url: str, method: str, headers: Dict[str, str],
             body: Optional[bytes], timeout: float) -> Any:
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:      # 4xx/5xx
        detail = exc.read()[:300].decode("utf-8", "replace")
        raise LiveError(f"HTTP {exc.code} {url}: {detail}", status=exc.code) from exc
    except urllib.error.URLError as exc:
        raise LiveError(f"network {url}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise LiveError(f"timeout {url}") from exc
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise LiveError(f"bad json from {url}") from exc


def get_json(url: str, headers: Optional[Dict[str, str]] = None,
             timeout: float = 6.0) -> Any:
    return _request(url, "GET", headers or {}, None, timeout)


def post_json(url: str, payload: Dict[str, Any],
              headers: Optional[Dict[str, str]] = None,
              timeout: float = 8.0) -> Any:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    return _request(url, "POST", h, body, timeout)


def sign_hmac(secret: str, message: str) -> str:
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def now_ms() -> int:
    return int(time.time() * 1000)


def with_retries(fn: Callable[[], Any], attempts: int = 2, delay: float = 0.4,
                 factor: float = 2.0, max_delay: float = 8.0,
                 sleep: Optional[Callable[[float], None]] = None) -> Any:
    """تلاش مجدد با backoff نمایی؛ فقط خطاهای گذرا (شبکه/429/5xx).

    خطاهای دائمی مثل 403/404 بلافاصله بالا می‌روند تا فید سریع به منبع بعدی برود.
    """
    last: LiveError | None = None
    sleeper = sleep or time.sleep
    for i in range(max(1, attempts)):
        try:
            return fn()
        except LiveError as exc:
            last = exc
            if i + 1 >= attempts or not exc.retryable:
                break
            sleeper(min(max_delay, delay * (factor ** i)))
    assert last is not None
    raise LiveError(str(last), status=last.status)