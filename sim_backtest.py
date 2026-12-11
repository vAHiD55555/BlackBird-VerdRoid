"""پس‌تست ۲ سالهٔ BlackBird (RuleBook) روی کندل‌های روزانهٔ سنتتیک."""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from blackbird.live.config import LiveConfig
from blackbird.live.feeds import Candle
from blackbird.live.rulebook import RuleBook, RuleConfig
from blackbird.models import Side


def gen_candles(days, seed, start=100_000.0):
    rng = random.Random(seed)
    price = start
    out = []
    regime_left = 0
    drift = 0.0
    for i in range(days):
        if regime_left <= 0:
            regime_left = rng.randint(20, 60)
            drift = rng.choice([-0.0015, -0.0008, 0.0008, 0.0015])
        regime_left -= 1
        d = drift + rng.uniform(-0.0007, 0.0007)
        price = max(1.0, price * (1.0 + d))
        o = price * (1.0 + rng.uniform(-0.002, 0.002))
        c = price
        hi = max(o, c) * (1.0 + rng.uniform(0.0, 0.004))
        lo = min(o, c) * (1.0 - rng.uniform(0.0, 0.004))
        out.append(Candle(ts=float(i * 86400), open=o, high=hi, low=lo,
                         close=c, volume=rng.uniform(100, 1000)))
    return out


def run(seed, days, out):
    cfg = LiveConfig.from_env()
    cfg.mode = "paper"
    cfg.ensure_dirs()
    candles = gen_candles(days, seed)
    book = RuleBook(cfg, RuleConfig())
    equity = 10_000.0
    peak = equity
    max_dd = 0.0
    fees = 0.0
    trades = 0
    wins = 0
    last_trade_ts = 0.0
    trades_today = 0
    now_base = 1_700_000_000.0
    i = 50
    n = len(candles)
    while i < n:
        window = candles[:i + 1]
        price = candles[i].close
        now = now_base + i * 86400
        prop = book.evaluate(window, price, "BTCUSDT", equity, trades_today,
                            last_trade_ts, now)
        if prop is not None:
            entry = price
            stop = prop.stop
            target = prop.target
            side = prop.side
            qty = (equity * cfg.risk_per_trade) / max(1e-9, abs(entry - stop))
            qty = min(qty, equity / entry)
            exit_price = None
            j = i + 1
            while j < n and j < i + 12:
                hi, lo = candles[j].high, candles[j].low
                if side == Side.BUY:
                    if lo <= stop:
                        exit_price = stop
                        break
                    if hi >= target:
                        exit_price = target
                        break
                else:
                    if hi >= stop:
                        exit_price = stop
                        break
                    if lo <= target:
                        exit_price = target
                        break
                j += 1
            if exit_price is None and j < n:
                exit_price = candles[j].close
            if exit_price is not None:
                fee = (entry + exit_price) * qty * cfg.maker_fee
                fees += fee
                if side == Side.BUY:
                    pnl = (exit_price - entry) * qty - fee
                else:
                    pnl = (entry - exit_price) * qty - fee
                equity += pnl
                trades += 1
                trades_today += 1
                last_trade_ts = candles[j].ts + now_base
                if pnl > 0:
                    wins += 1
                peak = max(peak, equity)
                dd = (peak - equity) / peak if peak else 0.0
                max_dd = max(max_dd, dd)
                i = j + 1
                continue
        i += 1
        if i % 30 == 0:
            trades_today = 0

    summary = {
        "seed": seed,
        "days": days,
        "months": round(days / 30.0, 1),
        "start_equity": 10000.0,
        "end_equity": round(equity, 2),
        "return_pct": round((equity - 10000.0) / 10000.0 * 100, 2),
        "trades": trades,
        "wins": wins,
        "win_rate": round(wins / trades * 100, 1) if trades else 0.0,
        "max_drawdown_pct": round(max_dd * 100, 2),
        "fees": round(fees, 2),
        "candles": len(candles),
    }
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--days", type=int, default=730)
    ap.add_argument("--out", default="reports/backtest_result.json")
    args = ap.parse_args()
    run(args.seed, args.days, args.out)
