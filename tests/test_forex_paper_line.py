# -*- coding: utf-8 -*-
"""Offline tests for the paper-only Forex line."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from blackbird.live import feeds as feeds_mod
from blackbird.live.brokers import make_broker
from blackbird.live.brokers.forex_paper import ForexPaperBroker, forex_cost_gate
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import AutoFeed
from blackbird.live.http import LiveError
from blackbird.live.instruments import (
    FOREX_MAJOR_PAIRS,
    infer_market,
    is_forex_major,
)
from run_paper import _forex_feed_block_reason, _forex_feature_block_reason


class ForexFeatureFlagTests(unittest.TestCase):
    def test_forex_flag_off_by_default(self):
        cfg = LiveConfig(symbol="EURUSD")
        self.assertFalse(cfg.forex_enabled)
        self.assertTrue(any("FOREX_ENABLED" in e for e in cfg.validate()))

    def test_forex_enabled_paper_config_is_valid(self):
        cfg = LiveConfig(symbol="EURUSD", broker="paper", forex_enabled=True)
        self.assertEqual(cfg.validate(), [])

    def test_forex_live_is_refused_even_when_enabled(self):
        cfg = LiveConfig(symbol="EURUSD", broker="paper", mode="live",
                         forex_enabled=True, api_key="k", api_secret="s")
        with self.assertRaises(LiveError):
            make_broker(cfg, None)
        self.assertTrue(any("Paper" in e for e in cfg.validate()))

    def test_forex_flag_env_parsing(self):
        tmp = Path(tempfile.mkdtemp()) / "missing.json"
        with mock.patch.dict(os.environ, {"BLACKBIRD_FOREX_ENABLED": "1"}, clear=True):
            self.assertTrue(LiveConfig.from_env(tmp).forex_enabled)
        with mock.patch.dict(os.environ, {"BLACKBIRD_FOREX_ENABLED": "0"}, clear=True):
            self.assertFalse(LiveConfig.from_env(tmp).forex_enabled)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(LiveConfig.from_env(tmp).forex_enabled)

    def test_runner_blocks_forex_when_flag_off(self):
        self.assertEqual(_forex_feature_block_reason("forex", False),
                         "forex_feature_disabled")
        self.assertIsNone(_forex_feature_block_reason("forex", True))
        self.assertIsNone(_forex_feature_block_reason("crypto", False))

    def test_runner_still_blocks_non_live_quote_quality(self):
        self.assertEqual(
            _forex_feed_block_reason("forex", "reference_real"),
            "forex_requires_fresh_tradable_quote_feed",
        )
        for quality in ("synthetic_fallback", "unavailable", "none", "", "real"):
            self.assertIsNotNone(_forex_feed_block_reason("forex", quality))
        self.assertIsNone(_forex_feed_block_reason("forex", "live_quote"))

    def test_major_pair_set_is_small_and_separate(self):
        self.assertEqual(
            FOREX_MAJOR_PAIRS,
            ("EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF"),
        )
        for pair in FOREX_MAJOR_PAIRS:
            self.assertTrue(is_forex_major(pair))
            self.assertEqual(infer_market(pair), "forex")
        self.assertFalse(is_forex_major("NZDUSD"))
        self.assertFalse(is_forex_major("EURJPY"))
        self.assertFalse(is_forex_major("BTCUSDT"))

    def test_non_major_pair_refused_by_forex_broker(self):
        b = ForexPaperBroker(10_000.0)
        from blackbird.models import Order, Side
        order = Order(symbol="NZDUSD", side=Side.BUY, quantity=10_000.0,
                      price=0.60, maker=True)
        with self.assertRaises(LiveError):
            b.submit(order)

    def test_forex_ledger_and_journal_are_separate_from_crypto(self):
        from blackbird.live.journal import DiskJournal
        from blackbird.live.state import Store
        tmp = Path(tempfile.mkdtemp())
        crypto = LiveConfig(symbol="BTCUSDT", var_dir=tmp)
        forex = LiveConfig(symbol="EURUSD", var_dir=tmp, forex_enabled=True)
        self.assertEqual(Store(crypto).path.name, "live_state.json")
        self.assertEqual(Store(forex).path.name, "live_state_forex.json")
        self.assertEqual(Store(crypto).trades_path.name, "trades.jsonl")
        self.assertEqual(Store(forex).trades_path.name, "trades_forex.jsonl")
        self.assertEqual(DiskJournal(crypto, "alpha").path.name, "alpha.jsonl")
        self.assertEqual(DiskJournal(forex, "alpha").path.name, "alpha_forex.jsonl")

    def test_commission_model_label(self):
        self.assertEqual(
            LiveConfig(symbol="EURUSD", forex_enabled=True).forex_commission_model,
            "spread_only_unverified")
        self.assertEqual(
            LiveConfig(symbol="EURUSD", forex_enabled=True,
                       forex_commission_usd_per_lot=7.0).forex_commission_model,
            "spread_plus_commission")


class ForexQuoteFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc).timestamp()
        self.stamp = datetime.fromtimestamp(self.now, timezone.utc).isoformat().replace("+00:00", "Z")

    def _fresh(self):
        return {
            "symbol": "EURUSD", "bid": 1.06840, "ask": 1.06845,
            "mid": 1.068425, "timestamp": self.stamp, "quoteAgeSeconds": 1,
            "stale": False, "marketState": "open", "source": "ScoreCM.com",
        }

    def test_stale_closed_future_and_invalid_spread_rejected(self):
        feed = feeds_mod.BiquoteFeed(clock=lambda: self.now, retry_attempts=1)
        stale = self._fresh()
        stale.update({
            "quoteAgeSeconds": 61, "stale": False,
            "timestamp": datetime.fromtimestamp(self.now - 61, timezone.utc).isoformat(),
        })
        with mock.patch.object(feeds_mod, "get_json", return_value=stale):
            with self.assertRaises(LiveError):
                feed.ticker("EURUSD")
        closed = self._fresh()
        closed["marketState"] = "closed"
        with mock.patch.object(feeds_mod, "get_json", return_value=closed):
            with self.assertRaises(LiveError):
                feed.ticker("EURUSD")
        future = self._fresh()
        future["timestamp"] = datetime.fromtimestamp(self.now + 30, timezone.utc).isoformat()
        with mock.patch.object(feeds_mod, "get_json", return_value=future):
            with self.assertRaises(LiveError):
                feed.ticker("EURUSD")
        bad_spread = self._fresh()
        bad_spread.update({"bid": 1.0700, "ask": 1.0690})
        with mock.patch.object(feeds_mod, "get_json", return_value=bad_spread):
            with self.assertRaises(LiveError):
                feed.ticker("EURUSD")

    def test_fresh_quote_preserves_bid_ask_mid_and_spread(self):
        feed = feeds_mod.BiquoteFeed(clock=lambda: self.now, retry_attempts=1)
        with mock.patch.object(feeds_mod, "get_json", return_value=self._fresh()):
            price = feed.ticker("EURUSD")
        self.assertAlmostEqual(price, 1.068425)
        self.assertAlmostEqual(feed.last_quote["spread_bps"], (0.00005 / 1.068425) * 10000)
        self.assertEqual(feed.last_quote["source"], "ScoreCM.com")


class ForexCostGateTests(unittest.TestCase):
    def test_cost_gate_allows_profit_above_spread_and_commission(self):
        gate = forex_cost_gate("EURUSD", 1.0870, 1.0900, 33_333.0,
                               spread_bps=8.0, commission_usd_per_lot=7.0)
        self.assertTrue(gate["allowed"])
        self.assertEqual(gate["cost_model"], "spread_plus_commission")
        self.assertAlmostEqual(gate["commission_usd"], (33_333.0 / 100_000.0) * 7.0 * 2.0)
        self.assertGreater(gate["expected_profit_usd"], gate["total_cost_usd"])

    def test_cost_gate_blocks_high_spread(self):
        gate = forex_cost_gate("EURUSD", 1.0870, 1.0900, 33_333.0,
                               spread_bps=100.0, commission_usd_per_lot=0.0)
        self.assertFalse(gate["allowed"])
        self.assertEqual(gate["cost_model"], "spread_only_unverified")

    def test_cost_gate_blocks_when_commission_exceeds_edge(self):
        low = forex_cost_gate("EURUSD", 1.0870, 1.0900, 33_333.0,
                              spread_bps=8.0, commission_usd_per_lot=0.0)
        high = forex_cost_gate("EURUSD", 1.0870, 1.0900, 33_333.0,
                               spread_bps=8.0, commission_usd_per_lot=500.0)
        self.assertTrue(low["allowed"])
        self.assertFalse(high["allowed"])
        self.assertEqual(low["cost_model"], "spread_only_unverified")
        self.assertEqual(high["cost_model"], "spread_plus_commission")

    def test_cost_gate_usdjpy_profit_in_usd(self):
        gate = forex_cost_gate("USDJPY", 155.0, 155.50, 10_000.0,
                               spread_bps=8.0, commission_usd_per_lot=7.0)
        expected = (155.50 - 155.0) * 10_000.0 / 155.0
        self.assertAlmostEqual(gate["expected_profit_usd"], expected)
        self.assertTrue(gate["allowed"])


class ForexPartialCloseTests(unittest.TestCase):
    def test_default_commission_is_labelled_spread_only_unverified(self):
        b = ForexPaperBroker(10_000.0)
        self.assertTrue(b.commission_unverified)
        self.assertEqual(b.cost_model, "spread_only_unverified")
        b2 = ForexPaperBroker(10_000.0, commission_usd_per_lot=7.0)
        self.assertFalse(b2.commission_unverified)
        self.assertEqual(b2.cost_model, "spread_plus_commission")

    def test_partial_close_preserves_remaining_position(self):
        b = ForexPaperBroker(10_000.0, spread_bps=8.0, leverage=50.0)
        from blackbird.models import Order, Side
        order = Order(symbol="EURUSD", side=Side.BUY, quantity=100_000.0,
                      price=1.087, maker=True)
        b.submit(order)
        b.close(40_000.0, 1.090, "partial")
        self.assertAlmostEqual(b.qty, 60_000.0)
        self.assertEqual(b.position()["symbol"], "EURUSD")
        self.assertAlmostEqual(b.position()["entry"], 1.087)
        b.close(60_000.0, 1.091, "final")
        self.assertEqual(b.qty, 0.0)
        self.assertIsNone(b.position())

    def test_partial_close_commission_accounting(self):
        b = ForexPaperBroker(10_000.0, spread_bps=0.0, leverage=50.0,
                             commission_usd_per_lot=7.0)
        from blackbird.models import Order, Side
        order = Order(symbol="EURUSD", side=Side.BUY, quantity=100_000.0,
                      price=1.087, maker=True)
        b.submit(order)
        self.assertAlmostEqual(b.fees, 7.0)
        b.close(40_000.0, 1.087, "partial")
        self.assertAlmostEqual(b.qty, 60_000.0)
        self.assertAlmostEqual(b.fees, 7.0 + 2.8)
        b.close(60_000.0, 1.087, "final")
        self.assertEqual(b.qty, 0.0)
        self.assertAlmostEqual(b.fees, 14.0)


class ForexBudgetIsolationTests(unittest.TestCase):
    def test_forex_balance_default_and_env_parsing(self):
        tmp = Path(tempfile.mkdtemp()) / "missing.json"
        cfg = LiveConfig(symbol="EURUSD", balance=1000.0)
        self.assertEqual(cfg.forex_balance, 100.0)
        with mock.patch.dict(os.environ, {
                "BLACKBIRD_BALANCE": "1000",
                "BLACKBIRD_FOREX_BALANCE": "100"}, clear=True):
            env_cfg = LiveConfig.from_env(tmp)
        self.assertEqual(env_cfg.balance, 1000.0)
        self.assertEqual(env_cfg.forex_balance, 100.0)
        with mock.patch.dict(os.environ, {
                "BLACKBIRD_FOREX_BALANCE": "250"}, clear=True):
            self.assertEqual(LiveConfig.from_env(tmp).forex_balance, 250.0)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(LiveConfig.from_env(tmp).forex_balance, 100.0)

    def test_forex_balance_must_be_positive(self):
        cfg = LiveConfig(symbol="EURUSD", forex_enabled=True,
                         forex_balance=0.0)
        self.assertTrue(any("FOREX_BALANCE" in e for e in cfg.validate()))
        cfg.forex_balance = -5.0
        self.assertTrue(any("FOREX_BALANCE" in e for e in cfg.validate()))

    def test_active_balance_routes_by_market(self):
        crypto = LiveConfig(symbol="BTCUSDT", balance=1000.0,
                            forex_balance=100.0)
        forex = LiveConfig(symbol="EURUSD", balance=1000.0,
                           forex_balance=100.0, forex_enabled=True)
        self.assertEqual(crypto.active_balance, 1000.0)
        self.assertEqual(forex.active_balance, 100.0)

    def test_forex_broker_uses_forex_budget_not_main_balance(self):
        tmp = Path(tempfile.mkdtemp())
        main = LiveConfig(symbol="BTCUSDT", balance=1000.0,
                          forex_balance=100.0, var_dir=tmp)
        fx = LiveConfig(symbol="EURUSD", balance=1000.0,
                        forex_balance=100.0, forex_enabled=True, var_dir=tmp)
        main_broker = make_broker(main, tmp / "broker_paper.json")
        fx_broker = make_broker(fx, tmp / "broker_paper.json")
        self.assertAlmostEqual(main_broker.cash, 1000.0)
        self.assertEqual(main_broker.name, "paper")
        self.assertAlmostEqual(fx_broker.cash, 100.0)
        self.assertEqual(fx_broker.name, "forex_paper")
        self.assertEqual(fx_broker.path.name, "broker_forex_paper.json")
        self.assertEqual(main_broker.path.name, "broker_paper.json")

    def test_forex_sizing_uses_forex_budget_only(self):
        from blackbird.live.rulebook import RuleBook, RuleConfig
        from blackbird.models import Proposal, Side
        cfg = LiveConfig(symbol="EURUSD", balance=1000.0,
                         forex_balance=100.0, forex_enabled=True,
                         risk_per_trade=0.005, max_position_fraction=0.20,
                         forex_leverage=50.0)
        book = RuleBook(cfg, RuleConfig())
        prop = Proposal(scout="rulebook", side=Side.BUY, symbol="EURUSD",
                        entry=1.0870, stop=1.0845, target=1.0920,
                        rationale="test", confidence=0.5)
        qty_fx = book.size(prop, cfg.active_balance, 1.0)
        qty_main_scale = book.size(prop, cfg.balance, 1.0)
        self.assertAlmostEqual(qty_fx, 200.0, places=6)
        self.assertAlmostEqual(qty_main_scale, 2000.0, places=3)
        self.assertAlmostEqual(qty_main_scale / qty_fx, 10.0, places=3)

    def test_forex_broker_rejects_order_that_fits_main_but_not_forex(self):
        from blackbird.models import Order, Side
        tmp = Path(tempfile.mkdtemp())
        fx = LiveConfig(symbol="EURUSD", balance=1000.0,
                        forex_balance=100.0, forex_enabled=True, var_dir=tmp)
        broker = make_broker(fx, tmp / "broker_paper.json")
        # Margin ~217 USD: above the 100 USD Forex budget but below main 1000.
        order = Order(symbol="EURUSD", side=Side.BUY, quantity=10_000.0,
                      price=1.087, maker=True)
        with self.assertRaises(LiveError):
            broker.submit(order)
        self.assertAlmostEqual(broker.cash, 100.0)

    def test_forex_state_starts_and_stays_separate_from_main(self):
        from blackbird.live.state import Store
        tmp = Path(tempfile.mkdtemp())
        main_cfg = LiveConfig(symbol="BTCUSDT", balance=1000.0,
                              forex_balance=100.0, var_dir=tmp)
        fx_cfg = LiveConfig(symbol="EURUSD", balance=1000.0,
                            forex_balance=100.0, forex_enabled=True,
                            var_dir=tmp)
        main_store = Store(main_cfg)
        main_store.mark(1500.0)
        main_store.save()
        fx_store = Store(fx_cfg)
        self.assertAlmostEqual(main_store.state.equity, 1500.0)
        self.assertAlmostEqual(fx_store.state.equity, 100.0)
        self.assertAlmostEqual(fx_store.state.peak_equity, 100.0)
        # A Forex drawdown halt touches only the Forex ledger.
        fx_store.mark(50.0)
        fx_store.halt("forex_drawdown")
        fx_reloaded = Store(fx_cfg)
        main_reloaded = Store(main_cfg)
        self.assertTrue(fx_reloaded.state.halted)
        self.assertEqual(fx_reloaded.state.halt_reason, "forex_drawdown")
        self.assertFalse(main_reloaded.state.halted)
        self.assertEqual(main_reloaded.state.halt_reason, "")
        self.assertAlmostEqual(main_reloaded.state.equity, 1500.0)

    def test_forex_halt_spool_does_not_block_main_spool(self):
        from blackbird.live.spool import Spool
        tmp = Path(tempfile.mkdtemp())
        main_cfg = LiveConfig(symbol="BTCUSDT", balance=1000.0,
                              forex_balance=100.0, var_dir=tmp)
        fx_cfg = LiveConfig(symbol="EURUSD", balance=1000.0,
                            forex_balance=100.0, forex_enabled=True,
                            var_dir=tmp)
        main_spool = Spool(main_cfg)
        fx_spool = Spool(fx_cfg)
        self.assertEqual(main_spool.root.name, "spool")
        self.assertEqual(fx_spool.root.name, "spool_forex")
        fx_spool.set_halt("forex_budget_exhausted")
        self.assertEqual(fx_spool.halt_reason(), "forex_budget_exhausted")
        self.assertEqual(main_spool.halt_reason(), "")
        # A main-engine halt must not stop the Forex line either.
        fx_spool.clear_halt()
        main_spool.set_halt("main_drawdown")
        self.assertEqual(main_spool.halt_reason(), "main_drawdown")
        self.assertEqual(fx_spool.halt_reason(), "")


if __name__ == "__main__":
    unittest.main()
