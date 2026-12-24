"""Tests for multi-position paper engine (max 3, one position per symbol)."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from blackbird.cores import core_alpha
from blackbird.live import trader_api
from blackbird.live.brokers.paper import PaperBroker
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import Candle
from blackbird.live.http import LiveError
from blackbird.live.state import Store, max_positions
from blackbird.live.tracker import Tracker
from blackbird.models import Order, Side


class MultiPositionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.var = Path(self.tmp.name) / "var"
        self.var.mkdir(parents=True, exist_ok=True)
        self.cfg = LiveConfig(mode="paper", symbol="BTCUSDT", balance=10_000.0,
                              var_dir=self.var, broker="paper",
                              feed="synthetic", klines=140, poll=0.01,
                              respect_market_session=False,
                              plugins_enabled=False, cooldown_sec=0.0)
        self.cfg.symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT"]
        self.cfg.ensure_dirs()

    def test_max_positions_env_default_and_override(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BLACKBIRD_MAX_POSITIONS", None)
            self.assertEqual(max_positions(), 3)
        with mock.patch.dict(os.environ, {"BLACKBIRD_MAX_POSITIONS": "2"}):
            self.assertEqual(max_positions(), 2)

    def test_legacy_single_position_files_load_and_save(self):
        (self.var / "live_state.json").write_text(json.dumps({
            "equity": 1000.0, "day": time.strftime("%Y-%m-%d", time.gmtime()),
            "start_of_day_equity": 1000.0, "peak_equity": 1000.0,
            "trades_today": 1, "last_trade_ts": 0.0, "halted": False,
            "halt_reason": "", "cycles": 0, "closed": [],
            "open": {"id": "t1", "symbol": "BTCUSDT", "side": "BUY",
                     "qty": 0.01, "entry": 100.0, "stop": 95.0,
                     "target": 110.0, "opened": 1000.0, "bars": 0},
        }), encoding="utf-8")
        (self.var / "broker_paper.json").write_text(json.dumps({
            "cash": 900.0, "qty": 0.01, "entry": 100.0, "opened": 1000.0,
            "fees": 0.0, "realized_pnl": 0.0, "trades": 0, "wins": 0,
            "initial_balance": 1000.0,
        }), encoding="utf-8")
        store = Store(self.cfg)
        self.assertIsNotNone(store._open)
        self.assertEqual(store._open["symbol"], "BTCUSDT")
        self.assertEqual(store.get_open("BTCUSDT")["qty"], 0.01)
        broker = PaperBroker(1000.0, path=self.var / "broker_paper.json")
        self.assertAlmostEqual(broker.qty, 0.01)
        self.assertAlmostEqual(broker.entry, 100.0)
        self.assertIsNotNone(broker.position("BTCUSDT"))
        store.save()
        saved = json.loads((self.var / "live_state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["open"]["symbol"], "BTCUSDT")

    def test_broker_multi_submit_duplicate_and_close_reopen(self):
        broker = PaperBroker(10_000.0, path=self.var / "broker_paper.json")
        oa = Order(symbol="BTCUSDT", side=Side.BUY, quantity=0.01, price=100.0)
        ob = Order(symbol="ETHUSDT", side=Side.SELL, quantity=2.0, price=200.0)
        broker.submit(oa)
        broker.submit(ob)
        self.assertEqual(set(broker.open_positions()), {"BTCUSDT", "ETHUSDT"})
        with self.assertRaises(LiveError):
            broker.submit(Order(symbol="BTCUSDT", side=Side.BUY,
                                quantity=0.01, price=100.0))
        self.assertEqual(len(broker.open_positions()), 2)
        pnl = broker.close(2.0, 190.0, "close", symbol="ETHUSDT")
        self.assertGreater(pnl, 0)
        self.assertEqual(set(broker.open_positions()), {"BTCUSDT"})
        self.assertAlmostEqual(broker.position("BTCUSDT")["qty"], 0.01)
        broker.submit(Order(symbol="ETHUSDT", side=Side.SELL,
                            quantity=2.0, price=195.0))
        self.assertEqual(set(broker.open_positions()), {"BTCUSDT", "ETHUSDT"})
        # restart persistence retains both positions
        reloaded = PaperBroker(10_000.0, path=self.var / "broker_paper.json")
        self.assertEqual(set(reloaded.open_positions()), {"BTCUSDT", "ETHUSDT"})

    def test_store_multi_persists_and_legacy_reader_still_works(self):
        store = Store(self.cfg)
        store.set_open({"id": "a", "symbol": "BTCUSDT", "side": "BUY",
                        "qty": 1.0, "entry": 100.0, "stop": 90.0,
                        "target": 120.0, "opened": 1.0, "bars": 0})
        store.set_open({"id": "b", "symbol": "ETHUSDT", "side": "SELL",
                        "qty": 2.0, "entry": 200.0, "stop": 210.0,
                        "target": 180.0, "opened": 2.0, "bars": 0})
        store.save()
        saved = json.loads((self.var / "live_state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["open"]["BTCUSDT"]["symbol"], "BTCUSDT")
        self.assertEqual(saved["open"]["ETHUSDT"]["symbol"], "ETHUSDT")
        self.assertEqual(len(saved["open_positions"]), 2)
        reloaded = Store(self.cfg)
        self.assertEqual(set(reloaded.open_positions()), {"BTCUSDT", "ETHUSDT"})
        self.assertEqual(len(reloaded.snapshot()["open_positions"]), 2)
        reloaded.remove_open("BTCUSDT")
        self.assertEqual(set(reloaded.open_positions()), {"ETHUSDT"})
        reloaded.remove_open("ETHUSDT")
        self.assertIsNone(reloaded._open)

    def test_tracker_closes_each_position_on_its_own_candle(self):
        store = Store(self.cfg)
        broker = PaperBroker(10_000.0, path=self.var / "broker_paper.json")
        tracker = Tracker(self.cfg, store, broker, max_hold_bars=12)
        now = time.time()
        for symbol, side, qty, entry, stop, target in (
            ("BTCUSDT", Side.BUY, 0.01, 100.0, 90.0, 120.0),
            ("ETHUSDT", Side.BUY, 2.0, 200.0, 180.0, 240.0),
        ):
            order = broker.submit(Order(symbol=symbol, side=side,
                                        quantity=qty, price=entry))
            proposal = SimpleNamespace(symbol=symbol, side=side, stop=stop,
                                       target=target, entry=entry, scout="test")
            tracker.register(proposal, order, f"t-{symbol}")
        self.assertEqual(set(store.open_positions()), {"BTCUSDT", "ETHUSDT"})
        eth_candle = Candle(ts=now + 60, open=200, high=245, low=199,
                            close=240, volume=1.0)
        closed = tracker.check(eth_candle, 240.0, symbol="ETHUSDT")
        self.assertIsNotNone(closed)
        self.assertEqual(closed.symbol, "ETHUSDT")
        self.assertEqual(closed.reason, "target")
        self.assertEqual(set(store.open_positions()), {"BTCUSDT"})
        self.assertEqual(set(broker.open_positions()), {"BTCUSDT"})

    def test_core_alpha_rejects_duplicate_and_max_positions(self):
        cfg = LiveConfig(mode="paper", symbol="DOGEUSDT", balance=10_000.0,
                         var_dir=Path(self.tmp.name) / "var2", broker="paper",
                         feed="synthetic", klines=140, poll=0.01,
                         respect_market_session=False, plugins_enabled=False)
        cfg.symbols = ["DOGEUSDT", "BTCUSDT", "ETHUSDT", "SOLUSDT"]
        cfg.ensure_dirs()
        alpha = core_alpha.CoreAlpha(cfg)
        now = time.time()

        def candle(price):
            return Candle(ts=now + 60, open=price, high=price * 1.001,
                          low=price * 0.999, close=price, volume=1.0)

        class Feed:
            active = "mock"
            prices = {"BTCUSDT": 100.0, "ETHUSDT": 200.0,
                      "SOLUSDT": 50.0, "DOGEUSDT": 0.2}

            def market(self, symbol, *a, **k):
                p = self.prices[symbol]
                return SimpleNamespace(symbol=symbol, price=p, vwap=p,
                                       trend="up", timestamp=now)

            def candles(self, symbol, interval, limit):
                return [candle(self.prices[symbol])]

            def ticker(self, symbol):
                return self.prices[symbol]

        alpha.feed = Feed()
        alpha.rules = None
        for sym, px in (("BTCUSDT", 100.0), ("ETHUSDT", 200.0),
                        ("SOLUSDT", 50.0)):
            alpha.store.set_open({
                "id": f"t-{sym}", "symbol": sym, "side": "BUY",
                "qty": 1.0, "entry": px, "stop": px * 0.5,
                "target": px * 2.0, "opened": now, "bars": 0,
                "last_bar_ts": 0,
            })
        self.assertIsNone(alpha.prepare())
        self.assertEqual(alpha._last_rejection, "max_positions_reached")

        alpha.store.remove_open("SOLUSDT")
        alpha.store.set_open({
            "id": "t-DOGE", "symbol": "DOGEUSDT", "side": "BUY",
            "qty": 1.0, "entry": 0.2, "stop": 0.1,
            "target": 0.4, "opened": now, "bars": 0, "last_bar_ts": 0,
        })
        self.assertIsNone(alpha.prepare())
        self.assertEqual(alpha._last_rejection, "position_open")
        self.assertIn("open_positions", alpha.snapshot())

    def test_trader_api_multi_open_max_duplicate_and_close(self):
        self.cfg.symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT"]
        now = time.time()
        (self.var / "engine_status.json").write_text(json.dumps({
            "at": "test", "seconds": 0, "executed": False, "error": "",
            "snapshot": {
                "ts": now, "price": 100_000.0, "symbol": "BTCUSDT",
                "stale_seconds": 180, "mode": "paper",
                "kill_switch": False, "feed_stale": False,
            },
        }), encoding="utf-8")

        class FakeFeed:
            def __init__(self):
                self.prices = {"ETHUSDT": 3000.0, "SOLUSDT": 150.0,
                               "DOGEUSDT": 0.2, "BTCUSDT": 100_000.0}
                self.last_tick_at = time.time()

            def ticker(self, symbol):
                self.last_tick_at = time.time()
                return float(self.prices[symbol])

            def status_snapshot(self):
                return {
                    "source": "bybit", "quality": "real", "stale": False,
                    "stale_after_sec": 180.0, "last_tick_age_sec": 0.0,
                    "last_tick_at": self.last_tick_at,
                }

        def body(symbol, side="buy", size=0.01, stop=99_000.0,
                 target=103_000.0, action="open", key=None):
            return {
                "idempotency_key": key or uuid.uuid4().hex,
                "paper_only": True, "action": action, "side": side,
                "symbol": symbol, "size": size, "entry": None,
                "stop": stop, "target": target, "technique_id": "T01",
                "strategy_id": "", "reason": "multi test",
            }

        feed = FakeFeed()
        with mock.patch.object(trader_api, "_build_feed", return_value=feed):
            btc = trader_api.submit_intent(self.cfg, body(
                "BTCUSDT", size=0.01, stop=99_000.0, target=103_000.0))
            self.assertTrue(btc["accepted"], btc)
            eth = trader_api.submit_intent(self.cfg, body(
                "ETHUSDT", size=0.4, stop=2900.0, target=3200.0))
            self.assertTrue(eth["accepted"], eth)
            sol = trader_api.submit_intent(self.cfg, body(
                "SOLUSDT", size=4.0, stop=140.0, target=170.0))
            self.assertTrue(sol["accepted"], sol)
            dup = trader_api.submit_intent(self.cfg, body(
                "BTCUSDT", size=0.01, stop=99_000.0, target=103_000.0))
            self.assertFalse(dup["accepted"])
            self.assertEqual(dup["code"], "POSITION_EXISTS")
            over = trader_api.submit_intent(self.cfg, body(
                "DOGEUSDT", size=5000.0, stop=0.195, target=0.22))
            self.assertFalse(over["accepted"])
            self.assertEqual(over["code"], "MAX_POSITIONS")
            self.assertIn("max_positions_reached", over["reason"])
            payload = trader_api.positions_payload(self.cfg)
            self.assertEqual({p["symbol"] for p in payload["positions"]},
                             {"BTCUSDT", "ETHUSDT", "SOLUSDT"})
            close_body = body(
                "ETHUSDT", side="sell", size=0.4, stop=None, target=None,
                action="close")
            close_body["technique_id"] = "CLOSE"
            closed = trader_api.submit_intent(self.cfg, close_body)
            self.assertTrue(closed["accepted"], closed)
            payload = trader_api.positions_payload(self.cfg)
            self.assertEqual({p["symbol"] for p in payload["positions"]},
                             {"BTCUSDT", "SOLUSDT"})


if __name__ == "__main__":
    unittest.main()
