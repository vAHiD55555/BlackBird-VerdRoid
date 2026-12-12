"""فید عمومی زنده برای محیط‌های بدون موتور دائمی (Vercel / serverless).

روی Vercel پردازش موتور دائمی و فایل پایدار وجود ندارد؛ پس به‌جای خواندن
``engine_status.json``، دادهٔ بازار روی هر درخواست از منابع عمومی بدون کلید
(کریپتو: Bybit → OKX → Bitget → MEXC؛ فارکس: Frankfurter مرجع روزانه) خوانده
می‌شود. اگر همهٔ منابع شکست بخورند خطا بالا می‌رود و داشبورد صادقانه
``no-data`` نشان می‌دهد؛ هیچ عدد ساختگی‌ای جای دادهٔ بازار را نمی‌گیرد.

این ماژول فقط داده می‌خواند؛ سفارش، امضا یا معاملهٔ زنده انجام نمی‌دهد.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import List, Optional

from .live.feeds import AutoFeed, Candle
from .models import MarketData


def _env_float(key: str, default: float) -> float:
    try:
        return float(os.environ.get(key, "") or default)
    except (TypeError, ValueError):
        return default


def _env_int(key: str, default: int) -> int:
    try:
        return int(float(os.environ.get(key, "") or default))
    except (TypeError, ValueError):
        return default


def is_vercel_environment() -> bool:
    """تشخیص اجرای serverless روی Vercel (متغیرهای خودکار پلتفرم)."""
    return (
        os.environ.get("VERCEL", "").strip() == "1"
        or bool(os.environ.get("VERCEL_ENV", "").strip())
    )


@dataclass
class VercelFeedConfig:
    """تنظیمات فید عمومی؛ پیش‌فرض‌ها امن‌اند و env بدشکل سرور را نمی‌خواباند."""

    mode: str = "auto"                    # auto | live | bybit | okx | bitget | mexc | frankfurter
    interval: str = "5"                   # دقیقه (برای کندل‌ها)
    frankfurter_base_url: str = "https://api.frankfurter.dev/v1"
    timeout_sec: float = 6.0
    retry_attempts: int = 2
    retry_delay: float = 0.4
    stale_after_sec: float = 180.0

    @classmethod
    def from_env(cls) -> "VercelFeedConfig":
        return cls(
            mode=(os.environ.get("BLACKBIRD_FEED", "auto") or "auto").strip().lower(),
            interval=(os.environ.get("BLACKBIRD_INTERVAL", "5") or "5").strip(),
            frankfurter_base_url=(
                os.environ.get("BLACKBIRD_FRANKFURTER_BASE_URL", "")
                or "https://api.frankfurter.dev/v1"
            ).strip(),
            timeout_sec=_env_float("BLACKBIRD_FEED_TIMEOUT", 6.0),
            retry_attempts=_env_int("BLACKBIRD_FEED_RETRIES", 2),
            retry_delay=_env_float("BLACKBIRD_FEED_RETRY_DELAY", 0.4),
            stale_after_sec=_env_float("BLACKBIRD_FEED_STALE_SEC", 180.0),
        )


class VercelFeedProvider:
    """تأمین‌کنندهٔ snapshot بازار برای ``MarketHub`` روی Vercel.

    بدون حالت ماندگار بین فراخوانی‌ها: برای هر fetch یک ``AutoFeed`` تازه ساخته
    می‌شود (serverless). نتیجه/خطای آخرین تلاش برای نمایش منشأ صادقانه نگه داشته
    می‌شود (``last_source`` / ``last_error``).
    """

    name = "vercel-live-public"

    def __init__(
        self,
        config: Optional[VercelFeedConfig] = None,
        *,
        mode: Optional[str] = None,
        interval: Optional[str] = None,
        frankfurter_base_url: Optional[str] = None,
        timeout_sec: Optional[float] = None,
        retry_attempts: Optional[int] = None,
        retry_delay: Optional[float] = None,
        stale_after_sec: Optional[float] = None,
    ) -> None:
        cfg = config or VercelFeedConfig.from_env()
        if mode is not None:
            cfg.mode = str(mode).strip().lower() or cfg.mode
        if interval is not None:
            cfg.interval = str(interval).strip() or cfg.interval
        if frankfurter_base_url is not None:
            cfg.frankfurter_base_url = str(frankfurter_base_url).strip() or cfg.frankfurter_base_url
        if timeout_sec is not None:
            cfg.timeout_sec = float(timeout_sec)
        if retry_attempts is not None:
            cfg.retry_attempts = int(retry_attempts)
        if retry_delay is not None:
            cfg.retry_delay = float(retry_delay)
        if stale_after_sec is not None:
            cfg.stale_after_sec = float(stale_after_sec)
        self.config = cfg
        self.last_source: Optional[str] = None
        self.last_error: Optional[str] = None
        self.last_fetch_at: Optional[float] = None
        self._last_status: Optional[dict] = None
        self._last_feed: Optional[AutoFeed] = None

    def _new_feed(self) -> AutoFeed:
        return AutoFeed(
            mode=self.config.mode,
            interval=self.config.interval,
            frankfurter_base_url=self.config.frankfurter_base_url,
            timeout=self.config.timeout_sec,
            retry_attempts=self.config.retry_attempts,
            retry_delay=self.config.retry_delay,
            stale_after_sec=self.config.stale_after_sec,
        )

    # ---------- پروتکل MarketProvider ----------
    def fetch(self, symbol: str = "BTCUSDT") -> MarketData:
        """یک عکس بازار (تیکر + کندل → قیمت/VWAP/روند)؛ در شکست خطا بالا می‌رود."""
        symbol = str(symbol or "BTCUSDT").strip().upper() or "BTCUSDT"
        feed = self._new_feed()
        self._last_feed = feed
        try:
            md = feed.market(symbol)
        except Exception as exc:  # همهٔ منابع عمومی شکست خوردند؛ جعل ممنوع
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.last_source = None
            try:
                self._last_status = feed.status_snapshot()
            except Exception:
                self._last_status = None
            raise
        snap = feed.status_snapshot()
        self._last_status = snap
        self.last_source = snap.get("source") or getattr(feed, "active", None)
        self.last_error = snap.get("last_error")
        self.last_fetch_at = time.time()
        return md

    def fetch_market(self, symbol: str = "BTCUSDT") -> MarketData:
        return self.fetch(symbol)

    def fetch_ticker(self, symbol: str = "BTCUSDT") -> float:
        feed = self._new_feed()
        self._last_feed = feed
        return feed.ticker(str(symbol or "BTCUSDT").strip().upper())

    def fetch_candles(self, symbol: str = "BTCUSDT", limit: int = 120) -> List[Candle]:
        feed = self._new_feed()
        self._last_feed = feed
        return feed.candles(
            str(symbol or "BTCUSDT").strip().upper(),
            self.config.interval,
            int(limit or 120),
        )

    def status_snapshot(self, symbol: Optional[str] = None) -> dict:
        """وضعیت آخرین تلاش (بدون شبکه اگر هنوز چیزی fetch نشده باشد)."""
        if self._last_status is not None and self.last_source:
            base = dict(self._last_status)
        else:
            base = self._new_feed().status_snapshot()
        base.update({
            "provider": "vercel-live-public",
            "configured_mode": self.config.mode,
            "mode": self.config.mode,
            "interval": self.config.interval,
            "symbol": str(symbol or "BTCUSDT").strip().upper(),
        })
        return base


def get_vercel_feed_provider() -> Optional[VercelFeedProvider]:
    """اگر روی Vercel باشیم تأمین‌کنندهٔ زنده، وگرنه ``None``."""
    if is_vercel_environment():
        return VercelFeedProvider()
    return None
