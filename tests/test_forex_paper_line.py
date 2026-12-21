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


if __name__ == "__main__":
    unittest.main()
