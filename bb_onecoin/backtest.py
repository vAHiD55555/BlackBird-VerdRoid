"""Honest net-of-fee backtest for the one-coin core.

Data: real Bybit BTCUSDT 1m candles (public archive), aggregated to 5m bars
for signals and simulated bar by bar. Entry happens at the next bar open;
stops are checked before targets when a bar touches both. Every fill pays
the full round-trip cost (22 bp, split even between entry and exit).
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .engine import (
    OneCoinConfig,
    calc_drawdown,
    entry_fee,
    exit_fee,
    net_pnl,
    validate_entry,
)
from .strategy import Bar, STRATEGIES, aggregate

ARCHIVE_BASE = ("https://public.bybit.com/kline_for_metatrader4/"
                "BTCUSDT/2024/")
ARCHIVE_FILES = [
    "BTCUSDT_1_2024-08-01_2024-08-31.csv.gz",
    "BTCUSDT_1_2024-09-01_2024-09-30.csv.gz",
    "BTCUSDT_1_2024-10-01_2024-10-31.csv.gz",
]


def _parse_ts(text: str) -> float:
    # "2024.08.01 00:00" in UTC
    import datetime as _dt
    d = _dt.datetime.strptime(text.strip(), "%Y.%m.%d %H:%M")
    return d.replace(tzinfo=_dt.timezone.utc).timestamp()


def ensure_archive(raw_dir: Path, files: list[str] | None = None) -> list[Path]:
    raw_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in (files or ARCHIVE_FILES):
        p = raw_dir / name
        if not p.exists() or p.stat().st_size == 0:
            url = ARCHIVE_BASE + name
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                p.write_bytes(resp.read())
        paths.append(p)
    return paths


def load_1m(paths: list[Path]) -> list[Bar]:
    by_ts: dict[int, Bar] = {}
    for p in paths:
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            for row in csv.reader(fh):
                if not row or len(row) < 6:
                    continue
                try:
                    ts = _parse_ts(row[0])
                    bar = Bar(ts=ts, open=float(row[1]), high=float(row[2]),
                              low=float(row[3]), close=float(row[4]),
                              volume=float(row[5]))
                except ValueError:
                    continue
                by_ts[int(ts)] = bar
    return [by_ts[k] for k in sorted(by_ts)]


def simulate(bars: list[Bar], htf: list[Bar], signals: list[Optional[dict]],
             start: int, end: int, cfg: OneCoinConfig,
             initial_balance: float = 10_000.0) -> dict[str, Any]:
    """Simulate [start, end) bars with one position at a time."""
    equity = initial_balance
    peak = initial_balance
    max_dd = 0.0
    trades: list[dict[str, Any]] = []
    fees_paid = 0.0
    position: Optional[dict[str, Any]] = None
    pending: Optional[dict] = None
    trade_seq = 0

    for i in range(start, end):
        bar = bars[i]

        # 1) Enter at this bar's open if there was a signal at the last close.
        if position is None and pending is not None:
            sig = pending
            pending = None
            entry = bar.open
            sign = 1.0 if sig["side"] == "long" else -1.0
            # Re-anchor stop/target to the actual fill using the same distance.
            stop_dist = abs(sig["entry"] - sig["stop"])
            reward_dist = abs(sig["target"] - sig["entry"])
            stop = entry - sign * stop_dist
            target = entry + sign * reward_dist
            try:
                qty, risk_amount, metrics = validate_entry(
                    sig["side"], entry, stop, target, equity, cfg)
            except Exception:
                qty = 0.0
            if qty > 0:
                trade_seq += 1
                fee_e = entry_fee(qty, entry, cfg)
                position = {
                    "id": f"{cfg.symbol}-{trade_seq:06d}",
                    "side": sig["side"], "qty": qty, "entry": entry,
                    "stop": stop, "target": target,
                    "entry_ts": bar.ts, "fee_entry": fee_e,
                    "risk_amount": risk_amount,
                    "rr_after_fees": metrics["rr_after_fees"],
                }

        # 2) Check exit on this bar (stop first: conservative).
        if position is not None:
            p = position
            exit_price: Optional[float] = None
            reason = ""
            if p["side"] == "long":
                if bar.low <= p["stop"]:
                    exit_price = bar.open if bar.open <= p["stop"] else p["stop"]
                    reason = "stop_loss"
                elif bar.high >= p["target"]:
                    exit_price = bar.open if bar.open >= p["target"] else p["target"]
                    reason = "target"
            else:
                if bar.high >= p["stop"]:
                    exit_price = bar.open if bar.open >= p["stop"] else p["stop"]
                    reason = "stop_loss"
                elif bar.low <= p["target"]:
                    exit_price = bar.open if bar.open <= p["target"] else p["target"]
                    reason = "target"
            if exit_price is not None:
                fee_x = exit_fee(p["qty"], exit_price, cfg)
                gross, pnl = net_pnl(p["side"], p["qty"], p["entry"],
                                     exit_price, p["fee_entry"], fee_x)
                fee_total = p["fee_entry"] + fee_x
                equity += pnl
                fees_paid += fee_total
                peak, dd = calc_drawdown(equity, peak)
                max_dd = max(max_dd, -dd)
                trades.append({
                    "id": p["id"], "side": p["side"], "qty": p["qty"],
                    "entry_price": p["entry"], "exit_price": exit_price,
                    "stop": p["stop"], "target": p["target"],
                    "entry_ts": p["entry_ts"], "exit_ts": bar.ts,
                    "exit_reason": reason,
                    "fee_entry": p["fee_entry"], "fee_exit": fee_x,
                    "fee_total": fee_total,
                    "gross_pnl": gross, "pnl": pnl,
                    "equity_after": equity, "peak_equity_after": peak,
                    "drawdown_after": dd,
                })
                position = None

        # 3) Generate a signal at this close for the next bar's open.
        if position is None and i < end - 1:
            sig = signals[i]
            if sig is not None:
                pending = sig

    wins = sum(1 for t in trades if t["pnl"] > 0)
    losses = sum(1 for t in trades if t["pnl"] <= 0)
    total_pnl = sum(t["pnl"] for t in trades)
    gross_pnl = sum(t["gross_pnl"] for t in trades)
    summary = {
        "start_ts": bars[start].ts,
        "end_ts": bars[end - 1].ts,
        "bars": end - start,
        "initial_balance": initial_balance,
        "end_equity": round(equity, 2),
        "total_net_pnl": round(total_pnl, 2),
        "gross_pnl": round(gross_pnl, 2),
        "fees_paid": round(fees_paid, 2),
        "return_pct": round(total_pnl / initial_balance * 100.0, 3),
        "trades": len(trades),
        "wins": wins,
        "losses": losses,
        "win_rate": round(wins / len(trades) * 100.0, 2) if trades else 0.0,
        "avg_net_per_trade": round(total_pnl / len(trades), 2) if trades else 0.0,
        "max_drawdown_pct": round(max_dd * 100.0, 3),
        "long_trades": sum(1 for t in trades if t["side"] == "long"),
        "short_trades": sum(1 for t in trades if t["side"] == "short"),
        "open_at_end": position is not None,
    }
    return {"summary": summary, "trades": trades}


@dataclass
class Split:
    warmup: int
    is_start: int
    split: int
    end: int


def make_split(n: int, warmup: int = 220, is_frac: float = 0.70) -> Split:
    split = warmup + int((n - warmup) * is_frac)
    return Split(warmup=warmup, is_start=warmup, split=split, end=n)


def run_all(bars_1m: list[Bar], cfg: OneCoinConfig | None = None,
            is_frac: float = 0.70) -> dict[str, Any]:
    cfg = cfg or OneCoinConfig()
    bars_5m = aggregate(bars_1m, 300)
    bars_1h = aggregate(bars_1m, 3600)
    sp = make_split(len(bars_5m), is_frac=is_frac)
    results: dict[str, Any] = {}
    for name, fn in STRATEGIES.items():
        signals = fn(bars_5m, bars_1h, cfg)
        is_res = simulate(bars_5m, bars_1h, signals, sp.is_start, sp.split,
                          cfg)
        oos_res = simulate(bars_5m, bars_1h, signals, sp.split, sp.end, cfg)
        results[name] = {
            "in_sample": is_res["summary"],
            "out_of_sample": oos_res["summary"],
            "in_sample_trades": is_res["trades"],
            "out_of_sample_trades": oos_res["trades"],
        }
    ranked = sorted(
        results.items(),
        key=lambda kv: kv[1]["in_sample"]["total_net_pnl"],
        reverse=True,
    )
    best_name = ranked[0][0]
    return {
        "config": {
            "symbol": cfg.symbol,
            "cost_bp": cfg.cost_bp,
            "risk_per_trade": cfg.risk_per_trade,
            "max_stop_pct": cfg.max_stop_pct,
            "min_rr_after_fees": cfg.min_rr_after_fees,
            "initial_balance": cfg.initial_balance,
            "is_fraction": is_frac,
        },
        "data": {
            "source": "Bybit public kline archive (BTCUSDT 1m, Aug-Oct 2024)",
            "bars_1m": len(bars_1m),
            "bars_5m": len(bars_5m),
            "first_ts": bars_1m[0].ts,
            "last_ts": bars_1m[-1].ts,
            "in_sample_bars_5m": sp.split - sp.is_start,
            "out_of_sample_bars_5m": sp.end - sp.split,
        },
        "strategies": {name: {
            "in_sample": r["in_sample"],
            "out_of_sample": r["out_of_sample"],
        } for name, r in results.items()},
        "best_in_sample": best_name,
        "best_out_of_sample": results[best_name]["out_of_sample"],
        "raw": results,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="One-coin BTCUSDT net-of-fee backtest")
    ap.add_argument("--data-dir", default="data/raw")
    ap.add_argument("--out", default="reports/onecoin_backtest.json")
    ap.add_argument("--is-frac", type=float, default=0.70)
    args = ap.parse_args(argv)

    paths = ensure_archive(Path(args.data_dir))
    bars = load_1m(paths)
    res = run_all(bars, OneCoinConfig(), is_frac=args.is_frac)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    printable = {k: v for k, v in res.items() if k != "raw"}
    out_path.write_text(json.dumps(printable, ensure_ascii=False, indent=2),
                        encoding="utf-8")

    print(f"data: {res['data']['bars_1m']} 1m bars -> "
          f"{res['data']['bars_5m']} 5m bars (Aug-Oct 2024, Bybit BTCUSDT)")
    print(f"IS: {res['data']['in_sample_bars_5m']} 5m bars | "
          f"OOS: {res['data']['out_of_sample_bars_5m']} 5m bars")
    print(f"cost: {res['config']['cost_bp']} bp round trip, risk "
          f"{res['config']['risk_per_trade'] * 100:.1f}% per trade, "
          f"min R/R after fees {res['config']['min_rr_after_fees']}")
    for name, r in res["strategies"].items():
        for seg in ("in_sample", "out_of_sample"):
            s = r[seg]
            print(f"{name:14s} {seg:14s} trades={s['trades']:3d} "
                  f"win={s['win_rate']:6.2f}% net={s['total_net_pnl']:9.2f} "
                  f"avg={s['avg_net_per_trade']:7.2f} fees={s['fees_paid']:9.2f} "
                  f"maxDD={s['max_drawdown_pct']:5.2f}%")
    best = res["best_in_sample"]
    oos = res["best_out_of_sample"]
    print(f"\nbest in-sample: {best} -> net {res['strategies'][best]['in_sample']['total_net_pnl']:.2f}")
    print(f"its out-of-sample: net {oos['total_net_pnl']:.2f} "
          f"({oos['trades']} trades, win {oos['win_rate']:.2f}%, "
          f"avg {oos['avg_net_per_trade']:.2f}, fees {oos['fees_paid']:.2f}, "
          f"maxDD {oos['max_drawdown_pct']:.2f}%)")
    profitable = oos["total_net_pnl"] > 0
    print(f"out-of-sample profitable after fees: {profitable}")
    print(f"summary written to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
