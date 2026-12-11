"""اجرای داشبورد BlackBird روی سرور (برابر با متغیرهای محیطی ابر).

  python run_dashboard.py          # پورت 20089، هاست 0.0.0.0
  PORT=5000 python run_dashboard.py # پورت سفارشی
  BLACKBIRD_QUIET=0 python run_dashboard.py  # لاگ‌های درخواست‌ها

اگر فایل .env کنار همین فایل باشد، قبل از بارگذاری سرور خوانده می‌شود؛
متغیرهای محیطی موجود همیشه بر .env اولویت دارند. مقادیر واقعی را در .env
نگه دارید (در .gitignore هست) و هرگز در مخزن یا چت نگذارید.
"""

from __future__ import annotations

import os
from pathlib import Path


def load_dotenv(path: Path) -> None:
    """بارگذاری ساده و بدون وابستگی فایل .env (فقط کلید=مقدار)."""
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if " #" in value:
            value = value.split(" #", 1)[0].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


load_dotenv(Path(__file__).resolve().with_name(".env"))

from blackbird.server import serve  # noqa: E402  (پس از بارگذاری .env)

if __name__ == "__main__":
    serve()
