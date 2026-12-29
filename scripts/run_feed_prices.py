#!/usr/bin/env python3
"""Standalone price feed process: candles -> indicators -> signed webhook.

Runs alone without the dashboard or news feed. It never places orders and
uses only free public market APIs (no exchange keys, paper only).

Outputs:
  var/feed_prices_status.json  (small status file, one entry per symbol)
  GET /healthz on BLACKBIRD_FEED_PRICES_HEALTH_PORT (default 20092)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from blackbird.live.feeds import AutoFeed, interval_seconds  # noqa: E402
from blackbird.live.http import LiveError  # noqa: E402
from blackbird.live.price_webhook import (  # noqa: E402
    SECRET_ENV, URL_ENV, build_price_payload, deliver_price_webhook,
    iso_utc, webhook_settings,
)
from blackbird.live.process_health import (  # noqa: E402
    read_json_file, start_health_server, write_json_atomic,
)

DEFAULT_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT",
                   "LINKUSDT", "SUIUSDT")
DEFAULT_FOREX = ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD")
DEFAULT_TIMEFRAME = "1m"
DEFAULT_LIMIT = 120
DEFAULT_CYCLE_SECONDS = 30


def _log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [feed-prices] {msg}", flush=True)


def _parse_list(raw: str) -> list[str]:
    out: list[str] = []
    for chunk in str(raw or "").replace(";", ",").split(","):
        for token in chunk.split():
            sym = token.strip().upper().replace("/", "").replace("-", "")
            if sym and sym not in out:
                out.append(sym)
    return out


def symbols_from_env() -> list[str]:
    crypto_raw = (os.environ.get("BLACKBIRD_FEED_PRICES_SYMBOLS")
                  or os.environ.get("BLACKBIRD_SYMBOLS") or "")
    crypto = _parse_list(crypto_raw) or list(DEFAULT_SYMBOLS)
    include_fx = (os.environ.get("BLACKBIRD_FEED_PRICES_FOREX", "1")
                  .strip().lower() not in ("0", "false", "no", "off"))
    if not include_fx:
        return crypto
    fx_raw = (os.environ.get("BLACKBIRD_FOREX_SYMBOLS")
              or os.environ.get("BLACKBIRD_FEED_PRICES_FOREX_SYMBOLS") or "")
    fx = _parse_list(fx_raw) or list(DEFAULT_FOREX)
    out = list(crypto)
    for sym in fx:
        if sym not in out:
            out.append(sym)
    return out


def timeframe_from_env() -> str:
    return ((os.environ.get("BLACKBIRD_FEED_TIMEFRAME")
             or os.environ.get("BLACKBIRD_INTERVAL") or DEFAULT_TIMEFRAME)
            .strip() or DEFAULT_TIMEFRAME)


def status_file() -> Path:
    raw = (os.environ.get("BLACKBIRD_FEED_PRICES_STATUS") or "").strip()
    if raw:
        return Path(raw)
    raw_var = (os.environ.get("BLACKBIRD_VAR_DIR") or "").strip()
    base = Path(raw_var) if raw_var else (ROOT / "var")
    return base / "feed_prices_status.json"


def health_port() -> int:
    raw = (os.environ.get("BLACKBIRD_FEED_PRICES_HEALTH_PORT")
           or os.environ.get("BLACKBIRD_FEED_PRICES_PORT") or "20092")
    try:
        return int(raw)
    except ValueError:
        return 20092


def _ema(values: list[float], period: int) -> float | None:
    if not values:
        return None
    period = max(1, int(period))
    k = 2.0 / (period + 1.0)
    e = values[0]
    for v in values[1:]:
        e = v * k + e * (1 - k)
    return e


def _rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) <= period:
        return None
    gains = losses = 0.0
    for i in range(1, period + 1):
        delta = closes[i] - closes[i - 1]
        if delta >= 0:
            gains += delta
        else:
            losses -= delta
    avg_gain = gains / period
    avg_loss = losses / period
    for i in range(period + 1, len(closes)):
        delta = closes[i] - closes[i - 1]
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def _atr(rows, period: int = 14) -> float | None:
    if len(rows) < 2:
        return None
    trs = []
    for i in range(1, len(rows)):
        c, p = rows[i], rows[i - 1]
        trs.append(max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close)))
    use = trs[-period:]
    return sum(use) / len(use) if use else None


def compute_indicators(rows) -> dict:
    closes = [float(r.close) for r in rows]
    if not closes:
        return {}
    last = closes[-1]
    def _round(value, digits=6):
        return None if value is None else round(float(value), digits)
    sma20 = sum(closes[-20:]) / len(closes[-20:]) if len(closes) >= 20 else None
    sma50 = sum(closes[-50:]) / len(closes[-50:]) if len(closes) >= 50 else None
    ema12 = _ema(closes[-60:], 12)
    ema26 = _ema(closes[-60:], 26)
    macd = (ema12 - ema26) if ema12 is not None and ema26 is not None else None
    # Signal is EMA(9) of a short MACD series for a stable simple value.
    macd_series = []
    for i in range(1, len(closes) + 1):
        window = closes[:i]
        e12 = _ema(window[-60:], 12)
        e26 = _ema(window[-60:], 26)
        if e12 is not None and e26 is not None:
            macd_series.append(e12 - e26)
    macd_signal = _ema(macd_series[-35:], 9)
    # VWAP over the recent window (volume-less feeds fall back to mean close).
    recent = rows[-20:]
    total_vol = sum(float(getattr(r, "volume", 0.0) or 0.0) for r in recent)
    if total_vol > 0:
        vwap = sum(((r.high + r.low + r.close) / 3.0) * float(r.volume or 0.0)
                   for r in recent) / total_vol
    else:
        vwap = sum(float(r.close) for r in recent) / len(recent)
    dev = (last - vwap) / max(1e-9, abs(vwap))
    trend = "up" if dev > 0.0015 else ("down" if dev < -0.0015 else "range")
    prev = closes[-20] if len(closes) >= 20 else closes[0]
    change_pct = ((last - prev) / prev * 100.0) if prev else None
    return {
        "sma20": _round(sma20),
        "sma50": _round(sma50),
        "ema12": _round(ema12),
        "ema26": _round(ema26),
        "rsi14": _round(_rsi(closes, 14), 3),
        "atr14": _round(_atr(rows, 14)),
        "vwap": _round(vwap),
        "macd": _round(macd),
        "macd_signal": _round(macd_signal),
        "change_pct_20": _round(change_pct, 4),
        "trend": trend,
        "last_close": _round(last),
    }


def max_age_for(timeframe: str) -> float:
    raw = (os.environ.get("BLACKBIRD_FEED_MAX_AGE_SEC") or "").strip()
    if raw:
        try:
            return max(1.0, float(raw))
        except ValueError:
            pass
    return max(180.0, float(interval_seconds(timeframe)) * 3.0)


def is_stale_candles(rows, timeframe: str, now: float | None = None) -> tuple[bool, float | None]:
    now = float(now if now is not None else time.time())
    if not rows:
        return True, None
    age = max(0.0, now - float(rows[-1].ts))
    return age > max_age_for(timeframe), age


def process_symbol(feed, symbol: str, timeframe: str, limit: int,
                   now: float | None = None) -> dict:
    """Fetch candles and build indicators for one symbol, no network mocking."""
    now = float(now if now is not None else time.time())
    rows = feed.candles(symbol, timeframe, int(limit))
    stale, age = is_stale_candles(rows, timeframe, now)
    indicators = compute_indicators(rows)
    source = str(getattr(feed, "active", None) or "unknown")
    payload = build_price_payload(
        symbol=symbol, timeframe=timeframe,
        last_close=float(rows[-1].close) if rows else 0.0,
        candle_timestamps=[iso_utc(r.ts) for r in rows],
        indicators=indicators, source=source, processed_at=iso_utc(now),
        stale=stale)
    entry = {
        "ok": bool(rows) and not stale,
        "stale": bool(stale),
        "age_seconds": None if age is None else round(age, 3),
        "source": source,
        "timeframe": timeframe,
        "last_close": float(rows[-1].close) if rows else None,
        "candle_ts": float(rows[-1].ts) if rows else None,
        "candle_count": len(rows),
        "indicators": indicators,
        "payload": payload,
        "error": ("stale candles: newest %.0fs old" % age) if stale and age is not None else "",
    }
    return entry


def run_cycle(feed, symbols: list[str], timeframe: str, limit: int,
              url: str, secret: str, now: float | None = None,
              deliver=None, log=None) -> dict:
    """Process every symbol once, send one signed webhook per valid price.

    Stale prices are flagged and never sent (fail-closed: no entry on stale).
    """
    now = float(now if now is not None else time.time())
    deliver = deliver or deliver_price_webhook
    log = log or _log
    results: dict[str, dict] = {}
    webhook = {"url_set": bool(url), "sent": 0, "failed": 0, "skipped": 0,
               "dropped": 0, "results": []}
    errors: list[dict] = []
    for symbol in symbols:
        try:
            entry = process_symbol(feed, symbol, timeframe, limit, now=now)
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            results[symbol] = {"ok": False, "stale": True, "source": None,
                               "timeframe": timeframe, "error": err}
            errors.append({"symbol": symbol, "error": err})
            continue
        payload = entry.pop("payload", None)
        if not entry.get("ok"):
            entry["webhook"] = "skipped_stale"
            webhook["skipped"] += 1
            results[symbol] = entry
            errors.append({"symbol": symbol, "error": entry.get("error") or "stale"})
            continue
        if deliver is deliver_price_webhook:
            out = deliver(url, secret, payload)
        else:
            out = deliver(url, secret, payload)
        entry["webhook"] = out
        if out.get("delivered"):
            webhook["sent"] += 1
        elif out.get("skipped"):
            webhook["skipped"] += 1
        elif out.get("reason") == "dropped":
            webhook["dropped"] += 1
            webhook["failed"] += 1
        else:
            webhook["failed"] += 1
        webhook["results"].append({"symbol": symbol, **out})
        results[symbol] = entry
    if not url:
        log("price webhook URL is unset (%s); feed continues fail-open" % URL_ENV)
    return {"symbols": results, "webhook": webhook, "errors": errors, "timeframe": timeframe}


def write_status(record: dict, path: Path | None = None) -> None:
    path = path or status_file()
    try:
        write_json_atomic(str(path), record)
    except OSError as exc:
        _log(f"cannot write status {path}: {exc}")


def _build_status(out: dict, symbols: list[str], timeframe: str,
                  now: float, errors: list[str]) -> dict:
    sym_results = out.get("symbols", {})
    good = [s for s, v in sym_results.items() if v.get("ok")]
    stale = [s for s, v in sym_results.items() if v.get("stale")]
    ok = bool(good) and not errors
    return {
        "service": "feed-prices",
        "process": "feed-prices",
        "ok": bool(ok),
        "paper_only": True,
        "stale": not bool(good),
        "stale_after_sec": max_age_for(timeframe),
        "last_update": iso_utc(now),
        "last_update_ts": now,
        "processed_at": iso_utc(now),
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "pid": os.getpid(),
        "health_port": health_port(),
        "timeframe": timeframe,
        "configured_symbols": list(symbols),
        "ok_symbols": good,
        "stale_symbols": stale,
        "count": len(good),
        "source": (out.get("source") or
                   (sym_results.get(good[0], {}).get("source") if good else None)),
        "symbols": sym_results,
        "webhook": out.get("webhook", {}),
        "webhook_url_set": (out.get("webhook") or {}).get("url_set", False),
        "errors": out.get("errors", []),
        "error": "; ".join(errors)[:800],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BlackBird standalone price feed")
    parser.add_argument("--once", action="store_true", help="run one cycle and exit")
    args = parser.parse_args(argv)

    symbols = symbols_from_env()
    timeframe = timeframe_from_env()
    try:
        limit = int(os.environ.get("BLACKBIRD_FEED_CANDLES", str(DEFAULT_LIMIT)))
    except ValueError:
        limit = DEFAULT_LIMIT
    try:
        cycle_sec = int(os.environ.get("BLACKBIRD_FEED_PRICES_CYCLE_SECONDS")
                        or os.environ.get("FEED_PRICES_CYCLE_SECONDS")
                        or str(DEFAULT_CYCLE_SECONDS))
    except ValueError:
        cycle_sec = DEFAULT_CYCLE_SECONDS
    cycle_sec = max(5, cycle_sec)

    # Health server reads the last status file; it never fetches prices.
    path = status_file()
    start_health_server(health_port(), "feed-prices",
                        status_fn=lambda: read_json_file(str(path)))
    feed = AutoFeed("auto", timeframe)
    _log(f"start: symbols={symbols} timeframe={timeframe} "
         f"limit={limit} cycle={cycle_sec}s health_port={health_port()} "
         f"sources={','.join(feed.sources)}")
    url, secret = webhook_settings()
    if not url:
        _log(f"{URL_ENV} is unset; feed runs fail-open without webhook")
    elif not secret:
        _log(f"{SECRET_ENV} is unset with webhook URL set; signing with empty secret")

    while True:
        now = time.time()
        cycle_errors: list[str] = []
        try:
            out = run_cycle(feed, symbols, timeframe, limit, url, secret, now=now)
        except Exception:  # never crash the standalone feed
            tb = traceback.format_exc(limit=4)
            cycle_errors.append(tb.strip().splitlines()[-1][:300])
            out = {"symbols": {}, "webhook": {"url_set": bool(url), "sent": 0,
                                              "failed": 0, "skipped": 0,
                                              "dropped": 0, "results": []},
                   "errors": [{"error": cycle_errors[0]}]}
        record = _build_status(out, symbols, timeframe, now, cycle_errors)
        write_status(record, path)
        _log(f"cycle done: ok={record['ok_symbols']} stale={record['stale_symbols']} "
             f"source={record.get('source')} webhook_sent={record['webhook'].get('sent', 0)} "
             f"failed={record['webhook'].get('failed', 0)}")
        if args.once:
            return 0 if record.get("ok") else 1
        time.sleep(cycle_sec)


if __name__ == "__main__":
    raise SystemExit(main())
