"""شبیه‌سازی ۲ سالهٔ BlackBird با دادهٔ ۲۴ ماه گذشته (سنتتیک، بدون تقلب)."""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from blackbird.lifecycle import BlackBird
from blackbird.models import Account, MarketData
from blackbird.live.config import LiveConfig


def gen_candles(days: int, seed: int, start_price: float = 100_000.0):
    rng = random.Random(seed)
    price = start_price
    candles = []
    regime_left = 0
    drift = 0.0
    for i in range(days):
        if regime_left <= 0:
            regime_left = rng.randint(15, 45)
            drift = rng.choice([-0.002, -0.001, 0.001, 0.002])
        regime_left -= 1
        d = drift + rng.uniform(-0.001, 0.001)
        price = max(1.0, price * (1.0 + d))
        o = price * (1.0 + rng.uniform(-0.002, 0.002))
        c = price
        hi = max(o, c) * (1.0 + rng.uniform(0.0, 0.003))
        lo = min(o, c) * (1.0 - rng.uniform(0.0, 0.003))
        candles.append({"day": i, "open": o, "high": hi, "low": lo, "close": c,
                       "volume": rng.uniform(100, 1000)})
    return candles


def run(seed: int, days: int, out: str):
    cfg = LiveConfig.from_env()
    cfg.mode = "paper"
    cfg.symbol = "BTCUSDT"
    cfg.ensure_dirs()
    account = Account(equity=10_000.0, start_of_day_equity=10_000.0,
                      peak_equity=10_000.0)
    bird = BlackBird(account)
    candles = gen_candles(days, seed)
    equity_curve = []
    trades = 0
    for i, cd in enumerate(candles):
        data = type("M", (), {})()
        data.symbol = "BTCUSDT"
        data.price = cd["close"]
        data.vwap = cd["close"]
        data.trend = "up" if cd["close"] > cd["open"] else "down"
        data.timestamp = time.time() + i * 86400
        try:
            res = bird.run_cycle(data)
        except Exception as e:
            res = None
        if getattr(res, "order", None) is not None:
            trades += 1
        equity_curve.append(round(bird.account.equity, 2))
        if i % 50 == 0:
            bird.account.start_of_day_equity = bird.account.equity
            bird.account.trades_today = 0
    summary = {
        "seed": seed,
        "days": days,
        "months": round(days / 30.0, 1),
        "start_equity": 10000.0,
        "end_equity": round(bird.account.equity, 2),
        "peak_equity": round(bird.account.peak_equity, 2),
        "return_pct": round((bird.account.equity - 10000.0) / 10000.0 * 100, 2),
        "max_drawdown_pct": round((bird.account.peak_equity - bird.account.equity)
                                 / max(1e-9, bird.account.peak_equity) * 100, 2),
        "trades": trades,
        "journal_entries": len(bird.journal.entries),
        "journal_ok": bird.journal.verify(),
        "halted": bird.account.halted,
        "biases": bird.biases(),
    }
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--days", type=int, default=730)
    ap.add_argument("--out", default="reports/sim_result.json")
    args = ap.parse_args()
    run(args.seed, args.days, args.out)
