#!/usr/bin/env python3
"""Check public Biquote Forex quote reachability from the current host.

No account, API key, broker credentials, or third-party Python packages required.
Exit code 0 means every requested symbol returned a fresh, open Bid/Ask quote.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime


BASE = "https://biquote.io"
DEFAULT_SYMBOLS = ("EURUSD", "GBPUSD", "USDJPY", "AUDUSD")


def check_symbol(symbol: str, timeout: float = 8.0) -> dict:
    url = f"{BASE}/api/{symbol}?allowStale=false"
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "BlackBird-FX-Feed-Check/1.0"}
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return {"symbol": symbol, "ok": False, "error": f"{type(exc).__name__}: {exc}"}

    elapsed_ms = round((time.monotonic() - started) * 1000, 1)
    try:
        bid = float(payload["bid"])
        ask = float(payload["ask"])
        age = float(payload.get("quoteAgeSeconds", float("inf")))
        timestamp = datetime.fromisoformat(str(payload["timestamp"]).replace("Z", "+00:00"))
        valid = (
            bid > 0 and ask >= bid
            and payload.get("marketState") == "open"
            and payload.get("stale") is False
            and age <= 60.0
            and timestamp.timestamp() <= time.time() + 5.0
        )
        return {
            "symbol": symbol, "ok": bool(valid), "bid": bid, "ask": ask,
            "spread": round(ask - bid, 8), "quote_age_seconds": age,
            "timestamp": timestamp.isoformat(), "source": payload.get("source"),
            "market_state": payload.get("marketState"), "request_ms": elapsed_ms,
        }
    except (KeyError, TypeError, ValueError) as exc:
        return {"symbol": symbol, "ok": False, "error": f"invalid quote payload: {exc}"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", nargs="+", default=list(DEFAULT_SYMBOLS))
    parser.add_argument("--timeout", type=float, default=8.0)
    args = parser.parse_args()
    results = [check_symbol(str(s).upper().replace("/", "").replace("-", ""), args.timeout)
               for s in args.symbols]
    print(json.dumps({"provider": "Biquote", "results": results,
                      "all_ok": all(row.get("ok") for row in results)},
                     ensure_ascii=False, indent=2))
    return 0 if all(row.get("ok") for row in results) else 3


if __name__ == "__main__":
    raise SystemExit(main())
