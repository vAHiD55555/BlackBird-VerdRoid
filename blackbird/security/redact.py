"""Global log redaction — ماسک کردن داده‌های حساس قبل از لاگ/خطا/گزارش."""

from __future__ import annotations

import logging
import re
from typing import Any

# ---------- patterns ----------

# GitHub tokens
_RE_GHP = re.compile(r"ghp_[A-Za-z0-9]{20,}")
_RE_GITHUB_PAT = re.compile(r"github_pat_[A-Za-z0-9_]{20,}")

# Bearer / basic auth headers
_RE_BEARER = re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)(\S+)")
_RE_BASIC = re.compile(r"(?i)(authorization\s*[:=]\s*basic\s+)(\S+)")

# key=value pairs for sensitive keys
_SENSITIVE_KEYS = (
    "api_key", "api_secret", "apikey", "api_secret", "secret", "token",
    "password", "passwd", "pwd", "cookie", "set-cookie", "authorization",
    "x-api-key", "access_token", "refresh_token", "client_secret",
    "private_key", "session", "session_token", "auth",
)
# Build regex: (key)(\s*[:=]\s*)(value)
_key_alt = "|".join(re.escape(k) for k in sorted(_SENSITIVE_KEYS, key=len, reverse=True))
_RE_KV = re.compile(
    rf"(?i)\b({_key_alt})\b(\s*[:=]\s*)([^\s,;\"']+)",
)

# sign= query param (bybit/binance)
_RE_SIGN = re.compile(r"(?i)([?&]sign=)([^&\s]+)")

# long hex (>=32) or base64-ish assigned to sensitive context handled by KV;
# also mask standalone long hex strings that look like secrets
_RE_LONG_HEX = re.compile(r"\b[0-9a-fA-F]{40,}\b")

# client secret generic (long base64) after client_secret handled by KV.

MASK = "***"


def redact_text(s: Any) -> str:
    if s is None:
        return ""
    text = s if isinstance(s, str) else str(s)
    text = _RE_GHP.sub("ghp_***", text)
    text = _RE_GITHUB_PAT.sub("github_pat_***", text)
    text = _RE_BEARER.sub(r"\1***", text)
    text = _RE_BASIC.sub(r"\1***", text)
    text = _RE_SIGN.sub(r"\1***", text)
    def _kv_repl(m):
        val = m.group(3)
        if val.lower() in ("bearer", "basic", "***"):
            return m.group(0)
        return f"{m.group(1)}{m.group(2)}{MASK}"
    text = _RE_KV.sub(_kv_repl, text)
    text = _RE_LONG_HEX.sub("***", text)
    return text


def redact_obj(obj: Any) -> Any:
    """Best-effort redaction for arbitrary objects (dicts/lists/strings)."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            lk = str(k).lower()
            if any(sk in lk for sk in ("secret", "token", "password", "cookie", "api_key", "apikey", "sign")):
                out[k] = MASK
            else:
                out[k] = redact_obj(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact_obj(x) for x in obj]
    return obj


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = redact_text(record.msg)
        except Exception:
            pass
        try:
            if record.args:
                if isinstance(record.args, dict):
                    record.args = redact_obj(record.args)
                elif isinstance(record.args, tuple):
                    record.args = tuple(redact_obj(a) for a in record.args)
        except Exception:
            pass
        try:
            if getattr(record, "exc_text", None):
                record.exc_text = redact_text(record.exc_text)
        except Exception:
            pass
        return True


def install_global_redaction() -> None:
    """Attach RedactFilter to root logger handlers and all existing loggers."""
    filt = RedactFilter()
    root = logging.getLogger()
    # ensure a handler exists
    if not root.handlers:
        h = logging.StreamHandler()
        h.addFilter(filt)
        root.addHandler(h)
    else:
        for h in root.handlers:
            h.addFilter(filt)
    root.addFilter(filt)
    for name, lg in list(logging.Logger.manager.loggerDict.items()):
        if isinstance(lg, logging.Logger):
            lg.addFilter(filt)
            for h in lg.handlers:
                h.addFilter(filt)
    # basicConfig handler (if any created later) — patch module-level
    try:
        logging.basicConfig()
    except Exception:
        pass
