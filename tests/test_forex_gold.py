# -*- coding: utf-8 -*-
"""Tests for XAUUSD and the free keyless gold spot feed path."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from blackbird.live import feeds as feeds_mod
from blackbird.live.brokers.forex_paper import ForexPaperBroker
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import AutoFeed, GoldSpotFeed
from blackbird.live.forex_dashboard import build_forex_overview
from blackbird.live.http import LiveError
from blackbird.live.instruments import (
    infer_market, instrument_for, is_forex_symbol, is_metal_symbol,
)
from blackbird.live.journal import DiskJournal
from blackbird.models import Order, Side

import bb_forex_engine as engine

FIXED = datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc).timestamp()


def _fake_get_json(url, timeout=None):
    if "api.gold-api.com/price/XAU" in url:
        return {
            "name": "Gold", "price": 3590.7, "symbol": "XAU",
            "updatedAt": "2026-12-22T10:00:00Z", "currency": "USD",
        }
    if "xaus.com/api/v1/spot" in url:
        return {"spot_usd_oz": 3591.2}
    if "xaus.com/api/v1/history" in url:
        return {"points": [
            {"d": "2026-12-19", "c": 3580.0, "h": 3590.0, "l": 3570.0},
            {"d": "2026-12-20", "c": 3590.0, "h": 3600.0, "l": 3585.0},
        ]}
    if "frankfurter" in url:
        return {"rates": {"USD": 1.087}}
    raise LiveError(f"unexpected URL: {url}")


class GoldInstrumentTests(unittest.TestCase):
    def test_xauusd_is_metal_and_forex_with_gold_feed_hint(self):
        self.assertTrue(is_metal_symbol("xau/usd"))
        self.assertTrue(is_forex_symbol("XAUUSD"))
        self.assertEqual(infer_market("XAUUSD"), "forex")
        inst = instrument_for("XAUUSD")
        self.assertEqual(inst.market, "forex")
        self.assertEqual(inst.broker_hint, "forex_paper")
        self.assertIn("gate-xaut", inst.feed_hint)
        self.assertIn("GC=F", inst.feed_hint)
        self.assertEqual(inst.data_quality, "live_quote")
        self.assertEqual(instrument_for("EURUSD").data_quality, "live_quote")
        self.assertEqual(instrument_for("EURUSD").feed_hint, "yahoo")


class GoldFeedTests(unittest.TestCase):
    def test_autofeed_routes_gold_to_gold_feed_and_fx_to_frankfurter(self):
        af = AutoFeed("frankfurter", clock=lambda: FIXED)
        with mock.patch.object(feeds_mod, "get_json", side_effect=_fake_get_json):
            self.assertAlmostEqual(af.ticker("XAUUSD"), 3590.7)
            self.assertEqual(af.active, "gold-api")
            self.assertEqual(af.active_quality, "live_quote")
            self.assertEqual(af.last_quote["symbol"], "XAUUSD")
            self.assertEqual(af.last_quote["quality"], "live_quote")
            self.assertEqual(af.last_quote["source"], "gold-api")
            # Currency path stays on Frankfurter, separate from gold.
            self.assertAlmostEqual(af.ticker("EURUSD"), 1.087)
            self.assertEqual(af.active, "frankfurter")
            self.assertEqual(af.active_quality, "reference_real")

    def test_gold_feed_falls_back_to_xaus_when_primary_fails(self):
        def flaky(url, timeout=None):
            if "api.gold-api.com" in url:
                raise LiveError("blocked")
            return _fake_get_json(url, timeout=timeout)

        af = AutoFeed("frankfurter", clock=lambda: FIXED)
        with mock.patch.object(feeds_mod, "get_json", side_effect=flaky):
            self.assertAlmostEqual(af.ticker("XAUUSD"), 3591.2)
        self.assertEqual(af.active, "xaus")
        self.assertEqual(af.active_quality, "live_quote")
        self.assertEqual(af.last_quote["source"], "xaus")

    def test_gold_candles_build_ohlc_from_xaus_history(self):
        feed = GoldSpotFeed(clock=lambda: FIXED)
        with mock.patch.object(feeds_mod, "get_json", side_effect=_fake_get_json):
            candles = feed.candles("XAUUSD", "60", 2)
        self.assertEqual(len(candles), 2)
        self.assertAlmostEqual(candles[0].open, 3580.0)
        self.assertAlmostEqual(candles[0].close, 3580.0)
        self.assertAlmostEqual(candles[0].high, 3590.0)
        self.assertAlmostEqual(candles[0].low, 3570.0)
        self.assertAlmostEqual(candles[1].open, 3580.0)
        self.assertAlmostEqual(candles[1].close, 3590.0)
        self.assertEqual(candles[1].volume, 0.0)

    def test_gold_candles_fall_back_to_single_honest_spot_bar(self):
        def no_history(url, timeout=None):
            if "history" in url:
                raise LiveError("history blocked")
            return _fake_get_json(url, timeout=timeout)

        feed = GoldSpotFeed(clock=lambda: FIXED)
        with mock.patch.object(feeds_mod, "get_json", side_effect=no_history):
            candles = feed.candles("XAUUSD", "60", 20)
        self.assertEqual(len(candles), 1)
        self.assertAlmostEqual(candles[0].close, 3590.7)
        self.assertAlmostEqual(candles[0].open, 3590.7)

    def test_gold_feed_rejects_non_metal_symbol(self):
        feed = GoldSpotFeed()
        with self.assertRaises(LiveError):
            feed.ticker("EURUSD")


class GoldQuoteAndDashboardTests(unittest.TestCase):
    def test_xauusd_fx_quote_is_live_quote_and_dashboard_shows_it(self):
        tmp = Path(tempfile.mkdtemp())
        cfg = engine.forex_cfg(LiveConfig(
            symbol="BTCUSDT", balance=1000.0, forex_balance=100.0,
            forex_enabled=True, var_dir=tmp))
        cfg.ensure_dirs()
        journal = DiskJournal(cfg, "alpha")
        feed = AutoFeed("frankfurter", clock=lambda: FIXED)
        with mock.patch.object(feeds_mod, "get_json", side_effect=_fake_get_json):
            out = engine.append_fx_quotes(cfg, feed, journal, ["XAUUSD"],
                                          now=FIXED)
        self.assertEqual(out["errors"], [])
        self.assertEqual(len(out["quotes"]), 1)
        payload = out["quotes"][0]
        self.assertEqual(payload["symbol"], "XAUUSD")
        self.assertEqual(payload["source"], "gold-api")
        self.assertEqual(payload["quality"], "live_quote")
        self.assertAlmostEqual(payload["mid"], 3590.7)
        self.assertIsNone(payload["bid"])
        self.assertIsNone(payload["ask"])
        self.assertIsNone(payload["spread_bps"])
        self.assertEqual(payload["timestamp"], "2026-12-22T10:00:00Z")
        self.assertTrue(payload["paper_only"])

        with mock.patch.dict(os.environ, {
                "BLACKBIRD_FOREX_ENABLED": "1",
                "BLACKBIRD_FOREX_BALANCE": "100"}, clear=False):
            overview = build_forex_overview(cfg=cfg, now=FIXED)
        self.assertIn("XAUUSD", overview["symbols"])
        self.assertIsNone(overview["waiting_reason"])
        self.assertEqual(overview["last_quote"]["symbol"], "XAUUSD")
        self.assertEqual(overview["last_quote"]["quality"], "live_quote")
        self.assertTrue(overview["quotes"])
        self.assertEqual(overview["quotes"][-1]["symbol"], "XAUUSD")
        self.assertEqual(overview["quotes"][-1]["source"], "gold-api")
        self.assertEqual(overview["quotes"][-1]["quality"], "live_quote")
        # Only the separate Forex files were written.
        self.assertFalse((tmp / "live_state.json").exists())
        self.assertFalse((tmp / "broker_paper.json").exists())

    def test_gold_quote_journal_record_is_valid_jsonl(self):
        tmp = Path(tempfile.mkdtemp())
        cfg = engine.forex_cfg(LiveConfig(
            symbol="BTCUSDT", balance=1000.0, forex_balance=100.0,
            forex_enabled=True, var_dir=tmp))
        cfg.ensure_dirs()
        journal = DiskJournal(cfg, "alpha")
        feed = AutoFeed("frankfurter", clock=lambda: FIXED)
        with mock.patch.object(feeds_mod, "get_json", side_effect=_fake_get_json):
            engine.append_fx_quotes(cfg, feed, journal, ["XAUUSD"], now=FIXED)
        rows = [json.loads(x) for x in journal.path.read_text(
            encoding="utf-8").splitlines() if x.strip()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "fx_quote")
        saved = json.loads(rows[0]["payload"])
        self.assertEqual(saved["symbol"], "XAUUSD")
        self.assertEqual(saved["quality"], "live_quote")


class GoldPaperBrokerTests(unittest.TestCase):
    def test_xauusd_paper_roundtrip_usd_quoted(self):
        broker = ForexPaperBroker(100.0, spread_bps=8.0, leverage=50.0)
        order = Order(symbol="XAUUSD", side=Side.BUY, quantity=0.5,
                      price=3590.0, maker=True)
        broker.submit(order)
        self.assertTrue(order.filled)
        self.assertLess(broker.cash, 100.0)
        pnl = broker.close(0.5, 3610.0, "target")
        self.assertGreater(pnl, 0.0)
        self.assertEqual(broker.qty, 0.0)


if __name__ == "__main__":
    unittest.main()
