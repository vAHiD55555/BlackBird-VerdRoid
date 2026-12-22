# -*- coding: utf-8 -*-
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from blackbird.live import feeds as feeds_mod
from blackbird.live.brokers import make_broker
from blackbird.live.brokers.forex_paper import ForexPaperBroker
from blackbird.live.brokers.paper import PaperBroker
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import AutoFeed
from blackbird.live.http import LiveError
from blackbird.live.instruments import infer_market, instrument_for, normalize_instruments, normalize_symbol
from blackbird.live.plugins import PluginRegistry, register_defaults
from blackbird.live.sessions import session_for_symbol


class TestInstruments(unittest.TestCase):
    def test_normalize_and_classify(self):
        self.assertEqual(normalize_symbol("btc/usdt"), "BTCUSDT")
        self.assertEqual(normalize_symbol("eur-usd"), "EURUSD")
        self.assertEqual(infer_market("BTCUSDT"), "crypto")
        self.assertEqual(infer_market("EURUSD"), "forex")
        self.assertEqual(infer_market("USDJPY"), "forex")
        self.assertEqual(instrument_for("EURUSD").broker_hint, "forex_paper")
        self.assertEqual(instrument_for("EURUSD").feed_hint, "biquote (live public bid/ask)")
        self.assertEqual(instrument_for("BTCUSDT").broker_hint, "paper")

    def test_normalize_list(self):
        self.assertEqual(normalize_instruments("ethusdt, BTCUSDT", "BTCUSDT"),
                         ["BTCUSDT", "ETHUSDT"])
        self.assertEqual(normalize_instruments(["EURUSD", "gbpusd"], "EURUSD"),
                         ["EURUSD", "GBPUSD"])
        self.assertEqual(normalize_instruments(None, "SOLUSDT"), ["SOLUSDT"])


class TestSessions(unittest.TestCase):
    def test_crypto_always_open(self):
        sat = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)  # شنبه
        st = session_for_symbol("BTCUSDT", sat)
        self.assertTrue(st["open"])
        self.assertEqual(st["market"], "crypto")

    def test_forex_weekend_rules(self):
        sat = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
        self.assertFalse(session_for_symbol("EURUSD", sat)["open"])
        sun_early = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
        self.assertFalse(session_for_symbol("EURUSD", sun_early)["open"])
        sun_late = datetime(2026, 12, 13, 22, 0, tzinfo=timezone.utc)
        self.assertTrue(session_for_symbol("EURUSD", sun_late)["open"])
        mon = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
        self.assertTrue(session_for_symbol("EURUSD", mon)["open"])
        fri_late = datetime(2026, 12, 11, 23, 0, tzinfo=timezone.utc)
        st = session_for_symbol("EURUSD", fri_late)
        self.assertFalse(st["open"])
        self.assertIsNotNone(st["next_open_utc"])


class TestFrankfurterFeed(unittest.TestCase):
    def test_ticker_parses_latest(self):
        feed = AutoFeed("frankfurter")
        with mock.patch.object(feeds_mod, "get_json",
                               return_value={"rates": {"USD": 1.087}}):
            self.assertAlmostEqual(feed.ticker("EURUSD"), 1.087)

    def test_candles_build_ohlc_from_daily(self):
        feed = AutoFeed("frankfurter")
        payload = {"rates": {"2026-12-07": {"USD": 1.08},
                             "2026-12-08": {"USD": 1.09},
                             "2026-12-09": {"USD": 1.085}}}
        with mock.patch.object(feeds_mod, "get_json", return_value=payload):
            cs = feed.candles("EURUSD", "5", 3)
        self.assertEqual(len(cs), 3)
        self.assertAlmostEqual(cs[0].open, cs[0].close)
        self.assertAlmostEqual(cs[1].open, cs[0].close)
        self.assertAlmostEqual(cs[1].high, max(cs[1].open, cs[1].close))
        self.assertEqual(cs[1].volume, 0.0)

    def test_unsupported_symbol_raises(self):
        feed = AutoFeed("frankfurter")
        with self.assertRaises(LiveError):
            feed.ticker("BTCUSDT")

    def test_autofeed_routes_forex_to_frankfurter(self):
        af = AutoFeed("frankfurter")
        af._frankfurter.ticker = lambda s: 1.25
        self.assertAlmostEqual(af.ticker("GBPUSD"), 1.25)
        self.assertEqual(af.active, "frankfurter")
        self.assertEqual(af.active_quality, "reference_real")


class TestBiquoteFeed(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc).timestamp()
        self.stamp = datetime.fromtimestamp(self.now, timezone.utc).isoformat().replace("+00:00", "Z")

    def test_ticker_parses_fresh_bid_ask_and_spread(self):
        feed = feeds_mod.BiquoteFeed(clock=lambda: self.now, retry_attempts=1)
        payload = {
            "symbol": "EURUSD", "bid": 1.06840, "ask": 1.06845,
            "mid": 1.068425, "timestamp": self.stamp,
            "quoteAgeSeconds": 1, "stale": False, "marketState": "open",
            "source": "ScoreCM.com",
        }
        with mock.patch.object(feeds_mod, "get_json", return_value=payload):
            price = feed.ticker("EURUSD")
        self.assertAlmostEqual(price, 1.068425)
        self.assertAlmostEqual(feed.last_quote["spread_bps"], (0.00005 / 1.068425) * 10000)
        self.assertEqual(feed.last_quote["source"], "ScoreCM.com")

    def test_ticker_rejects_stale_or_closed_quote(self):
        feed = feeds_mod.BiquoteFeed(clock=lambda: self.now, retry_attempts=1)
        stale = {
            "bid": 1.0, "ask": 1.0001, "mid": 1.00005,
            "timestamp": datetime.fromtimestamp(self.now - 61, timezone.utc).isoformat(),
            "quoteAgeSeconds": 61, "stale": True, "marketState": "open",
        }
        with mock.patch.object(feeds_mod, "get_json", return_value=stale):
            with self.assertRaises(LiveError):
                feed.ticker("EURUSD")
        stale["stale"] = False
        stale["quoteAgeSeconds"] = 1
        stale["timestamp"] = self.stamp
        stale["marketState"] = "closed"
        with mock.patch.object(feeds_mod, "get_json", return_value=stale):
            with self.assertRaises(LiveError):
                feed.ticker("EURUSD")

    def test_candles_keep_only_closed_non_backfilled_bars(self):
        feed = feeds_mod.BiquoteFeed(clock=lambda: self.now, retry_attempts=1)
        t1 = datetime.fromtimestamp(self.now - 600, timezone.utc).isoformat()
        t2 = datetime.fromtimestamp(self.now - 300, timezone.utc).isoformat()
        payload = {"bars": [
            {"openTime": self.stamp, "open": 1.0, "high": 1.1, "low": .9, "close": 1.05, "isOpen": True},
            {"openTime": t1, "open": 1.0, "high": 1.1, "low": .9, "close": 1.05, "backfilled": True},
            {"openTime": t1, "open": 1.0, "high": 1.1, "low": .9, "close": 1.05, "isOpen": False},
            {"openTime": t2, "open": 1.05, "high": 1.2, "low": 1.0, "close": 1.1, "isOpen": False},
        ]}
        with mock.patch.object(feeds_mod, "get_json", return_value=payload):
            rows = feed.candles("EURUSD", "5", 10)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1].volume, 0.0)
        self.assertAlmostEqual(rows[-1].close, 1.1)

    def test_auto_forex_uses_biquote_and_preserves_pip_precision(self):
        feed = AutoFeed("auto", interval="5", clock=lambda: self.now, retry_attempts=1)
        quote = {
            "symbol": "EURUSD", "bid": 1.06840, "ask": 1.06845,
            "mid": 1.068425, "timestamp": self.stamp, "quoteAgeSeconds": 1,
            "stale": False, "marketState": "open", "source": "ScoreCM.com",
        }
        t1 = datetime.fromtimestamp(self.now - 300, timezone.utc).isoformat()
        bars = {"bars": [
            {"openTime": t1, "open": 1.0680, "high": 1.0690, "low": 1.0670,
             "close": 1.0684, "isOpen": False}
        ]}
        def fake_get(url, timeout=6.0):
            return bars if "/ohlc?" in url else quote
        with mock.patch.object(feeds_mod, "get_json", side_effect=fake_get):
            snapshot = feed.market("EURUSD")
        self.assertEqual(feed.active, "biquote")
        self.assertEqual(feed.active_quality, "live_quote")
        self.assertAlmostEqual(snapshot.price, 1.068425, places=8)
        self.assertAlmostEqual(feed.last_quote["bid"], 1.06840)


class TestForexPaperBroker(unittest.TestCase):
    def test_eurusd_long_roundtrip(self):
        b = ForexPaperBroker(10_000.0, spread_bps=8.0, leverage=50.0)
        from blackbird.models import Order, Side
        order = Order(symbol="EURUSD", side=Side.BUY, quantity=100_000.0,
                      price=1.087, maker=True)
        b.submit(order)
        self.assertTrue(order.filled)
        self.assertLess(b.cash, 10_000.0)  # fee + half spread charged
        pnl = b.close(100_000.0, 1.097, "target")
        self.assertGreater(pnl, 800.0)
        self.assertEqual(b.qty, 0.0)
        self.assertAlmostEqual(b.equity(1.097), b.cash, places=6)

    def test_usdjpy_base_usd_accounting(self):
        b = ForexPaperBroker(10_000.0, spread_bps=8.0, leverage=50.0)
        from blackbird.models import Order, Side
        order = Order(symbol="USDJPY", side=Side.BUY, quantity=10_000.0,
                      price=155.0, maker=True)
        b.submit(order)
        self.assertTrue(order.filled)
        pnl = b.close(10_000.0, 156.55, "target")
        self.assertGreater(pnl, 50.0)

    def test_forex_commission_is_fixed_usd_per_lot(self):
        b = ForexPaperBroker(10_000.0, spread_bps=0.0, leverage=50.0,
                             commission_usd_per_lot=7.0)
        from blackbird.models import Order, Side
        order = Order(symbol="EURUSD", side=Side.BUY, quantity=100_000.0,
                      price=1.087, maker=True)
        b.submit(order)
        self.assertAlmostEqual(b.cash, 9_993.0)
        pnl = b.close(100_000.0, 1.087, "flat")
        self.assertAlmostEqual(pnl, -7.0)
        self.assertAlmostEqual(b.cash, 9_986.0)
        self.assertAlmostEqual(b.fees, 14.0)

    def test_partial_close_preserves_remaining_forex_position(self):
        b = ForexPaperBroker(10_000.0, spread_bps=8.0, leverage=50.0)
        from blackbird.models import Order, Side
        order = Order(symbol="EURUSD", side=Side.BUY, quantity=100_000.0,
                      price=1.087, maker=True)
        b.submit(order)
        first = b.close(40_000.0, 1.090, "partial")
        self.assertNotEqual(first, 0.0)
        self.assertAlmostEqual(b.qty, 60_000.0)
        self.assertEqual(b.position()["symbol"], "EURUSD")
        self.assertAlmostEqual(b.position()["entry"], 1.087)
        second = b.close(60_000.0, 1.091, "final")
        self.assertNotEqual(second, 0.0)
        self.assertEqual(b.qty, 0.0)
        self.assertIsNone(b.position())

    def test_cross_pair_is_placeholder(self):
        b = ForexPaperBroker(10_000.0)
        from blackbird.models import Order, Side
        order = Order(symbol="EURGBP", side=Side.BUY, quantity=10_000.0,
                      price=0.85, maker=True)
        with self.assertRaises(LiveError):
            b.submit(order)

    def test_lots_helpers(self):
        self.assertEqual(ForexPaperBroker.lots_to_units(1.0), 100_000.0)
        self.assertAlmostEqual(ForexPaperBroker.units_to_lots(100_000.0), 1.0)


class TestBrokerRoutingAndConfig(unittest.TestCase):
    def test_make_broker_by_market(self):
        fx = LiveConfig(symbol="EURUSD", broker="paper")
        self.assertIsInstance(make_broker(fx, None), ForexPaperBroker)
        cx = LiveConfig(symbol="BTCUSDT", broker="paper")
        self.assertIsInstance(make_broker(cx, None), PaperBroker)

    def test_forex_live_crypto_broker_refused(self):
        cfg = LiveConfig(symbol="EURUSD", broker="bybit", mode="live",
                         api_key="k", api_secret="s")
        with self.assertRaises(LiveError):
            make_broker(cfg, None)
        self.assertTrue(any("فارکس" in e for e in cfg.validate()))

    def test_config_symbol_normalization(self):
        cfg = LiveConfig(symbol="eur/usd")
        self.assertEqual(cfg.symbol, "EURUSD")
        self.assertEqual(cfg.market, "forex")
        self.assertEqual(cfg.symbols[0], "EURUSD")

    def test_config_env_symbols(self):
        tmp = Path(tempfile.mkdtemp()) / "missing.json"
        env = {"BLACKBIRD_SYMBOLS": "ETHUSDT,EURUSD"}
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = LiveConfig.from_env(tmp)
        self.assertEqual(cfg.symbol, "ETHUSDT")
        self.assertEqual(cfg.symbols, ["ETHUSDT", "EURUSD"])
        self.assertEqual(cfg.market, "crypto")


class TestPluginSlot(unittest.TestCase):
    def test_forex_plugin_registered_only_for_forex(self):
        reg = PluginRegistry(LiveConfig(symbol="EURUSD"))
        register_defaults(reg)
        names = {p.manifest.name for p in reg.plugins}
        self.assertIn("vol-brake", names)
        self.assertIn("forex-feed", names)
        reg2 = PluginRegistry(LiveConfig(symbol="BTCUSDT"))
        register_defaults(reg2)
        names2 = {p.manifest.name for p in reg2.plugins}
        self.assertIn("vol-brake", names2)
        self.assertNotIn("forex-feed", names2)

    def test_dropin_autodiscovery(self):
        import blackbird.live.plugins as plugins_pkg
        folder = Path(plugins_pkg.__file__).resolve().parent / "dropins"
        probe = folder / "zz_probe_plugin.py"
        probe.write_text(
            "from blackbird.live.plugins import PluginBase, PluginManifest\n"
            "class DropinProbe(PluginBase):\n"
            "    manifest = PluginManifest(name='dropin-probe', priority=90)\n"
            "    def risk_overlay(self, symbol, price):\n"
            "        return 0.8\n",
            encoding="utf-8")
        try:
            reg = PluginRegistry(LiveConfig(symbol="BTCUSDT"))
            register_defaults(reg)
            names = {p.manifest.name for p in reg.plugins}
            self.assertIn("dropin-probe", names)
        finally:
            probe.unlink(missing_ok=True)
            cache = folder / "__pycache__"
            for p in cache.glob("zz_probe_plugin*"):
                p.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()