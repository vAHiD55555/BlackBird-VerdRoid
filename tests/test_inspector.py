"""Read-only Independent Inspector tests."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from blackbird.live.brokers.paper import PaperBroker
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import Candle
from blackbird.live.inspector import IndependentInspector
from blackbird.live.state import ClosedTrade, Store
from blackbird.live.tracker import Tracker
from blackbird.models import Order, Proposal, Side


class IndependentInspectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = LiveConfig(
            mode="paper", broker="paper", symbol="BTCUSDT",
            balance=10_000.0, var_dir=Path(self.tmp.name) / "var",
            plugins_enabled=False,
        )
        self.cfg.ensure_dirs()

    def tearDown(self):
        self.tmp.cleanup()

    def _complete_trade(self):
        broker = PaperBroker(
            10_000.0, maker_fee=0.0002, taker_fee=0.0006,
            path=self.cfg.var_dir / "broker_paper.json",
        )
        store = Store(self.cfg)
        tracker = Tracker(self.cfg, store, broker)
        proposal = Proposal(
            scout="constitution", side=Side.BUY, symbol="BTCUSDT",
            entry=100.0, stop=99.0, target=102.0,
            rationale="Inspector test", confidence=0.8,
        )
        order = Order(symbol="BTCUSDT", side=Side.BUY, quantity=1.0,
                      price=100.0, maker=True)
        before = broker.fees
        broker.submit(order)
        entry_fee = broker.fees - before
        tracker.register(proposal, order, "inspector-trade", entry_fee=entry_fee)
        candle = Candle(ts=time.time(), open=100.0, high=102.0,
                        low=100.0, close=102.0, volume=10.0)
        trade = tracker.check(candle, 102.0)
        self.assertIsNotNone(trade)
        return broker, store, trade

    def test_empty_paper_account_passes(self):
        result = IndependentInspector(self.cfg).inspect()
        self.assertTrue(result["ok"], result["reasons"])
        self.assertEqual(result["status"], "PASS")

    def test_complete_trade_reconciles(self):
        _, _, trade = self._complete_trade()
        self.assertTrue(trade.accounting_complete, repr(trade))
        self.assertIsNotNone(trade.r_multiple)
        result = IndependentInspector(self.cfg).inspect(mark=102.0)
        self.assertTrue(result["ok"], result["reasons"])
        self.assertEqual(result["status"], "PASS")

    def test_tampered_trade_pnl_is_blocked(self):
        _, store, trade = self._complete_trade()
        store.state.closed[-1].pnl = float(trade.pnl) + 0.5
        store.save()
        result = IndependentInspector(self.cfg).inspect(mark=102.0)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "BLOCK")
        self.assertTrue(any("ledger" in reason.lower() for reason in result["reasons"]))

    def test_tampered_append_only_ledger_pnl_is_recomputed_and_blocked(self):
        import json
        _, store, trade = self._complete_trade()
        changed_pnl = float(trade.pnl) + 0.5
        store.state.closed[-1].pnl = changed_pnl
        store.save()
        lines = store.trades_path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[-1])
        record["pnl"] = changed_pnl
        lines[-1] = json.dumps(record, ensure_ascii=False)
        store.trades_path.write_text(chr(10).join(lines) + chr(10), encoding="utf-8")
        from blackbird.live.journal import DiskJournal
        journal_path = self.cfg.var_dir / "journal" / "ledger.jsonl"
        journal_path.unlink()
        DiskJournal(self.cfg, "ledger").append("closed_trade", record)
        result = IndependentInspector(self.cfg).inspect(mark=102.0)
        self.assertFalse(result["ok"])
        self.assertFalse(result["checks"].get("trade_pnl_reconciles", True), result)

    def test_incomplete_trade_is_blocked(self):
        store = Store(self.cfg)
        store.add_closed(ClosedTrade(
            id="unknown", symbol="BTCUSDT", side="BUY", qty=1.0,
            entry=100.0, exit=101.0, stop=99.0, target=102.0,
            opened=time.time() - 60, closed=time.time(),
            r_multiple=None, pnl=None, fee=None, reason="legacy",
            funding=None, accounting_complete=False,
        ))
        result = IndependentInspector(self.cfg).inspect(mark=101.0)
        self.assertFalse(result["ok"])
        self.assertTrue(any("incomplete" in reason for reason in result["reasons"]))

    def test_corrupt_journal_is_blocked(self):
        journal_dir = self.cfg.var_dir / "journal"
        journal_dir.mkdir(parents=True, exist_ok=True)
        (journal_dir / "alpha.jsonl").write_text("{broken\n", encoding="utf-8")
        result = IndependentInspector(self.cfg).inspect(mark=100.0)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "BLOCK")
        self.assertFalse(result["checks"].get("inspector_runtime", True))


if __name__ == "__main__":
    unittest.main()
