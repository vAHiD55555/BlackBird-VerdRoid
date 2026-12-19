"""اجرای زیرساخت زندهٔ BlackBird.

  python run_live.py                 # سه هسته، حالت کاغذی (پیش‌فرض)
  python run_live.py --once          # یک چرخهٔ کامل، بدون فرآیند جدا
  Live mode is disabled in this build; Paper mode only.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import replace

from blackbird.live.config import LiveConfig
from blackbird.live.instruments import normalize_instruments, normalize_symbol
from blackbird.cores.supervisor import Supervisor, run_once, run_simulation


def main() -> None:
    ap = argparse.ArgumentParser(description="BlackBird live infrastructure")
    ap.add_argument("--mode", default=None, choices=("paper",), help="paper only; live trading is disabled")
    ap.add_argument("--symbol", default=None)
    ap.add_argument("--symbols", default=None,
                    help="فهرست جداشده با کاما، مثل BTCUSDT,ETHUSDT,EURUSD")
    ap.add_argument("--balance", type=float, default=None)
    ap.add_argument("--broker", default=None, choices=("auto", "paper", "forex_paper"), help="Paper brokers only; live brokers are disabled")
    ap.add_argument("--feed", default=None, help="auto | bybit | binance | frankfurter | synthetic")
    ap.add_argument("--interval", default=None)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--simulate", type=int, default=0,
                    help="n چرخهٔ سریالی با یک فید واحد")
    args = ap.parse_args()

    cfg = LiveConfig.from_env()
    if args.mode:
        cfg.mode = args.mode
    if args.symbol:
        cfg.symbol = args.symbol
    if args.balance:
        cfg.balance = args.balance
    if args.broker:
        cfg.broker = args.broker
    if args.feed:
        cfg.feed = args.feed
    if args.interval:
        cfg.interval = args.interval
    if args.symbols:
        _parts = [p for chunk in args.symbols.replace(";", ",").split(",")
                  for p in chunk.split()]
        _parsed = [normalize_symbol(x) for x in _parts if normalize_symbol(x)]
        if _parsed and not args.symbol:
            cfg.symbol = _parsed[0]
        cfg.symbols = normalize_instruments(_parsed, cfg.symbol)
    else:
        cfg.symbols = normalize_instruments(getattr(cfg, "symbols", None), cfg.symbol)
    errors = cfg.validate()
    if errors:
        print("CONFIG INVALID:", errors)
        return
    cfg.ensure_dirs()

    print("BlackBird config:", json.dumps(cfg.redacted(), ensure_ascii=False))

    if args.once:
        results = []
        for sym in cfg.symbols:
            c = replace(cfg, symbol=sym, symbols=list(cfg.symbols))
            results.append({"symbol": sym, "result": run_once(c)})
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return
    if args.simulate:
        results = []
        for sym in cfg.symbols:
            c = replace(cfg, symbol=sym, symbols=list(cfg.symbols))
            results.append({"symbol": sym,
                            "result": run_simulation(c, args.simulate)})
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return
    Supervisor(cfg).run_forever()


if __name__ == "__main__":
    main()