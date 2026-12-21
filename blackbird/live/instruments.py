"""ابزارهای قابل‌انتخاب معامله (کریپتو + فارکس) — فقط Paper، بدون سفارش زنده.

هدف: نماد ثابت نباشد. کاربر/داشبورد/کانفیگ می‌تواند نماد را انتخاب یا عوض کند؛
مسیر فید و بروکر Paper از روی همین طبقه‌بندی انتخاب می‌شود.
- کریپتو: فید عمومی Bybit/Binance (بدون کلید) و بروکر Paper.
- فارکس: فید مرجع رایگان Frankfurter (نرخ مرجع روزانه، بدون کلید) و بروکر Paper فارکس.
  نرخ مرجع روزانه، مظنهٔ لحظه‌ای قابل‌معامله نیست؛ پس فقط برای Paper تحلیلی است.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List

FIAT_CURRENCIES = {
    "USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD",
    "SEK", "NOK", "DKK", "PLN", "TRY", "ZAR", "MXN", "CZK", "HUF",
}

CRYPTO_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT")

# Small, explicit major-pair set for the paper-only Forex line.
# Cross pairs stay out of the enabled line until pip-value conversion is
# validated; they are separate from CRYPTO_SYMBOLS and crypto ledgers.
FOREX_MAJOR_PAIRS = (
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF",
)
FOREX_PAIRS = FOREX_MAJOR_PAIRS

# فلزات/جای‌خالی‌های آینده روی الگوی فارکس سوار می‌شوند؛ اتصال واقعی جدا است.
METAL_SYMBOLS = ("XAUUSD", "XAGUSD")


def normalize_symbol(symbol) -> str:
    """BTC/USDT ، btc-usdt و BTCUSDT را به BTCUSDT تبدیل می‌کند."""
    return str(symbol or "").upper().replace("/", "").replace("-", "").replace("_", "").strip()


def split_forex_symbol(symbol):
    """(EURUSD) -> (EUR, USD) یا None اگر جفت فارکس نباشد."""
    n = normalize_symbol(symbol)
    if len(n) != 6 or not n.isalpha():
        return None
    return n[:3], n[3:]


def is_forex_symbol(symbol) -> bool:
    n = normalize_symbol(symbol)
    if len(n) != 6 or not n.isalpha():
        return False
    if n in FOREX_PAIRS or n in METAL_SYMBOLS:
        return True
    pair = split_forex_symbol(n)
    if pair is None:
        return False
    base, quote = pair
    base_ok = base in FIAT_CURRENCIES or base == "XAU"
    quote_ok = quote in FIAT_CURRENCIES
    return base_ok and quote_ok


def is_forex_major(symbol) -> bool:
    """True only for the small major-pair set enabled on the paper line."""
    return normalize_symbol(symbol) in FOREX_MAJOR_PAIRS


def infer_market(symbol) -> str:
    return "forex" if is_forex_symbol(symbol) else "crypto"


@dataclass(frozen=True)
class Instrument:
    symbol: str
    market: str            # crypto | forex
    base: str
    quote: str
    feed_hint: str         # مسیر پیشنهادی فید در Paper
    broker_hint: str       # بروکر Paper پیشنهادی
    data_quality: str      # real | reference_real

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol, "market": self.market,
            "base": self.base, "quote": self.quote,
            "feed_hint": self.feed_hint, "broker_hint": self.broker_hint,
            "data_quality": self.data_quality,
        }


def instrument_for(symbol) -> Instrument:
    n = normalize_symbol(symbol) or "BTCUSDT"
    if is_forex_symbol(n):
        base, quote = split_forex_symbol(n)
        return Instrument(
            symbol=n, market="forex", base=base, quote=quote,
            feed_hint="biquote (live public bid/ask)", broker_hint="forex_paper",
            data_quality="live_quote",
        )
    if n.endswith("USDT") and len(n) > 4:
        base, quote = n[:-4], "USDT"
    else:
        base, quote = n, ""
    return Instrument(
        symbol=n, market="crypto", base=base, quote=quote,
        feed_hint="auto (bybit/binance)", broker_hint="paper",
        data_quality="real",
    )


SUPPORTED_INSTRUMENTS: List[Instrument] = (
    [instrument_for(s) for s in CRYPTO_SYMBOLS]
    + [instrument_for(s) for s in FOREX_PAIRS]
)


def normalize_instruments(value, fallback: str = "BTCUSDT") -> List[str]:
    """کانفیگ را به فهرست نماد تمیز و یکتا تبدیل می‌کند.

    ورودی می‌تواند رشتهٔ جداشده با کاما/فاصله، یا لیست/تاپل/ست باشد.
    نماد انتخابی فعلی همیشه اول می‌آید تا داشبورد و اجرا از هم جدا نیفتند.
    """
    fallback_n = normalize_symbol(fallback) or "BTCUSDT"
    raw: Iterable = []
    if value is None:
        raw = []
    elif isinstance(value, str):
        raw = value.replace(";", ",").split(",")
        # فاصله هم جداکننده محسوب می‌شود
        expanded: List[str] = []
        for part in raw:
            expanded.extend(str(part).split())
        raw = expanded
    else:
        try:
            raw = list(value)
        except TypeError:
            raw = [value]
    out: List[str] = []
    for item in raw:
        n = normalize_symbol(item)
        if n and n not in out:
            out.append(n)
    if fallback_n in out:
        out.remove(fallback_n)
    out.insert(0, fallback_n)
    return out or [fallback_n]
