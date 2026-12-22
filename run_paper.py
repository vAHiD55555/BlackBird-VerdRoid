"""Paper-mode runner — Phase 2 backbone.

Runs the existing BlackBird core pipeline in paper mode only.
Never places live orders. Records every cycle to a JSONL journal
and labels the resolved feed source; synthetic fallback runs are
flagged NOT PROMOTABLE (plumbing smoke test only).

Usage (from the v3.4-full root):
  python run_paper.py --cycles 1
  python run_paper.py --cycles 20 --feed auto --symbol BTCUSDT
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path


def _find_root() -> Path:
    here = Path(__file__).resolve().parent
    cands = [
        here,
        here / "Internal" / "blackbird_dl" / "v34_full",
        here.parent / "Internal" / "blackbird_dl" / "v34_full",
        Path("/storage/emulated/0/Documents/Verdroid/Internal/blackbird_dl/v34_full"),
        Path.cwd(),
    ]
    for c in cands:
        if (c / "blackbird" / "live" / "config.py").exists():
            return c
    return here


ROOT = _find_root()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _forex_feed_block_reason(market: str, feed_quality: str) -> str | None:
    """Fail closed: daily reference/synthetic/offline data is not a tradable FX quote."""
    if str(market or "").strip().lower() == "forex" and str(feed_quality or "").strip().lower() != "live_quote":
        return "forex_requires_fresh_tradable_quote_feed"
    return None


def _forex_feature_block_reason(market: str, forex_enabled: bool) -> str | None:
    """Forex paper line is off by default behind an explicit feature flag."""
    if str(market or "").strip().lower() == "forex" and not bool(forex_enabled):
        return "forex_feature_disabled"
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="BlackBird Paper runner (Phase 2)")
    ap.add_argument("--symbol", default="BTCUSDT")
    ap.add_argument("--balance", type=float, default=None,
                    help="override balance; Forex uses BLACKBIRD_FOREX_BALANCE unless given")
    ap.add_argument("--feed", default="auto", choices=["auto", "live", "bybit", "okx", "bitget", "mexc", "binance", "frankfurter", "biquote", "synthetic"])
    ap.add_argument("--broker", default="paper", help="paper-only runner; forex symbols auto-select forex_paper, live brokers are refused")
    ap.add_argument("--interval", default="5")
    ap.add_argument("--cycles", type=int, default=1)
    ap.add_argument("--out", default=None, help="JSONL journal path (default: <repo>/reports/paper_runs.jsonl)")
    args = ap.parse_args()

    if (ROOT / "config.json").exists():
        os.chdir(ROOT)

    from blackbird.live.config import LiveConfig
    from blackbird.live.feeds import AutoFeed
    from blackbird.live.instruments import infer_market, normalize_instruments, normalize_symbol
    from blackbird.cores.supervisor import run_once

    cfg = LiveConfig.from_env()
    cfg.mode = "paper"
    cfg.symbol = normalize_symbol(args.symbol) or "BTCUSDT"
    cfg.symbols = normalize_instruments(
        [cfg.symbol] + list(getattr(cfg, "symbols", []) or []), cfg.symbol)
    # hard safety: paper runner can never reach a live broker;
    # forex symbols use the Paper forex broker (spark/spread/margin accounting)
    market = infer_market(cfg.symbol)
    cfg.broker = "forex_paper" if market == "forex" else "paper"
    # Forex has its own budget and never changes the main paper balance.
    if args.balance is not None:
        if market == "forex":
            cfg.forex_balance = float(args.balance)
        else:
            cfg.balance = float(args.balance)
    cfg.feed = args.feed
    cfg.interval = args.interval
    cfg.ensure_dirs()

    # Forex paper line is off by default; fail closed before any probe/cycle.
    flag_block = _forex_feature_block_reason(
        cfg.market, bool(getattr(cfg, "forex_enabled", False)))
    if flag_block:
        blocked = {
            "cycles": 0, "executed": 0, "market": cfg.market,
            "blocked": True, "reason": flag_block, "promotable": False,
            "forex_enabled": False,
            "forex_balance": cfg.forex_balance,
            "cost_model": getattr(cfg, "forex_commission_model", ""),
        }
        print(json.dumps(blocked, ensure_ascii=False, indent=2))
        print("BLOCKED: Forex paper line is disabled by default (BLACKBIRD_FOREX_ENABLED=1 enables paper only).")
        return 3

    errors = cfg.validate()
    if errors:
        print("CONFIG INVALID:", errors)
        return 2

    out = Path(args.out) if args.out else ROOT / "reports" / "paper_runs.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)

    # Resolve the real feed source once; label quality honestly.
    feed = AutoFeed(cfg.feed, interval=getattr(cfg, "interval", "5"), frankfurter_base_url=getattr(cfg, "frankfurter_base_url", "https://api.frankfurter.dev/v1"))
    probe_price, probe_err = None, ""
    try:
        probe_price = feed.ticker(cfg.symbol)
    except Exception as e:  # noqa: BLE001 - journal it, keep plumbing test alive
        probe_err = f"{type(e).__name__}: {e}"
    active = getattr(feed, "active", "unavailable")
    if active in ("bybit", "binance", "okx", "bitget", "mexc"):
        feed_quality = "real"
    elif active == "frankfurter":
        feed_quality = "reference_real"
    elif active == "biquote":
        feed_quality = "live_quote"
    elif active == "synthetic":
        feed_quality = "synthetic_fallback"
    else:
        feed_quality = "unavailable"

    # Frankfurter is a daily reference-rate source, not a tradable FX quote.
    # Do not let the strategy produce apparently executable Forex paper trades
    # from daily mid/reference data. Until a fresh bid/ask-capable public FX
    # adapter is installed and validated, fail closed before any paper cycle.
    if _forex_feed_block_reason(cfg.market, feed_quality):
        blocked = {
            "cycles": 0,
            "executed": 0,
            "feed_active": active,
            "feed_quality": feed_quality,
            "promotable": False,
            "market": cfg.market,
            "blocked": True,
            "reason": "forex_requires_fresh_tradable_quote_feed",
            "probe_error": probe_err or None,
            "journal": str(out),
        }
        print(json.dumps(blocked, ensure_ascii=False, indent=2))
        print("BLOCKED: daily reference/synthetic/offline FX data cannot drive paper entries.")
        return 3

    records = []
    for k in range(max(1, args.cycles)):
        result = run_once(cfg)
        rec = {
            "ts": time.time(),
            "cycle": k + 1,
            "mode": "paper",
            "symbol": cfg.symbol,
            "feed_requested": cfg.feed,
            "feed_active": active,
            "feed_quality": feed_quality,
            "forex_enabled": bool(getattr(cfg, "forex_enabled", False)),
            "cost_model": (getattr(cfg, "forex_commission_model", "")
                           if cfg.market == "forex" else None),
            "probe_price": probe_price,
            "probe_error": probe_err,
            "result": result,
        }
        records.append(rec)
        with out.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    executed = sum(1 for r in records if r["result"].get("executed") or r["result"].get("order"))
    no_proposal = sum(1 for r in records if r["result"].get("reason") == "no_proposal")
    summary = {
        "cycles": len(records),
        "executed": executed,
        "no_proposal": no_proposal,
        "feed_active": active,
        "feed_quality": feed_quality,
        "promotable": feed_quality == "real",
        "market": cfg.market,
        "forex_enabled": bool(getattr(cfg, "forex_enabled", False)),
        "forex_balance": cfg.forex_balance,
        "active_balance": cfg.active_balance,
        "cost_model": (getattr(cfg, "forex_commission_model", "")
                       if cfg.market == "forex" else None),
        "session": cfg.session_status(),
        "journal": str(out),
        "last_state": records[-1]["result"].get("state") if records else None,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if cfg.market == "forex" and getattr(cfg, "forex_commission_model", "") == "spread_only_unverified":
        print("WARNING: Forex commission is zero/default — spread-only scenario, unverified, NOT a real broker cost.")
    if feed_quality == "reference_real":
        print("WARNING: Frankfurter daily reference rate — analytic Paper only, NOT promotable to live trading (not a tradable quote).")
    elif feed_quality != "real":
        print(f"WARNING: feed_quality={feed_quality} — NOT promotable. Re-run with a real feed (auto).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
