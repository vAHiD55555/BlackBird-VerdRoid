"""Regression tests for fee-aware Paper PnL and fail-closed persistence."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from blackbird.live.brokers.paper import PaperBroker
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import Candle
from blackbird.live.http import LiveError
from blackbird.live.state import Store
from blackbird.live.tracker import Tracker
from blackbird.models import Order, Proposal, Side


class PaperAccountingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = LiveConfig()
        self.cfg.var_dir = Path(self.tmp.name) / "var"
        self.cfg.mode = "paper"
        self.cfg.broker = "paper"
        self.cfg.symbol = "BTCUSDT"
        self.cfg.ensure_dirs()

    def tearDown(self):
        self.tmp.cleanup()

    def _open(self):
        broker = PaperBroker(10_000.0, maker_fee=0.0002, taker_fee=0.0006,
                             path=self.cfg.var_dir / "broker_paper.json")
        store = Store(self.cfg)
        tracker = Tracker(self.cfg, store, broker)
        proposal = Proposal(
            scout="constitution", side=Side.BUY, symbol="BTCUSDT",
            entry=100.0, stop=99.0, target=102.0,
            rationale="accounting test", confidence=0.8,
        )
        order = Order(symbol="BTCUSDT", side=Side.BUY, quantity=1.0,
                      price=100.0, maker=True)
        before = broker.fees
        broker.submit(order)
        entry_fee = broker.fees - before
        tracker.register(proposal, order, "accounting-test", entry_fee=entry_fee)
        return broker, store, tracker

    def test_reconcile_detects_broker_position_without_tracker_metadata(self):
        broker = PaperBroker(10_000.0, path=self.cfg.var_dir / "broker_paper.json")
        order = Order(symbol="BTCUSDT", side=Side.BUY, quantity=1.0,
                      price=100.0, maker=True)
        broker.submit(order)
        store = Store(self.cfg)
        tracker = Tracker(self.cfg, store, broker)
        self.assertFalse(tracker.reconcile())
        self.assertTrue(store.state.halted)

    def test_reconcile_accepts_matching_position(self):
        broker, store, tracker = self._open()
        self.assertTrue(tracker.reconcile())
        self.assertFalse(store.state.halted)

    def test_reconcile_detects_mismatched_quantity(self):
        broker, store, tracker = self._open()
        store._open["qty"] = 2.0
        self.assertFalse(tracker.reconcile())
        self.assertTrue(store.state.halted)

    def test_target_exit_uses_maker_and_records_both_fees(self):
        broker, store, tracker = self._open()
        candle = Candle(ts=time.time(), open=100.0, high=102.0,
                        low=100.0, close=102.0, volume=10.0)
        trade = tracker.check(candle, 102.0)
        self.assertIsNotNone(trade)
        self.assertTrue(trade.accounting_complete)
        self.assertEqual(trade.funding, 0.0)
        self.assertAlmostEqual(trade.fee, 0.02 + 102.0 * 0.0002, places=8)
        self.assertAlmostEqual(trade.pnl, 2.0 - 102.0 * 0.0002 - 0.02, places=8)
        self.assertAlmostEqual(broker.realized_pnl, trade.pnl, places=8)
        self.assertEqual(broker.trades, 1)
        self.assertFalse(store.state.halted)

    def test_stop_exit_uses_taker_and_records_both_fees(self):
        broker, store, tracker = self._open()
        candle = Candle(ts=time.time(), open=100.0, high=100.0,
                        low=98.0, close=99.0, volume=10.0)
        trade = tracker.check(candle, 99.0)
        self.assertIsNotNone(trade)
        self.assertTrue(trade.accounting_complete)
        self.assertEqual(trade.funding, 0.0)
        expected_exit_fee = 99.0 * 0.0006
        self.assertAlmostEqual(trade.fee, 0.02 + expected_exit_fee, places=8)
        self.assertAlmostEqual(trade.pnl, -1.0 - expected_exit_fee - 0.02, places=8)
        self.assertAlmostEqual(broker.realized_pnl, trade.pnl, places=8)

    def test_missing_legacy_entry_fee_is_unknown_and_halts_new_entries(self):
        broker, store, tracker = self._open()
        store._open["entry_fee"] = None
        candle = Candle(ts=time.time(), open=100.0, high=102.0,
                        low=100.0, close=102.0, volume=10.0)
        trade = tracker.check(candle, 102.0)
        self.assertIsNotNone(trade)
        self.assertFalse(trade.accounting_complete)
        self.assertIsNone(trade.pnl)
        self.assertIsNone(trade.fee)
        self.assertTrue(store.state.halted)
        self.assertEqual(broker.trades, 1)
        self.assertEqual(store.snapshot()["accounting_incomplete_trades"], 1)

    def test_funding_settlement_without_rate_makes_pnl_unknown_and_halts(self):
        from unittest import mock
        broker, store, tracker = self._open()
        store._open["opened"] = 8 * 60 * 60 - 60
        candle = Candle(ts=8 * 60 * 60 + 1, open=100.0, high=102.0,
                        low=100.0, close=102.0, volume=10.0)
        with mock.patch("blackbird.live.tracker.time.time", return_value=8 * 60 * 60 + 1):
            trade = tracker.check(candle, 102.0)
        self.assertIsNotNone(trade)
        self.assertFalse(trade.accounting_complete)
        self.assertIsNone(trade.funding)
        self.assertIsNone(trade.pnl)
        self.assertTrue(store.state.halted)

    def test_trade_without_funding_record_is_not_accounted(self):
        from blackbird.live.state import ClosedTrade
        store = Store(self.cfg)
        store.add_closed(ClosedTrade(
            id="legacy-no-funding", symbol="BTCUSDT", side="BUY", qty=1.0,
            entry=100.0, exit=101.0, stop=99.0, target=102.0,
            opened=time.time() - 60, closed=time.time(),
            r_multiple=1.0, pnl=1.0, fee=0.1, reason="target",
            accounting_complete=True, funding=None,
        ))
        self.assertEqual(store.snapshot()["accounting_complete_trades"], 0)
        self.assertEqual(store.snapshot()["accounting_incomplete_trades"], 1)

    def test_corrupt_paper_broker_state_does_not_reset_balance(self):
        path = self.cfg.var_dir / "broker_paper.json"
        path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(LiveError):
            PaperBroker(10_000.0, path=path)

    def test_corrupt_live_state_does_not_reset_equity_or_halt(self):
        path = self.cfg.var_dir / "live_state.json"
        path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            Store(self.cfg)


if __name__ == "__main__":
    unittest.main()
