"""Read-only, fail-closed inspection of Paper account, ledger, and journals."""

from __future__ import annotations

import json
import math
import time
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from .brokers.paper import PaperBroker
from .config import LiveConfig
from .journal import DiskJournal
from .state import ClosedTrade, Store


class IndependentInspector:
    """Independent read-only reconciliation gate for new Paper entries."""

    def __init__(self, cfg: LiveConfig) -> None:
        self.cfg = cfg

    @staticmethod
    def _close(a: float, b: float, tolerance: float = 0.02) -> bool:
        return math.isfinite(a) and math.isfinite(b) and abs(a - b) <= max(
            tolerance, max(abs(a), abs(b)) * 1e-8
        )

    def inspect(self, mark: Optional[float] = None) -> dict:
        checks: dict[str, bool] = {}
        reasons: list[str] = []
        try:
            if str(self.cfg.mode).lower() != "paper":
                reasons.append("Inspector only authorizes Paper mode.")
            if str(self.cfg.broker).lower() != "paper":
                reasons.append("Inspector currently supports the crypto PaperBroker only.")

            store = Store(self.cfg)
            broker = PaperBroker(
                float(self.cfg.balance),
                path=Path(self.cfg.var_dir) / "broker_paper.json",
            )

            checks["paper_mode"] = str(self.cfg.mode).lower() == "paper"
            checks["paper_broker"] = str(self.cfg.broker).lower() == "paper"
            checks["account_not_halted"] = not bool(store.state.halted)
            if store.state.halted:
                reasons.append("Account is halted: " + str(store.state.halt_reason or "no reason recorded"))

            for core in ("alpha", "beta", "gamma", "ledger"):
                journal = DiskJournal(self.cfg, core)
                checks[f"{core}_journal"] = journal.verify()
                if not checks[f"{core}_journal"]:
                    reasons.append(f"{core} journal hash chain failed.")

            intents_path = Path(self.cfg.var_dir) / "trader_intents.json"
            if intents_path.exists():
                intents = json.loads(intents_path.read_text(encoding="utf-8"))
                checks["idempotency_ledger"] = isinstance(intents, dict) and bool(intents)
            else:
                checks["idempotency_ledger"] = True
            if not checks["idempotency_ledger"]:
                reasons.append("Trader idempotency ledger is empty or invalid.")

            ledger: dict[str, ClosedTrade] = {}
            if store.trades_path.exists():
                for line_number, line in enumerate(store.trades_path.read_text(encoding="utf-8").splitlines(), 1):
                    if not line.strip():
                        raise RuntimeError(f"trade ledger contains a blank line at {line_number}")
                    record = json.loads(line)
                    trade = ClosedTrade(**record)
                    if trade.id in ledger:
                        raise RuntimeError(f"duplicate trade id in append-only ledger: {trade.id}")
                    ledger[trade.id] = trade
            ledger_journal = DiskJournal(self.cfg, "ledger")
            journal_closed = []
            for entry in ledger_journal.journal.entries:
                if entry.kind == "closed_trade":
                    journal_closed.append(json.loads(entry.payload))
            if journal_closed != [asdict(ledger[trade_id]) for trade_id in ledger]:
                checks["hash_chained_trade_ledger"] = False
                reasons.append("Append-only trade records differ from the hash-chained ledger journal.")
            else:
                checks["hash_chained_trade_ledger"] = True

            state_trades = list(store.state.closed)
            ledger_ids = list(ledger)
            state_ids = [trade.id for trade in state_trades]
            if ledger:
                expected_state_ids = ledger_ids[-500:]
                state_matches = state_ids == expected_state_ids
                if state_matches:
                    ledger_tail = [asdict(ledger[trade_id]) for trade_id in expected_state_ids]
                    state_matches = [asdict(trade) for trade in state_trades] == ledger_tail
                checks["live_state_trade_ledger"] = state_matches
                if not state_matches:
                    reasons.append("Live-state closed trades differ from the append-only trade ledger.")
                trades = list(ledger.values())
            else:
                checks["live_state_trade_ledger"] = not state_trades
                trades = state_trades
                if state_trades:
                    reasons.append("Live-state closed trades exist but the append-only trade ledger is missing.")

            complete = [
                trade for trade in trades
                if trade.accounting_complete and trade.pnl is not None
                and trade.fee is not None and trade.funding is not None
                and trade.r_multiple is not None
            ]
            checks["all_closed_trades_accounted"] = len(complete) == len(trades)
            if len(complete) != len(trades):
                reasons.append(
                    f"{len(trades) - len(complete)} closed trade(s) have incomplete fee/funding/PnL records."
                )

            pnl_total = 0.0
            fee_total = 0.0
            wins = 0
            for trade in complete:
                qty = float(trade.qty)
                entry = float(trade.entry)
                exit_price = float(trade.exit)
                side = str(trade.side).upper()
                gross = ((exit_price - entry) * qty if side == "BUY"
                         else (entry - exit_price) * qty if side == "SELL" else float("nan"))
                expected_net = gross - float(trade.fee) - float(trade.funding)
                if not self._close(expected_net, float(trade.pnl), tolerance=0.00002):
                    reasons.append(f"Trade {trade.id} PnL does not reconcile to price, fees, and funding.")
                pnl_total += float(trade.pnl)
                fee_total += float(trade.fee)
                wins += int(float(trade.pnl) > 0)

            checks["trade_pnl_reconciles"] = not any("PnL does not reconcile" in r for r in reasons)
            checks["broker_realized_pnl"] = self._close(float(broker.realized_pnl), pnl_total)
            if not checks["broker_realized_pnl"]:
                reasons.append("Broker realized PnL differs from the sum of complete closed trades.")

            open_pos = store._open if isinstance(store._open, dict) else None
            broker_qty = float(broker.qty)
            if abs(broker_qty) <= 1e-12 and open_pos is None:
                open_entry_fee = 0.0
                checks["open_position_reconciles"] = True
                checks["open_funding_known"] = True
                checks["equity_reconciles"] = self._close(
                    float(broker.cash), float(broker.initial_balance) + float(broker.realized_pnl)
                )
                if not checks["equity_reconciles"]:
                    reasons.append("Flat-account cash does not reconcile to initial balance plus realized PnL.")
            elif abs(broker_qty) > 1e-12 and open_pos is not None:
                from .accounting import funding_cost_for_close
                open_funding = funding_cost_for_close(broker, open_pos.get("opened"), time.time())
                checks["open_funding_known"] = open_funding is not None
                if open_funding is None:
                    reasons.append("Open position crossed a funding settlement without a verified rate.")
                expected_side = "BUY" if broker_qty > 0 else "SELL"
                try:
                    open_entry_fee = float(open_pos["entry_fee"])
                    position_ok = (
                        str(open_pos.get("side") or "").upper() == expected_side
                        and self._close(abs(float(open_pos["qty"])), abs(broker_qty), tolerance=1e-8)
                        and self._close(float(open_pos["entry"]), float(broker.entry), tolerance=0.00002)
                        and open_entry_fee >= 0
                    )
                except (KeyError, TypeError, ValueError):
                    open_entry_fee = float("nan")
                    position_ok = False
                checks["open_position_reconciles"] = position_ok
                if not position_ok:
                    reasons.append("Open broker position does not reconcile to tracker metadata.")
                if mark is None or not math.isfinite(float(mark)) or float(mark) <= 0:
                    checks["equity_reconciles"] = False
                    reasons.append("A fresh mark is required to inspect an open position.")
                else:
                    expected_equity = (
                        float(broker.initial_balance) + float(broker.realized_pnl)
                        + float(broker.unrealized_pnl(float(mark))) - open_entry_fee
                    )
                    checks["equity_reconciles"] = self._close(
                        float(broker.equity(float(mark))), expected_equity
                    )
                    if not checks["equity_reconciles"]:
                        reasons.append("Open-position equity does not reconcile to broker PnL and entry fee.")
            else:
                open_entry_fee = 0.0
                checks["open_position_reconciles"] = False
                checks["open_funding_known"] = False
                checks["equity_reconciles"] = False
                reasons.append("Broker and tracker disagree about whether a position is open.")

            expected_fees = fee_total + (open_entry_fee if math.isfinite(open_entry_fee) else 0.0)
            checks["broker_fees"] = math.isfinite(expected_fees) and self._close(
                float(broker.fees), expected_fees, tolerance=0.00002
            )
            if not checks["broker_fees"]:
                reasons.append("Broker cumulative fees differ from the per-trade fee ledger.")

            checks["broker_trade_count"] = int(broker.trades) == len(trades)
            if not checks["broker_trade_count"]:
                reasons.append("Broker closed-trade count differs from the tracker ledger.")
            checks["broker_win_count"] = int(broker.wins) == wins
            if not checks["broker_win_count"]:
                reasons.append("Broker win count differs from independently recomputed wins.")

        except Exception as exc:
            checks["inspector_runtime"] = False
            reasons.append(f"Inspector failed closed: {type(exc).__name__}: {exc}")

        ok = not reasons and all(checks.values())
        return {
            "ok": ok,
            "status": "PASS" if ok else "BLOCK",
            "checks": checks,
            "reasons": reasons,
            "as_of": time.time(),
        }


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Read-only BlackBird Paper account inspector")
    parser.add_argument("--mark", type=float, default=None,
                        help="Fresh market mark; required when a position is open")
    args = parser.parse_args(argv)
    cfg = LiveConfig.from_env()
    result = IndependentInspector(cfg).inspect(mark=args.mark)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
