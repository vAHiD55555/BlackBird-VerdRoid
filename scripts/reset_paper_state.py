#!/usr/bin/env python3
"""Clean reset of BlackBird paper engine state under /var.

Only touches these exact paths:
  <var>/spool/HALT                 -> removed
  <var>/live_state.json            -> fresh 1000 USDT paper state
  <var>/broker_paper.json          -> fresh 1000 USDT paper broker
  <var>/trades.jsonl               -> backed up to trades.jsonl.corrupt-<date>, then emptied
  <var>/equity_snapshots.jsonl     -> emptied (fresh)

Nothing else is deleted or rewritten. Default <var> is /var.
Usage:
  python scripts/reset_paper_state.py [--var-dir /var] [--backup-suffix 20261229]
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

FRESH_BALANCE = 1000.0


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def reset(var_dir: Path, backup_suffix: str | None = None,
          balance: float = FRESH_BALANCE) -> dict:
    var_dir = Path(var_dir)
    suffix = backup_suffix or time.strftime("%Y%m%d", time.gmtime())
    day = time.strftime("%Y-%m-%d", time.gmtime())
    now = time.time()

    halt_path = var_dir / "spool" / "HALT"
    halt_existed = halt_path.exists()
    if halt_existed:
        halt_path.unlink()

    trades_path = var_dir / "trades.jsonl"
    backup_path = var_dir / f"trades.jsonl.corrupt-{suffix}"
    backed_up = False
    if trades_path.exists() and trades_path.stat().st_size > 0:
        # Keep the old corrupt file; if a backup with this suffix exists, add a counter.
        target = backup_path
        n = 1
        while target.exists():
            target = var_dir / f"trades.jsonl.corrupt-{suffix}-{n}"
            n += 1
        target.write_bytes(trades_path.read_bytes())
        backup_path = target
        backed_up = True

    live_state = {
        "equity": float(balance),
        "day": day,
        "start_of_day_equity": float(balance),
        "peak_equity": float(balance),
        "trades_today": 0,
        "last_trade_ts": 0.0,
        "halted": False,
        "halt_reason": "",
        "cycles": 0,
        "updated": now,
        "closed": [],
        "open": None,
    }
    broker = {
        "cash": float(balance),
        "qty": 0.0,
        "entry": 0.0,
        "opened": 0.0,
        "entry_fee": 0.0,
        "fees": 0.0,
        "ts": now,
        "realized_pnl": 0.0,
        "trades": 0,
        "wins": 0,
        "initial_balance": float(balance),
    }

    _atomic_write(var_dir / "live_state.json",
                  json.dumps(live_state, ensure_ascii=False, indent=2))
    _atomic_write(var_dir / "broker_paper.json",
                  json.dumps(broker, ensure_ascii=False, indent=2))
    _atomic_write(trades_path, "")
    _atomic_write(var_dir / "equity_snapshots.jsonl", "")
    return {
        "var_dir": str(var_dir),
        "halt_removed": bool(halt_existed),
        "trades_backup": str(backup_path) if backed_up else None,
        "trades_cleared": True,
        "equity_snapshots_cleared": True,
        "balance": float(balance),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Reset BlackBird paper state under /var")
    ap.add_argument("--var-dir", default="/var", help="state directory (default: /var)")
    ap.add_argument("--backup-suffix", default=None,
                    help="suffix for trades backup (default: UTC YYYYMMDD)")
    ap.add_argument("--balance", type=float, default=FRESH_BALANCE)
    args = ap.parse_args()
    result = reset(Path(args.var_dir), args.backup_suffix, args.balance)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
