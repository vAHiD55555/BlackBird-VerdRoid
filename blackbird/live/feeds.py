"""فید قیمت — منابع عمومی واقعی با حالت صریح و بدون سقوط پنهان به سنتتیک.

حالت‌ها (``BLACKBIRD_FEED``):

* ``auto`` / ``live`` — زنجیرهٔ واقعی کریپتو: bybit → okx → bitget → mexc
  (هیچ سنتتیکی در زنجیره نیست)؛ برای نماد فارکس در همین حالت‌ها مسیر
  فرانکفورتر (نرخ مرجع روزانه، فقط Paper تحلیلی) انتخاب می‌شود.
* ``bybit`` / ``okx`` / ``bitget`` / ``mexc`` / ``binance`` — فقط همان منبع
* ``frankfurter`` — فقط نرخ مرجع روزانهٔ فارکس (reference_real، نه مظنهٔ معامله)
* ``synthetic`` — فقط وقتی صریحاً خواسته شود

اگر منبعِ صریح شکست بخورد خطا بالا می‌رود؛ هرگز دادهٔ ساختگی جای دادهٔ بازار را
نمی‌گیرد. وضعیت فید (منبع، زمان آخرین تیک، آخرین خطا و کهنگی) در
``AutoFeed.status_snapshot()`` افشا می‌شود تا موتور/داشبورد آن را صادقانه نشان دهند.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import List, Optional, Protocol

from ..models import MarketData
from .http import LiveError, get_json, with_retries
from .instruments import is_forex_symbol, is_metal_symbol, normalize_symbol, split_forex_symbol


# ترتیب زنجیرهٔ خودکار کریپتو؛ همهٔ آن‌ها عمومی و بدون کلید هستند.
# Crypto auto chain: Gate is first (HTTP 200 from cloud VMs), then OKX www,
# Bitget and MEXC. Bybit/Binance stay explicit-only because they block VMs.
DEFAULT_CHAIN = ("gate", "okx", "bitget", "mexc")
LIVE_SOURCES = frozenset(DEFAULT_CHAIN) | {"binance", "bybit"}
FX_SOURCES = frozenset({"yahoo", "gate-xaut"})
VALID_MODES = frozenset({"auto", "live", "synthetic", "frankfurter", "yahoo"}) | LIVE_SOURCES


@dataclass
class Candle:
    ts: float
    open: float
    high: float
    low: float
    close: float
    volume: float


class Feed(Protocol):
    name: str

    def ticker(self, symbol: str) -> float: ...
    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]: ...


# ---------- ابزارهای مشترک ----------
_QUOTES = ("USDT", "USDC", "USD", "BTC", "ETH", "EUR")


def urllib_quote(symbol: str) -> str:
    import urllib.parse
    return urllib.parse.quote(symbol, safe="")


def split_symbol(symbol: str) -> tuple[str, str]:
    s = str(symbol or "").upper().replace("/", "").replace("-", "")
    for quote in _QUOTES:
        if s.endswith(quote) and len(s) > len(quote):
            return s[: -len(quote)], quote
    return s, "USDT"


def okx_symbol(symbol: str) -> str:
    base, quote = split_symbol(symbol)
    return f"{base}-{quote}"


def interval_seconds(interval: str) -> int:
    raw = str(interval or "5").strip().lower()
    try:
        if raw.endswith("m"):
            return max(1, int(float(raw[:-1]) * 60))
        if raw.endswith("h"):
            return max(1, int(float(raw[:-1]) * 3600))
        if raw.endswith("d"):
            return max(1, int(float(raw[:-1]) * 86400))
        return max(1, int(float(raw) * 60))
    except ValueError:
        return 300


def _interval_label(interval: str, style: str) -> str:
    secs = interval_seconds(interval)
    if style == "minutes":
        return str(max(1, secs // 60))
    if style == "min":
        return f"{max(1, secs // 60)}min"
    if style == "m":
        return f"{max(1, secs // 60)}m"
    if style == "h":
        return f"{max(1, secs // 3600)}h"
    return str(max(1, secs // 60))


def _ts_seconds(value) -> float:
    ts = float(value)
    return ts / 1000.0 if ts > 1e11 else ts


def _candle(ts, o, h, l, c, v) -> Candle:
    return Candle(ts=_ts_seconds(ts), open=float(o), high=float(h),
                  low=float(l), close=float(c), volume=float(v))


def _sorted_candles(rows: List[Candle], limit: int) -> List[Candle]:
    rows = sorted(rows, key=lambda r: r.ts)
    if limit > 0:
        rows = rows[-limit:]
    return rows


def _reject_stale(name: str, rows: List[Candle], interval: str,
                  now: float, max_age_sec: Optional[float]) -> None:
    """کندل‌های کهنه (منبعِ گیرکرده) را رد می‌کند."""
    if not rows:
        raise LiveError(f"{name}: empty candles")
    limit = max_age_sec if max_age_sec is not None else interval_seconds(interval) * 3
    age = now - rows[-1].ts
    if age > limit:
        raise LiveError(
            f"{name}: stale candles: newest {age:.0f}s old (limit {limit:.0f}s)")


def _env_float(key: str, default: float) -> float:
    try:
        raw = os.environ.get(f"BLACKBIRD_{key}")
        return float(raw) if raw not in (None, "") else default
    except ValueError:
        return default


def _env_int(key: str, default: int) -> int:
    try:
        raw = os.environ.get(f"BLACKBIRD_{key}")
        return int(float(raw)) if raw not in (None, "") else default
    except ValueError:
        return default


class _HttpFeed:
    """پایهٔ آداپترهای HTTP: timeout + retry/backoff + رد کندل کهنه."""

    name = "http"
    BASE = ""

    def __init__(self, timeout: float | None = None,
                 retry_attempts: int | None = None,
                 retry_delay: float | None = None,
                 max_age_sec: float | None = None,
                 clock=None, sleep=None) -> None:
        self.timeout = timeout if timeout is not None else _env_float("FEED_TIMEOUT", 6.0)
        self.retry_attempts = (retry_attempts if retry_attempts is not None
                               else _env_int("FEED_RETRIES", 3))
        self.retry_delay = retry_delay if retry_delay is not None else _env_float("FEED_RETRY_DELAY", 0.4)
        self.max_age_sec = max_age_sec
        self._clock = clock or time.time
        self._sleep = sleep

    def _get(self, url: str):
        return with_retries(
            lambda: get_json(url, timeout=self.timeout),
            attempts=max(1, self.retry_attempts),
            delay=max(0.0, self.retry_delay),
            sleep=self._sleep,
        )

    def _normalise(self, rows: List[Candle], interval: str,
                   limit: int) -> List[Candle]:
        out = _sorted_candles(rows, limit)
        _reject_stale(self.name, out, interval, self._clock(), self.max_age_sec)
        return out


# ---------- Gate.io futures USDT (crypto, free, keyless) ----------
class GateFeed(_HttpFeed):
    """Gate.io USDT-margined futures candles/ticker (public, no keys)."""

    name = "gate"
    BASE = "https://api.gateio.ws/api/v4"

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.last_quote: Optional[dict] = None

    @staticmethod
    def _contract(symbol: str) -> str:
        base, quote = split_symbol(symbol)
        # Gate futures settle in USDT; USDT symbols map directly to <BASE>_USDT.
        return f"{base}_{'USDT' if quote in ('USDT', 'USD') else quote}"

    @staticmethod
    def _interval(interval: str) -> str:
        secs = interval_seconds(interval)
        for limit, label in ((60, "1m"), (300, "5m"), (900, "15m"),
                             (1800, "30m"), (3600, "1h"), (14400, "4h"),
                             (28800, "8h"), (86400, "1d"), (604800, "7d"),
                             (2592000, "30d")):
            if secs <= limit:
                return label
        return "1d"

    def ticker(self, symbol: str) -> float:
        contract = self._contract(symbol)
        data = self._get(
            f"{self.BASE}/futures/usdt/tickers?contract={urllib_quote(contract)}")
        rows = data if isinstance(data, list) else []
        if not rows:
            raise LiveError("gate: empty ticker")
        row = rows[0]
        price = float(row.get("last") or row.get("mark_price") or 0.0)
        if price <= 0:
            raise LiveError("gate: invalid ticker price")
        ts = row.get("t") or self._clock()
        try:
            ts = _ts_seconds(ts)
        except (TypeError, ValueError):
            ts = self._clock()
        self.last_quote = {
            "symbol": normalize_symbol(symbol), "price": price,
            "source": self.name, "quality": "real",
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)),
            "age_seconds": round(max(0.0, self._clock() - ts), 3),
        }
        return price

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        contract = self._contract(symbol)
        want = max(1, int(limit or 20))
        data = self._get(
            f"{self.BASE}/futures/usdt/candlesticks"
            f"?contract={urllib_quote(contract)}"
            f"&interval={self._interval(interval)}&limit={want}")
        rows = data if isinstance(data, list) else []
        out = [_candle(r.get("t"), r.get("o"), r.get("h"), r.get("l"),
                       r.get("c"), r.get("v", 0)) for r in rows
               if isinstance(r, dict) and r.get("c") is not None]
        return self._normalise(out, interval, want)


# ---------- Bybit v5 (linear) ----------
class BybitFeed(_HttpFeed):
    """Bybit v5 — داده عمومی (بدون کلید)."""

    name = "bybit"
    BASE = "https://api.bybit.com"

    def ticker(self, symbol: str) -> float:
        data = self._get(
            f"{self.BASE}/v5/market/tickers?category=linear&symbol={urllib_quote(symbol)}")
        rows = (data or {}).get("result", {}).get("list") or []
        if not rows:
            raise LiveError("bybit: empty ticker")
        return float(rows[0]["lastPrice"])

    MAX_PER_REQUEST = 1000

    def _kline_page(self, url: str):
        """One kline page; Bybit rate limits arrive as retCode 10006/10018
        in a 200 response with an empty list, so treat them as retryable."""
        def once():
            data = self._get(url)
            code = str((data or {}).get("retCode", 0))
            if code in ("10006", "10018"):
                raise LiveError(f"bybit kline retCode {code}", status=429)
            if code not in ("0", "None"):
                raise LiveError(
                    f"bybit kline retCode {code}: "
                    f"{(data or {}).get('retMsg', '')}", status=400)
            return data
        return with_retries(
            once, attempts=max(1, self.retry_attempts),
            delay=max(0.0, self.retry_delay), sleep=self._sleep)

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        """کندل‌ها؛ Bybit در هر درخواست حداکثر ۱۰۰۰ کندل می‌دهد،
        پس برای تاریخچهٔ بلندتر صفحه‌به‌صفحه عقب می‌رویم."""
        want = max(1, int(limit))
        out: List[Candle] = []
        end_ms: Optional[int] = None
        oldest: Optional[float] = None
        empty_retries = 2
        while len(out) < want:
            need = min(self.MAX_PER_REQUEST, want - len(out))
            url = (f"{self.BASE}/v5/market/kline?category=linear"
                   f"&symbol={urllib_quote(symbol)}"
                   f"&interval={_interval_label(interval, 'minutes')}"
                   f"&limit={need}")
            if end_ms is not None:
                url += f"&end={end_ms}"
            data = self._kline_page(url)
            rows = (data or {}).get("result", {}).get("list") or []
            if not rows:
                if empty_retries > 0:
                    delay = max(0.0, float(self.retry_delay)) * (2 ** (2 - empty_retries))
                    empty_retries -= 1
                    if self._sleep is not None:
                        self._sleep(delay)
                    elif delay:
                        time.sleep(delay)
                    continue
                break
            empty_retries = 2
            batch = [_candle(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows]
            batch_oldest = min(c.ts for c in batch)
            if oldest is not None and batch_oldest >= oldest:
                break  # no older data: this page repeats what we have
            out.extend(batch)
            oldest = batch_oldest
            # A short page does not mean the history is finished: keep paging
            # back from its oldest candle until the request is filled or an
            # empty page (after retries) shows there is no older data.
            end_ms = int(batch_oldest * 1000) - 1
        return self._normalise(out, interval, want)


# ---------- Binance (legacy, explicit only) ----------
class BinanceFeed(_HttpFeed):
    """Binance — داده عمومی (بدون کلید). فقط در حالت صریح استفاده می‌شود."""

    name = "binance"
    BASE = "https://api.binance.com"

    def ticker(self, symbol: str) -> float:
        data = self._get(
            f"{self.BASE}/api/v3/ticker/price?symbol={urllib_quote(symbol)}")
        return float((data or {})["price"])

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        data = self._get(
            f"{self.BASE}/api/v3/klines?symbol={urllib_quote(symbol)}"
            f"&interval={_interval_label(interval, 'm')}&limit={limit}")
        out = [_candle(r[0], r[1], r[2], r[3], r[4], r[5]) for r in (data or [])]
        return self._normalise(out, interval, limit)


# ---------- OKX ----------
class OkxFeed(_HttpFeed):
    """OKX v5 — داده عمومی (بدون کلید)؛ کندل‌ها جدیدترین‌اول می‌آیند."""

    name = "okx"
    BASE = "https://www.okx.com"
    # www.okx.com verified reachable from cloud VMs; api.okx.com is a second
    # host for regions where the www host is blocked. First working host wins.
    FALLBACK_HOSTS = ("https://www.okx.com", "https://api.okx.com")

    @staticmethod
    def _check(data, name: str):
        code = str((data or {}).get("code", "0"))
        if code != "0":
            raise LiveError(f"{name}: okx code {code} {(data or {}).get('msg', '')}")
        return data

    def _get_hosts(self, path_query: str):
        errors: List[str] = []
        hosts = [self.BASE] + [h for h in self.FALLBACK_HOSTS if h != self.BASE]
        last_exc: Exception | None = None
        for host in hosts:
            try:
                return self._get(host + path_query)
            except Exception as exc:
                last_exc = exc
                errors.append(f"{host}: {exc}")
                status = getattr(exc, "status", None)
                # Fall back to the other OKX host only for a block/DNS/404;
                # rate limits and 5xx are real errors from a reachable host.
                if status not in (None, 403, 404):
                    raise
        raise LiveError("okx: all hosts failed: " + "; ".join(errors),
                         status=getattr(last_exc, "status", None))

    def ticker(self, symbol: str) -> float:
        data = self._check(
            self._get_hosts(f"/api/v5/market/ticker?instId={okx_symbol(symbol)}"),
            "ticker")
        rows = data.get("data") or []
        if not rows:
            raise LiveError("okx: empty ticker")
        return float(rows[0]["last"])

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        data = self._check(
            self._get_hosts(f"/api/v5/market/candles"
                            f"?instId={okx_symbol(symbol)}"
                            f"&bar={_interval_label(interval, 'm')}&limit={limit}"),
            "candles")
        rows = data.get("data") or []
        # [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm] — جدیدترین‌اول
        out = [_candle(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows]
        return self._normalise(out, interval, limit)


# ---------- Bitget v2 (spot) ----------
class BitgetFeed(_HttpFeed):
    """Bitget v2 spot — داده عمومی (بدون کلید)."""

    name = "bitget"
    BASE = "https://api.bitget.com"

    def ticker(self, symbol: str) -> float:
        data = self._get(
            f"{self.BASE}/api/v2/spot/market/tickers?symbol={urllib_quote(symbol)}")
        if str((data or {}).get("code", "00000")) not in ("00000", "0"):
            raise LiveError(f"bitget: code {(data or {}).get('code')}")
        rows = (data or {}).get("data") or []
        if not rows:
            raise LiveError("bitget: empty ticker")
        row = rows[0]
        for key in ("lastPr", "close", "last"):
            if row.get(key) not in (None, ""):
                return float(row[key])
        raise LiveError("bitget: ticker has no last price")

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        data = self._get(
            f"{self.BASE}/api/v2/spot/market/candles"
            f"?symbol={urllib_quote(symbol)}"
            f"&granularity={_interval_label(interval, 'min')}&limit={limit}")
        if str((data or {}).get("code", "00000")) not in ("00000", "0"):
            raise LiveError(f"bitget: code {(data or {}).get('code')}")
        rows = (data or {}).get("data") or []
        # [ts, o, h, l, c, baseVol, quoteVol, ...]
        out = [_candle(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows]
        return self._normalise(out, interval, limit)


# ---------- MEXC ----------
class MexcFeed(_HttpFeed):
    """MEXC v3 — داده عمومی (بدون کلید)."""

    name = "mexc"
    BASE = "https://api.mexc.com"

    def ticker(self, symbol: str) -> float:
        data = self._get(
            f"{self.BASE}/api/v3/ticker/price?symbol={urllib_quote(symbol)}")
        if not (data or {}).get("price"):
            raise LiveError("mexc: empty ticker")
        return float(data["price"])

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        data = self._get(
            f"{self.BASE}/api/v3/klines?symbol={urllib_quote(symbol)}"
            f"&interval={_interval_label(interval, 'm')}&limit={limit}")
        rows = data if isinstance(data, list) else []
        # [openTime, o, h, l, c, vol, closeTime, ...]
        out = [_candle(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows]
        return self._normalise(out, interval, limit)


# ---------- GoldSpotFeed (XAUUSD/XAGUSD free live spot) ----------
class GoldSpotFeed:
    """Free keyless gold/silver vs USD spot feed.

    Primary: gold-api.com /price/<METAL> (live, no key).
    Fallback: xaus.com /api/v1/spot (live, no key).
    These sources give a spot price only, not bid/ask; spread stays None.
    Quality is labelled live_quote (indicative spot, Paper only).
    """

    name = "gold-api"
    quality = "live_quote"
    GOLD_API = "https://api.gold-api.com"
    XAUS = "https://xaus.com/api/v1"

    def __init__(self, timeout: float = 6.0, clock=None) -> None:
        self.timeout = float(timeout)
        self._clock = clock or time.time
        self._cache: dict = {}
        self.last_quote: Optional[dict] = None

    @staticmethod
    def _pair(symbol: str) -> tuple[str, str]:
        n = normalize_symbol(symbol)
        if not is_metal_symbol(n):
            raise LiveError(f"gold: metal symbol required: {symbol!r}")
        base, quote = split_forex_symbol(n)
        if quote != "USD":
            raise LiveError(f"gold: only USD-quoted metals supported: {symbol!r}")
        return base, quote

    @staticmethod
    def _iso_ts(value, now: float) -> float:
        if not value:
            return now
        from datetime import datetime
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return now

    def _from_gold_api(self, base: str):
        data = get_json(f"{self.GOLD_API}/price/{base}", timeout=self.timeout)
        if not isinstance(data, dict):
            raise LiveError("gold-api: invalid payload")
        if str(data.get("currency") or "USD").upper() != "USD":
            raise LiveError("gold-api: quote is not USD")
        price = float(data.get("price"))
        if price <= 0:
            raise LiveError("gold-api: invalid price")
        source = "gold-api"
        ts = self._iso_ts(data.get("updatedAt"), self._clock())
        return price, source, ts

    def _from_xaus(self, base: str):
        data = get_json(f"{self.XAUS}/spot", timeout=self.timeout)
        if not isinstance(data, dict):
            raise LiveError("xaus: invalid payload")
        if base == "XAU":
            price = data.get("spot_usd_oz")
            if price is None and isinstance(data.get("xau"), dict):
                price = data["xau"].get("price")
        elif base == "XAG":
            price = data.get("silver_usd_oz")
        else:
            price = None
        price = float(price) if price is not None else 0.0
        if price <= 0:
            raise LiveError(f"xaus: no {base} USD price")
        return price, "xaus", self._clock()

    def ticker(self, symbol: str) -> float:
        base, _quote = self._pair(symbol)
        errors: List[str] = []
        for provider in (self._from_gold_api, self._from_xaus):
            try:
                price, source, ts = provider(base)
            except Exception as exc:
                errors.append(f"{provider.__name__}: {exc}")
                continue
            now = self._clock()
            age = max(0.0, now - ts)
            self.name = source
            self.last_quote = {
                "symbol": normalize_symbol(symbol),
                "price": price,
                "source": source,
                "quality": self.quality,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)),
                "age_seconds": round(age, 3),
            }
            return price
        raise LiveError("gold feed unavailable: " + "; ".join(errors))

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        base, _quote = self._pair(symbol)
        n = max(1, int(limit or 20))
        from datetime import datetime, timezone
        daily_key = (normalize_symbol(symbol), n,
                     datetime.now(timezone.utc).date().isoformat())
        if daily_key in self._cache:
            return list(self._cache[daily_key])
        points: List[Candle] = []
        if base in ("XAU", "XAG"):
            try:
                days = min(1825, max(30, n * 2 + 7))
                data = get_json(f"{self.XAUS}/history?days={days}",
                                timeout=self.timeout)
                rows = (data or {}).get("points") if isinstance(data, dict) else None
                prev = None
                for row in rows or []:
                    try:
                        close = float(row.get("c"))
                        high = float(row.get("h", close))
                        low = float(row.get("l", close))
                        dt = datetime.strptime(str(row.get("d")), "%Y-%m-%d").replace(
                            hour=12, tzinfo=timezone.utc)
                    except (TypeError, ValueError):
                        continue
                    if close <= 0:
                        continue
                    open_ = prev if prev is not None else close
                    points.append(Candle(ts=dt.timestamp(), open=open_,
                                         high=max(high, open_, close),
                                         low=min(low, open_, close),
                                         close=close, volume=0.0))
                    prev = close
            except Exception:
                points = []
        if not points:
            # Honest single-point fallback: current spot only, no fake history.
            price = self.ticker(symbol)
            points = [Candle(ts=self._clock(), open=price, high=price,
                             low=price, close=price, volume=0.0)]
        points = points[-n:]
        self._cache[daily_key] = points
        return list(points)


# ---------- Frankfurter (Forex reference) ----------
class FrankfurterFeed:
    """Frankfurter v1 — نرخ مرجع روزانهٔ رایگان (بدون کلید).

    این نرخ، نرخ مرجع میانهٔ روزانه از بانک‌های مرکزی است؛ مظنهٔ لحظه‌ای
    قابل‌معامله نیست. پس فقط برای Paper تحلیلی/مشاهده به کار می‌رود و
    کیفیتش reference_real است (هرگز realِ کریپتو حساب نمی‌شود).
    OHLC از روی نزدیک‌ترین نقاط روزانه ساخته می‌شود: باز = بستهٔ قبلی،
    بالا/پایین = بیشینه/کمینهٔ باز و بسته؛ حجم صفر (دادهٔ مرجع حجم ندارد).
    """

    name = "frankfurter"
    quality = "reference_real"

    def __init__(self, base_url: str = "https://api.frankfurter.dev/v1") -> None:
        self.base_url = str(base_url or "https://api.frankfurter.dev/v1").rstrip("/")
        self._cache: dict = {}

    def _pair(self, symbol: str):
        # فرانکفورتر فقط جفت‌های فارکس؛ نماد کریپتو خطای صریح می‌دهد (fail-closed).
        pair = split_forex_symbol(symbol)
        if pair is None:
            raise LiveError(f"frankfurter: نماد فارکس نیست: {symbol!r}")
        return pair

    def ticker(self, symbol: str) -> float:
        base, quote = self._pair(symbol)
        url = f"{self.base_url}/latest?from={base}&to={quote}"
        data = get_json(url)
        rates = (data or {}).get("rates") or {}
        if quote not in rates:
            raise LiveError(f"frankfurter: نرخ {base}->{quote} برنگشت")
        return float(rates[quote])

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        base, quote = self._pair(symbol)
        n = max(1, int(limit or 20))
        from datetime import datetime, timedelta, timezone
        end = datetime.now(timezone.utc).date()
        key = (normalize_symbol(symbol), n, end.isoformat(), self.base_url)
        if key in self._cache:
            return list(self._cache[key])
        days = min(3650, max(31, n * 2 + 14))
        start = end - timedelta(days=days)
        url = (f"{self.base_url}/{start.isoformat()}..{end.isoformat()}"
               f"?from={base}&to={quote}")
        data = get_json(url)
        rates = (data or {}).get("rates") or {}
        points: List[Candle] = []
        prev = None
        for day in sorted(rates):
            try:
                rate = float(rates[day][quote])
                dt = datetime.strptime(day, "%Y-%m-%d").replace(
                    hour=12, tzinfo=timezone.utc)
            except (KeyError, TypeError, ValueError):
                continue
            open_ = prev if prev is not None else rate
            points.append(Candle(ts=dt.timestamp(), open=open_,
                                 high=max(open_, rate), low=min(open_, rate),
                                 close=rate, volume=0.0))
            prev = rate
        points = points[-n:]
        if not points:
            raise LiveError(f"frankfurter: سری خالی برای {symbol}")
        self._cache[key] = points
        return list(points)


class SyntheticFeed:
    """منبع داخلی — فقط وقتی صریحاً به‌عنوان منبع پیکربندی شود."""

    name = "synthetic"

    def __init__(self, seed: int | None = None) -> None:
        import random
        self.rng = random.Random(seed)
        self.price = 100_000.0
        self._candles: List[Candle] = []
        self._regime_left = 0
        self._drift = 0.0

    def _roll(self) -> None:
        # رژیم‌های رونددار (مثل بازار واقعی): هر چند کندل، جهت عوض می‌شود
        if self._regime_left <= 0:
            self._regime_left = self.rng.randint(25, 55)
            self._drift = self.rng.choice([-0.0016, -0.0009, 0.0009, 0.0018])
        self._regime_left -= 1
        drift = self._drift + self.rng.uniform(-0.0006, 0.0006)
        self.price = max(1.0, self.price * (1.0 + drift))
        o = self.price * (1.0 + self.rng.uniform(-0.001, 0.001))
        c = self.price
        hi = max(o, c) * (1.0 + self.rng.uniform(0.0, 0.0012))
        lo = min(o, c) * (1.0 - self.rng.uniform(0.0, 0.0012))
        self._candles.append(Candle(ts=time.time(), open=o, high=hi, low=lo,
                                    close=c, volume=self.rng.uniform(10, 100)))
        if len(self._candles) > 400:
            self._candles = self._candles[-400:]

    def ticker(self, symbol: str) -> float:
        self._roll()
        return round(self.price, 2)

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        while len(self._candles) < limit:
            self._roll()
        return self._candles[-limit:]


# ---------- Yahoo Finance chart feed (forex + COMEX gold, free, keyless) ----------
class YahooFeed(_HttpFeed):
    """Yahoo Finance chart API: live 60m bars for FX and GC=F gold.

    XAUUSD is mapped to COMEX futures GC=F. XAUUSD=X is delisted and is
    never used. Quotes are labelled source=yahoo; no keys are required.
    """

    name = "yahoo"
    BASE = "https://query1.finance.yahoo.com"
    quality = "live_quote"
    SYMBOL_MAP = {
        "EURUSD": "EURUSD=X", "GBPUSD": "GBPUSD=X", "USDJPY": "USDJPY=X",
        "AUDUSD": "AUDUSD=X", "USDCAD": "USDCAD=X", "USDCHF": "USDCHF=X",
        "NZDUSD": "NZDUSD=X", "EURGBP": "EURGBP=X", "EURJPY": "EURJPY=X",
        "GBPJPY": "GBPJPY=X", "XAUUSD": "GC=F", "XAGUSD": "SI=F",
    }

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.last_quote: Optional[dict] = None

    @classmethod
    def yahoo_symbol(cls, symbol: str) -> str:
        n = normalize_symbol(symbol)
        if n in cls.SYMBOL_MAP:
            return cls.SYMBOL_MAP[n]
        pair = split_forex_symbol(n)
        if pair is None:
            raise LiveError(f"yahoo: not a forex/metal symbol: {symbol!r}")
        base, quote = pair
        if base == "XAU":
            return "GC=F"
        if base == "XAG":
            return "SI=F"
        return f"{base}{quote}=X"

    @staticmethod
    def _yahoo_interval(interval: str) -> str:
        secs = interval_seconds(interval)
        for limit, label in ((60, "1m"), (300, "5m"), (900, "15m"),
                             (1800, "30m"), (3600, "60m"), (86400, "1d")):
            if secs <= limit:
                return label
        return "1d"

    @staticmethod
    def _yahoo_range(interval: str, limit: int) -> str:
        label = YahooFeed._yahoo_interval(interval)
        if label == "60m":
            return "1mo" if int(limit or 20) > 48 else "2d"
        if label in ("1m", "5m"):
            return "5d"
        if label in ("15m", "30m"):
            return "1mo"
        if label == "1d":
            return "1y" if int(limit or 20) > 60 else "3mo"
        return "2d"

    def _chart_url(self, symbol: str, interval: str, limit: int) -> str:
        ysym = self.yahoo_symbol(symbol)
        return (f"{self.BASE}/v8/finance/chart/{urllib_quote(ysym)}"
                f"?interval={self._yahoo_interval(interval)}"
                f"&range={self._yahoo_range(interval, limit)}")

    @staticmethod
    def _result(data) -> dict:
        result = (((data or {}).get("chart") or {}).get("result") or [])
        if not result or not isinstance(result[0], dict):
            err = ((data or {}).get("chart") or {}).get("error") or {}
            raise LiveError(f"yahoo: chart error: {err.get('description', 'empty result')}")
        return result[0]

    def _set_quote(self, symbol: str, price: float, ts: float) -> None:
        now = self._clock()
        age = max(0.0, now - ts)
        self.last_quote = {
            "symbol": normalize_symbol(symbol), "price": price,
            "source": self.name, "quality": self.quality,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)),
            "age_seconds": round(age, 3),
        }

    def ticker(self, symbol: str) -> float:
        data = self._get(self._chart_url(symbol, "60m", 20))
        result = self._result(data)
        meta = result.get("meta") or {}
        price = meta.get("regularMarketPrice")
        if price in (None, ""):
            quotes = ((result.get("indicators") or {}).get("quote") or [{}])[0]
            closes = [float(x) for x in (quotes.get("close") or []) if x is not None]
            price = closes[-1] if closes else None
        if price is None or float(price) <= 0:
            raise LiveError("yahoo: no live price")
        ts = meta.get("regularMarketTime") or self._clock()
        try:
            ts = float(ts)
        except (TypeError, ValueError):
            ts = self._clock()
        self._set_quote(symbol, float(price), ts)
        return float(price)

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        want = max(1, int(limit or 20))
        data = self._get(self._chart_url(symbol, interval, want))
        result = self._result(data)
        stamps = result.get("timestamp") or []
        quotes = ((result.get("indicators") or {}).get("quote") or [{}])[0]
        opens = quotes.get("open") or []
        highs = quotes.get("high") or []
        lows = quotes.get("low") or []
        closes = quotes.get("close") or []
        volumes = quotes.get("volume") or []
        out: List[Candle] = []
        for i, ts in enumerate(stamps):
            try:
                close = closes[i]
                if close is None or ts is None:
                    continue
                open_ = opens[i] if i < len(opens) and opens[i] is not None else close
                high = highs[i] if i < len(highs) and highs[i] is not None else max(open_, close)
                low = lows[i] if i < len(lows) and lows[i] is not None else min(open_, close)
                vol = volumes[i] if i < len(volumes) and volumes[i] is not None else 0.0
                out.append(_candle(ts, open_, high, low, close, vol))
            except (IndexError, TypeError, ValueError):
                continue
        out = self._normalise(out, interval, want)
        self._set_quote(symbol, out[-1].close, out[-1].ts)
        return out


class GateGoldFeed(_HttpFeed):
    """Gate spot XAUT_USDT fallback for gold (tokenized gold, free, keyless)."""

    name = "gate-xaut"
    BASE = "https://api.gateio.ws/api/v4"
    quality = "live_quote"

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.last_quote: Optional[dict] = None

    @staticmethod
    def _check_symbol(symbol: str) -> None:
        if not is_metal_symbol(symbol):
            raise LiveError(f"gate-xaut: metal symbol required: {symbol!r}")
        base, quote = split_forex_symbol(normalize_symbol(symbol))
        if base != "XAU" or quote != "USD":
            raise LiveError("gate-xaut: only XAUUSD is supported")

    @staticmethod
    def _interval(interval: str) -> str:
        return GateFeed._interval(interval)

    def ticker(self, symbol: str) -> float:
        self._check_symbol(symbol)
        data = self._get(f"{self.BASE}/spot/tickers?currency_pair=XAUT_USDT")
        rows = data if isinstance(data, list) else []
        if not rows or rows[0].get("last") in (None, ""):
            raise LiveError("gate-xaut: empty ticker")
        price = float(rows[0]["last"])
        if price <= 0:
            raise LiveError("gate-xaut: invalid price")
        now = self._clock()
        self.last_quote = {
            "symbol": normalize_symbol(symbol), "price": price,
            "source": self.name, "quality": self.quality,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
            "age_seconds": 0.0,
        }
        return price

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        self._check_symbol(symbol)
        want = max(1, int(limit or 20))
        data = self._get(
            f"{self.BASE}/spot/candlesticks?currency_pair=XAUT_USDT"
            f"&interval={self._interval(interval)}&limit={want}")
        rows = data if isinstance(data, list) else []
        # Gate spot candle: [ts, quote_vol, close, high, low, open, base_vol, closed]
        out: List[Candle] = []
        for r in rows:
            try:
                if not isinstance(r, (list, tuple)) or len(r) < 6:
                    continue
                out.append(_candle(r[0], r[5], r[3], r[4], r[2],
                                   r[6] if len(r) > 6 else 0))
            except (TypeError, ValueError):
                continue
        norm = self._normalise(out, interval, want)
        if norm:
            self.last_quote = {
                "symbol": normalize_symbol(symbol), "price": norm[-1].close,
                "source": self.name, "quality": self.quality,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                          time.gmtime(norm[-1].ts)),
                "age_seconds": round(max(0.0, self._clock() - norm[-1].ts), 3),
            }
        return norm


_SOURCE_FACTORIES = {
    "gate": GateFeed,
    "bybit": BybitFeed,
    "binance": BinanceFeed,
    "okx": OkxFeed,
    "bitget": BitgetFeed,
    "mexc": MexcFeed,
    "yahoo": YahooFeed,
}


class AutoFeed:
    """فید اصلی موتور.

    حالت ``auto`` بین منابع واقعی کریپتو جابه‌جا می‌شود و برای نماد فارکس
    فرانکفورتر را انتخاب می‌کند؛ حالت صریح فقط همان منبع را می‌پذیرد و در
    صورت خطا بالا می‌رود. سنتتیک فقط با ``synthetic`` ساخته می‌شود.

    سازگاری فراخوانی: آرگومان دوم موقعیتی می‌تواند هم interval (مثل ``"5"``،
    از runner) و هم frankfurter_base_url (از Backtester/Researcher) باشد.
    """

    def __init__(self, mode: str = "auto", interval: str = "5", *,
                 frankfurter_base_url: str | None = None,
                 timeout: float | None = None,
                 retry_attempts: int | None = None,
                 retry_delay: float | None = None,
                 max_age_sec: float | None = None,
                 stale_after_sec: float | None = None,
                 clock=None, sleep=None) -> None:
        # آرگومان دومِ موقعیتیِ URL را به‌عنوان base_url فرانکفورتر بپذیر.
        if isinstance(interval, str) and interval.startswith(("http://", "https://")):
            if frankfurter_base_url is None:
                frankfurter_base_url = interval
            interval = "5"
        self.mode = str(mode or "auto").strip().lower()
        self.interval = str(interval or "5")
        self._clock = clock or time.time
        self.stale_after_sec = (stale_after_sec if stale_after_sec is not None
                                else _env_float("FEED_STALE_SEC", 180.0))
        self.active = "none"
        self.last_quote: Optional[dict] = None
        self._last_tick_at: Optional[float] = None
        self._last_error: Optional[str] = None
        self._last_error_at: Optional[float] = None
        self._failures = 0
        self._config_error: Optional[str] = None

        fx_base = (frankfurter_base_url
                   or os.environ.get("BLACKBIRD_FRANKFURTER_BASE_URL", "")
                   or "https://api.frankfurter.dev/v1")
        self._frankfurter = FrankfurterFeed(fx_base)
        self._gold = GoldSpotFeed(
            timeout=(timeout if timeout is not None else _env_float("FEED_TIMEOUT", 6.0)),
            clock=self._clock)
        self._synthetic = SyntheticFeed()
        yahoo_kwargs = dict(timeout=timeout, retry_attempts=retry_attempts,
                            retry_delay=retry_delay, max_age_sec=max_age_sec,
                            clock=self._clock, sleep=sleep)
        self._yahoo = YahooFeed(**yahoo_kwargs)
        self._gate_gold = GateGoldFeed(**yahoo_kwargs)

        kwargs = dict(timeout=timeout, retry_attempts=retry_attempts,
                      retry_delay=retry_delay, max_age_sec=max_age_sec,
                      clock=self._clock, sleep=sleep)
        if self.mode == "synthetic":
            self._chain: List[Feed] = [self._synthetic]  # type: ignore[list-item]
            self.active = "synthetic"
        elif self.mode in ("auto", "live"):
            self._chain = [_SOURCE_FACTORIES[n](**kwargs) for n in DEFAULT_CHAIN]
        elif self.mode == "frankfurter":
            self._chain = [self._frankfurter]  # type: ignore[list-item]
        elif self.mode == "yahoo":
            self._chain = [self._yahoo]  # type: ignore[list-item]
        elif self.mode in _SOURCE_FACTORIES:
            self._chain = [_SOURCE_FACTORIES[self.mode](**kwargs)]
        else:
            self._chain = []
            self._config_error = (
                f"unsupported feed mode {self.mode!r}; "
                f"valid: auto|live|synthetic|frankfurter|yahoo|"
                f"{', '.join(sorted(_SOURCE_FACTORIES))}")

    # ---------- وضعیت ----------
    @property
    def sources(self) -> List[str]:
        return [getattr(f, "name", "?") for f in self._chain]

    @property
    def live(self) -> bool:
        return self.active in LIVE_SOURCES

    @property
    def active_quality(self) -> str:
        if self.active == "frankfurter":
            return "reference_real"
        if self.active in ("gold-api", "xaus", "yahoo", "gate-xaut"):
            return "live_quote"
        if self.active in LIVE_SOURCES:
            return "real"
        if self.active == "synthetic":
            return "synthetic_fallback"
        return "unavailable"

    def describe(self) -> str:
        """خط راه‌اندازی صادقانه: feed=<source> live=true/false."""
        live = "false" if self.mode == "synthetic" else "true"
        return (f"feed={self.mode} live={live} "
                f"sources={','.join(self.sources) or 'none'}")

    def log_startup(self) -> None:
        print(self.describe(), flush=True)

    def status_snapshot(self) -> dict:
        now = self._clock()
        age = None if self._last_tick_at is None else max(0.0, now - self._last_tick_at)
        stale = age is None or age > self.stale_after_sec or bool(self._config_error)
        return {
            "source": self.active,
            "mode": self.mode,
            "live": bool(self.live),
            "quality": self.active_quality,
            "last_tick_at": self._last_tick_at,
            "last_update_time": (
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._last_tick_at))
                if self._last_tick_at is not None else None),
            "last_tick_age_sec": age,
            "last_error": self._last_error or self._config_error,
            "last_error_at": self._last_error_at,
            "stale": bool(stale),
            "stale_after_sec": self.stale_after_sec,
            "failures": self._failures,
            "sources": self.sources,
        }

    def _record_success(self, source: str) -> None:
        self.active = source
        self._last_tick_at = self._clock()
        self._last_error = None
        self._failures = 0

    def _fail(self, errors: List[str]) -> LiveError:
        detail = "; ".join(errors) if errors else (self._config_error or "feed unavailable")
        self._last_error = ("no live source served data: " + detail)[:1000]
        self._last_error_at = self._clock()
        self._failures += 1
        return LiveError(self._last_error)

    def _feeds_for(self, symbol: str) -> List[Feed]:
        if self.mode == "synthetic":
            return [self._synthetic]  # type: ignore[list-item]
        # Legacy explicit frankfurter mode is kept for old callers/tests.
        if self.mode == "frankfurter":
            if is_metal_symbol(symbol):
                return [self._gold]  # type: ignore[list-item]
            return [self._frankfurter]  # type: ignore[list-item]
        # Auto/live/yahoo: live FX via Yahoo; gold via GC=F, fallback Gate XAUT.
        if is_metal_symbol(symbol) and self.mode in ("auto", "live", "yahoo"):
            return [self._yahoo, self._gate_gold]  # type: ignore[list-item]
        if is_forex_symbol(symbol) and self.mode in ("auto", "live", "yahoo"):
            return [self._yahoo]  # type: ignore[list-item]
        return list(self._chain)

    # ---------- تیکر ----------
    def ticker(self, symbol: str) -> float:
        errors: List[str] = []
        for feed in self._feeds_for(symbol):
            try:
                price = float(feed.ticker(symbol))
            except Exception as exc:  # منبع بعدی در زنجیره
                errors.append(f"{feed.name}: {exc}")
                continue
            self._record_success(feed.name)
            meta = getattr(feed, "last_quote", None)
            self.last_quote = dict(meta) if isinstance(meta, dict) else None
            return price
        raise self._fail(errors)

    def dual(self, symbol: str, reference: float) -> tuple[float, float, str]:
        """دو قیمت مستقل برای Witness؛ با یک منبع، اختلاف صفر (بدون هشدار کاذب)."""
        prices: List[float] = []
        src = "synthetic" if self.mode == "synthetic" else "unavailable"
        for feed in self._feeds_for(symbol)[:2]:
            try:
                price = float(feed.ticker(symbol))
            except Exception:
                continue
            if not prices:
                src = feed.name
            prices.append(price)
        if not prices:
            return reference, reference, "unavailable"
        a = prices[0]
        b = prices[1] if len(prices) > 1 else a
        return a, b, src

    # ---------- کندل ----------
    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        errors: List[str] = []
        for feed in self._feeds_for(symbol):
            try:
                rows = feed.candles(symbol, interval, limit)
                if not rows:
                    raise LiveError(f"{feed.name}: empty candles")
            except Exception as exc:
                errors.append(f"{feed.name}: {exc}")
                continue
            self._record_success(feed.name)
            return rows
        raise self._fail(errors)

    def market(self, symbol: str) -> MarketData:
        """تیکر + کندل از یک منبع واحد (بدون ترکیب منابع در یک عکس)."""
        errors: List[str] = []
        for feed in self._feeds_for(symbol):
            try:
                price = float(feed.ticker(symbol))
                rows = feed.candles(symbol, self.interval, 20)
                if not rows:
                    raise LiveError(f"{feed.name}: empty candles")
            except Exception as exc:
                errors.append(f"{feed.name}: {exc}")
                continue
            self._record_success(feed.name)
            meta = getattr(feed, "last_quote", None)
            self.last_quote = dict(meta) if isinstance(meta, dict) else None
            closes = [c.close for c in rows] or [price]
            vwap = sum(closes) / len(closes)
            dev = (price - vwap) / max(1e-9, vwap)
            trend = "up" if dev > 0.0015 else ("down" if dev < -0.0015 else "range")
            return MarketData(symbol=symbol, price=round(price, 2),
                              vwap=round(vwap, 2), trend=trend,
                              timestamp=time.time())
        raise self._fail(errors)