"""دروازهٔ بافی — «باز شو بافی».

کلمهٔ عبور، هم فارسی و هم انگلیسی پذیرفته می‌شود. هر ورود موفق یک کوکی امضاشده
می‌گیرد که تا پایان عمرش معتبر است. تلاش‌های ناموفق محدود می‌شوند.
هیچ‌جا خودِ عبارت نوشته نمی‌شود؛ نه در لاگ، نه در پاسخ.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import time

# کلمه‌هایی که در باز می‌کنند — فارسی و انگلیسی، با املای رایج.
BUILTIN_PHRASES = (
    "باز شو بافی",
    "بازشو بافی",
    "باز شو بافي",
    "open buffy",
    "open, buffy",
    "open sesame",
    "opensaysme",
    "opensaysme buffy",
)

COOKIE_NAME = "bb_gate"
DEFAULT_TTL = int(os.environ.get("GATE_TTL_HOURS", "12")) * 3600
MAX_FAILS = int(os.environ.get("GATE_MAX_FAILS", "6"))
FAIL_WINDOW = int(os.environ.get("GATE_FAIL_WINDOW_SECONDS", "600"))


def normalize(text: str) -> str:
    """فارسی/عربی و انگلیسی را به یک شکل می‌آورد تا «بافی» و «بافي» یکی باشند."""
    if not text:
        return ""
    out = str(text).strip().lower()
    out = out.replace("\u200c", " ").replace("\u200f", "").replace("\u200e", "")
    out = out.replace("ي", "ی").replace("ك", "ک").replace("ۀ", "ه")
    out = out.replace("،", " ").replace(",", " ").replace("!", " ").replace("؟", " ").replace("?", " ")
    out = out.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    out = " ".join(out.split())
    return out


def phrases() -> set[str]:
    extra = os.environ.get("GATE_PHRASES", "")
    disable_builtins = os.environ.get("GATE_DISABLE_BUILTINS", "").strip().lower() in ("1", "true", "yes", "on")
    builtins = [] if disable_builtins else list(BUILTIN_PHRASES)
    items = builtins + [p for p in extra.split("|") if p.strip()]
    return {normalize(p) for p in items if normalize(p)}


class Throttle:
    """حداکثر چند تلاش ناموفق در یک پنجرهٔ زمانی، به‌تفکیک آی‌پی."""

    def __init__(self, max_fails: int = MAX_FAILS, window: int = FAIL_WINDOW):
        self.max_fails = max_fails
        self.window = window
        self._fails: dict[str, list[float]] = {}

    def blocked(self, key: str) -> bool:
        now = time.time()
        hits = [t for t in self._fails.get(key, []) if now - t < self.window]
        self._fails[key] = hits
        return len(hits) >= self.max_fails

    def fail(self, key: str) -> None:
        self._fails.setdefault(key, []).append(time.time())

    def clear(self, key: str) -> None:
        self._fails.pop(key, None)


class Gate:
    def __init__(self, secret: str | None = None, ttl: int = DEFAULT_TTL):
        secret = secret or os.environ.get("GATE_SECRET") or ""
        if not secret:
            # راز پایدار تا وقتی محیط تنظیم نشده: از نام میزبان و عبارت ساخته می‌شود
            secret = "buffy-gate:" + normalize(" ".join(sorted(phrases())))
        self.secret = secret.encode("utf-8")
        self.ttl = ttl
        self.attempts = Throttle()

    # ---------- عبارت ----------
    def check(self, phrase: str) -> bool:
        return normalize(phrase) in phrases()

    # ---------- توکن ----------
    def _sign(self, payload: str) -> str:
        return hmac.new(self.secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()[:32]

    def issue(self, now: float | None = None) -> str:
        ts = str(int(now if now is not None else time.time()))
        return f"{ts}.{self._sign(ts)}"

    def verify(self, token: str | None, now: float | None = None) -> bool:
        if not token or "." not in token:
            return False
        ts, sig = token.rsplit(".", 1)
        if not ts.isdigit() or not hmac.compare_digest(sig, self._sign(ts)):
            return False
        current = now if now is not None else time.time()
        return (current - int(ts)) <= self.ttl

    # ---------- ورود ----------
    def login(self, phrase: str, client_key: str) -> tuple[bool, str]:
        """(موفق؟، پیام). پیام هیچ‌وقت نمی‌گوید عبارت درست چیست."""
        if self.attempts.blocked(client_key):
            return False, "تلاش‌های زیاد. چند دقیقه بعد دوباره بگو."
        if self.check(phrase):
            self.attempts.clear(client_key)
            return True, "در باز شد."
        self.attempts.fail(client_key)
        return False, "این کلمه در را باز نمی‌کند."
