"""پاک‌سازی ورودی‌های خبری — جلوگیری از تزریق اسکریپت و XSS.

اصل: «تردید یعنی عدم ورود». اگر خبری حتی یک نشانگر مشکوک داشته باشد،
کل تیتر دور ریخته می‌شود (نه فقط تگ‌ها پاک شوند — چون تگ نابسته مثل
`<img onerror=...` از پاک‌سازی سادهٔ تگ‌ها عبور می‌کند).
"""

from __future__ import annotations

import re

# حد مجازها
MAX_TITLE_CHARS = 400
MAX_TEXT_CHARS = 4000
MAX_ITEMS = 500

# الگوهای خطرناک — اگر هرکدام در تیتر باشد، کل تیتر رد می‌شود.
_DANGEROUS_PATTERNS = [
    re.compile(r"<\s*script", re.IGNORECASE),
    re.compile(r"<\s*/\s*script", re.IGNORECASE),
    re.compile(r"javascript\s*:", re.IGNORECASE),
    re.compile(r"vbscript\s*:", re.IGNORECASE),
    re.compile(r"data\s*:\s*text/html", re.IGNORECASE),
    re.compile(r"onerror\s*=", re.IGNORECASE),
    re.compile(r"onload\s*=", re.IGNORECASE),
    re.compile(r"onclick\s*=", re.IGNORECASE),
    re.compile(r"onmouseover\s*=", re.IGNORECASE),
    re.compile(r"onfocus\s*=", re.IGNORECASE),
    re.compile(r"onanimationstart\s*=", re.IGNORECASE),
    re.compile(r"<\s*iframe", re.IGNORECASE),
    re.compile(r"<\s*object", re.IGNORECASE),
    re.compile(r"<\s*embed", re.IGNORECASE),
    re.compile(r"<\s*svg", re.IGNORECASE),
    re.compile(r"<\s*img", re.IGNORECASE),
    re.compile(r"<\s*body", re.IGNORECASE),
    re.compile(r"<\s*meta", re.IGNORECASE),
    re.compile(r"<\s*link", re.IGNORECASE),
    re.compile(r"<\s*style", re.IGNORECASE),
    re.compile(r"expression\s*\(", re.IGNORECASE),
    re.compile(r"&#x?[0-9a-f]{2,};", re.IGNORECASE),   # entity encoding
]

# تگ‌های HTML باقی‌مانده (برای پاک‌سازی ثانویه)
_HTML_TAG = re.compile(r"<[^>]*>")

# کاراکترهای کنترلی ANSI / اسکیپ
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# نویسه‌های صفرعرض و بایپس
_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")


class UnsafeContent(Exception):
    """محتوای خطرناک شناسایی و کل ورودی رد شد."""


def sanitize_title(raw: str) -> str:
    """تیتر خبر را پاک‌سازی می‌کند. اگر خطرناک بود، استثنا می‌دهد.

    اگر محتوای ورودی خالی یا نامعتبر بود، رشتهٔ خالی برمی‌گرداند و
    فراخوان باید آن را رد کند.
    """
    if not raw or not isinstance(raw, str):
        return ""

    text = raw

    # ۱) حذف نویسه‌های صفرعرض (بایپس فیلترها)
    text = _ZERO_WIDTH.sub("", text)

    # ۲) حذف کاراکترهای کنترلی و ANSI
    text = _ANSI_ESCAPE.sub("", text)
    text = _CONTROL_CHARS.sub("", text)

    # ۳) بررسی الگوهای خطرناک — اگر بود، کل تیتر رد می‌شود
    for pat in _DANGEROUS_PATTERNS:
        if pat.search(text):
            raise UnsafeContent(f"خبر مشکوک (الگوی {pat.pattern!r}) — رد شد")

    # ۴) حذف تگ‌های HTML باقی‌مانده
    text = _HTML_TAG.sub("", text)

    # ۵) پاک‌سازی نهایی
    text = text.strip()

    # ۶) محدودیت طول
    if len(text) > MAX_TITLE_CHARS:
        text = text[:MAX_TITLE_CHARS]

    return text


def sanitize_text(raw: str) -> str:
    """متن کامل خبر را پاک‌سازی می‌کند (بدون رد کردن، فقط پاک‌سازی)."""
    if not raw or not isinstance(raw, str):
        return ""
    text = _ZERO_WIDTH.sub("", raw)
    text = _ANSI_ESCAPE.sub("", text)
    text = _CONTROL_CHARS.sub("", text)
    text = _HTML_TAG.sub("", text)
    text = text.strip()
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS]
    return text


def is_safe_title(raw: str) -> bool:
    """بررسی سریع: آیا تیتر امن است؟ (بدون استثنا)"""
    try:
        sanitize_title(raw)
        return True
    except UnsafeContent:
        return False