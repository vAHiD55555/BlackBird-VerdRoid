#!/usr/bin/env python3
"""Paper loop for the one-coin BTCUSDT core (Bybit public prices, no keys).

Fetches closed 5m/1h candles from Bybit's public API, runs one cycle, and
persists live_state.json, trades.jsonl, equity_snapshots.jsonl and HALT in
the spool folder (default var/onecoin). Reuses the existing BybitFeed.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bb_onecoin.engine import Ledger, OneCoinConfig, run_cycle  # noqa: E402
from bb_onecoin.strategy import Bar, STRATEGIES, aggregate  # noqa: E402


def make_strategy_fn(name: str, cfg: OneCoinConfig):
    fn = STRATEGIES[name]

    def strategy(candle: Bar):
        return None  # signals are produced from the candle series below

    return fn


def run_once(cfg: OneCoinConfig, strategy_name: str = "ema_pullback") -> dict:
    from blackbird.live.feeds import BybitFeed

    feed = BybitFeed()
    rows_5m = feed.candles(cfg.symbol, "5m", 240)
    rows_1h = feed.candles(cfg.symbol, "1h", 240)
    bars_5m = [Bar(ts=float(c.ts), open=float(c.open), high=float(c.high),
                   low=float(c.low), close=float(c.close),
                   volume=float(getattr(c, "volume", 0.0))) for c in rows_5m]
    bars_1h = [Bar(ts=float(c.ts), open=float(c.open), high=float(c.high),
                   low=float(c.low), close=float(c.close),
                   volume=float(getattr(c, "volume", 0.0))) for c in rows_1h]
    last = bars_5m[-1]
    signals = STRATEGIES[strategy_name](bars_5m, bars_1h, cfg)
    sig = signals[-2]  # signal at the last closed bar, not the forming bar
    ledger = Ledger(cfg=cfg)

    def strategy(candle):
        return sig

    return run_cycle(ledger, strategy, last, ts=last.ts)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spool", default="var/onecoin")
    ap.add_argument("--strategy", default="ema_pullback",
                    choices=sorted(STRATEGIES))
    ap.add_argument("--cycles", type=int, default=1)
    ap.add_argument("--sleep", type=float, default=300.0)
    args = ap.parse_args()
    cfg = OneCoinConfig(spool_dir=args.spool)
    for i in range(args.cycles):
        try:
            res = run_once(cfg, args.strategy)
            print({"cycle": i + 1, "action": res.get("action"),
                   "opened": res.get("opened"), "closed": res.get("closed"),
                   "rejected": res.get("rejected")})
        except Exception as exc:  # noqa: BLE001
            print({"cycle": i + 1, "error": f"{type(exc).__name__}: {exc}"})
        if i + 1 < args.cycles:
            time.sleep(args.sleep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
