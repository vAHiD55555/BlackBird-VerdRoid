"""Regression tests for the BotKeep trading fix (paper engine)."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from blackbird.cores import core_alpha
from blackbird.live.brokers.paper import PaperBroker
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import AutoFeed, Candle, OkxFeed
from blackbird.live.http import LiveError
from blackbird.live.state import ClosedTrade, LiveState, Store
from blackbird.live.tracker import Tracker
from blackbird.models import Order, Side
from scripts.reset_paper_state import reset


class _Prop:
    def __init__(self, entry=100.0, stop=95.0, target=110.0, side=Side.BUY,
                 symbol="BTCUSDT"):
        self.entry = entry
        self.stop = stop
        self.target = target
        self.side = side
        self.symbol = symbol


def _okx_payload(times, price=48000.0):
    return {"code": "0", "data": [
        [str(int(t * 1000)), str(price), str(price + 10), str(price - 10),
         str(price + 5), "12.5", "0", "0", "1"] for t in reversed(times)
    ]}


class TestPaperBrokerFees(unittest.TestCase):
    def test_round_trip_records_fees_both_sides_and_net_pnl(self):
        with tempfile.TemporaryDirectory() as tmp:
            broker = PaperBroker(1000.0, path=Path(tmp) / "broker_paper.json")
            order = broker.submit(Order(symbol="BTCUSDT", side=Side.BUY,
                                        quantity=0.01, price=48000.0, maker=True))
            self.assertTrue(order.filled)
            entry_fee = broker.fees
            notional = 0.01 * 48000.0
            self.assertAlmostEqual(entry_fee, notional * 0.0011, places=6)
            self.assertGreater(entry_fee, 0.0)
            pnl = broker.close(0.01, 49000.0, "target")
            round_trip_fee = broker.last_trade_fee
            self.assertGreaterEqual(round_trip_fee / notional, 0.0022 - 1e-9)
            expected = notional * 0.0011 + 0.01 * 49000.0 * 0.0011
            self.assertAlmostEqual(round_trip_fee, expected, places=4)
            gross = (49000.0 - 48000.0) * 0.01
            self.assertAlmostEqual(pnl, gross - round_trip_fee, places=6)
            broker.record_trade(pnl)
            self.assertAlmostEqual(broker.cash, 1000.0 + pnl, places=6)
            self.assertAlmostEqual(broker.fees, round_trip_fee, places=6)
            self.assertEqual(broker.last_close_fee > 0, True)
            saved = json.loads((Path(tmp) / "broker_paper.json").read_text())
            self.assertAlmostEqual(saved["fees"], round_trip_fee, places=6)
            self.assertGreaterEqual(saved["fees"] / notional, 0.0022 - 1e-9)

    def test_short_pnl_is_net_of_both_fees(self):
        broker = PaperBroker(1000.0)
        broker.submit(Order(symbol="BTCUSDT", side=Side.SELL,
                            quantity=0.01, price=48000.0, maker=True))
        pnl = broker.close(0.01, 47000.0, "target")
        gross = (48000.0 - 47000.0) * 0.01
        self.assertAlmostEqual(pnl, gross - 0.01 * 48000.0 * 0.0022, places=4)


class TestTrackerCloseOnce(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.var = Path(self.tmp.name)
        self.cfg = LiveConfig(var_dir=self.var, balance=1000.0, interval="5")
        self.cfg.ensure_dirs()
        self.store = Store(self.cfg)
        self.broker = PaperBroker(1000.0, path=self.var / "broker_paper.json")
        self.tracker = Tracker(self.cfg, self.store, self.broker, max_hold_bars=12)

    def tearDown(self):
        self.tmp.cleanup()

    def test_register_rejects_stop_equal_entry(self):
        self.broker.submit(Order(symbol="BTCUSDT", side=Side.BUY,
                                 quantity=0.01, price=100.0))
        with self.assertRaises(ValueError):
            self.tracker.register(_Prop(entry=100.0, stop=100.0),
                                  Order(symbol="BTCUSDT", side=Side.BUY,
                                        quantity=0.01, price=100.0), "t-bad")

    def test_close_happens_exactly_once_with_fee_and_clears_open(self):
        order = self.broker.submit(Order(symbol="BTCUSDT", side=Side.BUY,
                                         quantity=0.01, price=100.0, maker=True))
        self.tracker.register(_Prop(entry=100.0, stop=95.0, target=110.0),
                              order, "pos-1")
        self.store.save()
        bar = Candle(ts=time.time() + 60, open=100, high=111, low=99,
                     close=110, volume=1)
        trade = self.tracker.check(bar, 110.0)
        self.assertIsNotNone(trade)
        self.assertEqual(trade.id, "pos-1")
        self.assertGreater(trade.fee, 0.0)
        # Repeated checks on the same state must not create another record.
        for _ in range(10):
            self.assertIsNone(self.tracker.check(bar, 110.0))
        lines = [x for x in (self.var / "trades.jsonl").read_text().splitlines() if x.strip()]
        self.assertEqual(len(lines), 1)
        live = json.loads((self.var / "live_state.json").read_text())
        self.assertIsNone(live["open"])
        self.assertEqual(len(live["closed"]), 1)

    def test_duplicate_add_closed_is_idempotent(self):
        t = ClosedTrade(id="same", symbol="BTCUSDT", side="BUY", qty=1.0,
                        entry=100.0, exit=110.0, stop=95.0, target=110.0,
                        opened=1.0, closed=2.0, r_multiple=1.0, pnl=9.8,
                        fee=0.22, reason="target")
        self.assertTrue(self.store.add_closed(t))
        self.assertFalse(self.store.add_closed(t))
        lines = [x for x in (self.var / "trades.jsonl").read_text().splitlines() if x.strip()]
        self.assertEqual(len(lines), 1)

    def test_trailing_stop_never_equals_entry(self):
        order = self.broker.submit(Order(symbol="BTCUSDT", side=Side.BUY,
                                         quantity=0.01, price=100.0))
        self.tracker.register(_Prop(entry=100.0, stop=95.0, target=120.0),
                              order, "pos-trail")
        pos = self.store._open
        pos["risk_unit"] = 5.0
        pos["risk"] = 5.0 * 0.01
        new_stop = self.tracker._update_stop(pos, 106.0, 0.0)
        self.assertIsNotNone(new_stop)
        self.assertNotAlmostEqual(new_stop, 100.0, places=9)
        self.assertGreater(new_stop, 100.0)


class TestEquityAndHalt(unittest.TestCase):
    def test_peak_updates_on_new_high_and_drawdown_formula(self):
        st = LiveState(equity=1000.0, day="2026-12-29",
                       start_of_day_equity=1000.0, peak_equity=900.0)
        st.equity = 1200.0
        st.peak_equity = max(st.peak_equity, st.equity)
        self.assertEqual(st.peak_equity, 1200.0)
        self.assertAlmostEqual(st.total_drawdown(), 1200.0 / 1200.0 - 1.0)
        st.equity = 1080.0
        self.assertAlmostEqual(st.total_drawdown(), 1080.0 / 1200.0 - 1.0)
        self.assertAlmostEqual(st.drawdown_loss(), 0.10)

    def test_store_load_repairs_stale_peak_below_equity(self):
        with tempfile.TemporaryDirectory() as tmp:
            var = Path(tmp)
            var.mkdir(exist_ok=True)
            (var / "live_state.json").write_text(json.dumps({
                "equity": 1200.9255, "peak_equity": 1008.994,
                "start_of_day_equity": 1000.0, "day": "2026-12-29",
                "closed": [], "open": None,
            }))
            cfg = LiveConfig(var_dir=var, balance=1000.0)
            cfg.ensure_dirs()
            store = Store(cfg)
            self.assertAlmostEqual(store.state.peak_equity, 1200.9255)
            self.assertAlmostEqual(store.state.total_drawdown(), 0.0)

    def test_real_daily_loss_halts_and_is_honoured(self):
        with tempfile.TemporaryDirectory() as tmp:
            var = Path(tmp)
            cfg = LiveConfig(var_dir=var, balance=1000.0, feed="synthetic",
                             klines=140, respect_market_session=False,
                             plugins_enabled=False)
            cfg.ensure_dirs()
            store = Store(cfg)
            store.state.start_of_day_equity = 1000.0
            store.state.equity = 950.0
            store.state.peak_equity = 1000.0
            store.save()
            alpha = core_alpha.CoreAlpha(cfg)
            alpha.broker.cash = 950.0
            alpha.broker._save()
            self.assertIsNotNone(alpha._guard(950.0))
            self.assertTrue(alpha.spool.halt_reason().startswith("daily_loss="))
            self.assertTrue(alpha.store.state.halted)
            self.assertEqual(alpha.prepare(), None)
            self.assertEqual(alpha._last_rejection, "halted")

    def test_stale_numeric_halt_is_cleared_when_numbers_are_healthy(self):
        with tempfile.TemporaryDirectory() as tmp:
            var = Path(tmp)
            cfg = LiveConfig(var_dir=var, balance=1000.0, feed="synthetic",
                             klines=140, respect_market_session=False,
                             plugins_enabled=False)
            cfg.ensure_dirs()
            alpha = core_alpha.CoreAlpha(cfg)
            alpha.spool.set_halt("daily_loss=20.71%")
            self.assertTrue((var / "spool" / "HALT").exists())
            # Healthy numbers: prepare clears the stale numeric HALT.
            prep = alpha.prepare()
            self.assertFalse((var / "spool" / "HALT").exists())
            self.assertNotEqual(alpha._last_rejection, "spool_halt")


class TestFeedFallback(unittest.TestCase):
    def test_okx_falls_back_to_api_host(self):
        seen = []

        def fake_get_json(url, **kwargs):
            seen.append(url)
            if "www.okx.com" in url:
                raise LiveError("HTTP 403 blocked", status=403)
            return _okx_payload([time.time() - 600, time.time() - 300])

        with patch("blackbird.live.feeds.get_json", side_effect=fake_get_json):
            rows = OkxFeed(retry_delay=0, retry_attempts=1,
                           max_age_sec=10_000).candles("BTCUSDT", "5", 2)
        self.assertEqual(len(rows), 2)
        self.assertTrue(any("api.okx.com" in u for u in seen))

    def test_auto_chain_uses_okx_after_bybit_403_for_all_symbols(self):
        now = time.time()
        times = [now - 900, now - 600, now - 300]
        seen = []

        def fake_get_json(url, **kwargs):
            seen.append(url)
            if "api.bybit.com" in url or "api.bytick.com" in url:
                raise LiveError("HTTP 403 blocked", status=403)
            if "www.okx.com" in url and "ticker" in url:
                return {"code": "0", "data": [{"last": "100.5"}]}
            if "www.okx.com" in url and "candles" in url:
                return _okx_payload(times, price=100.0)
            raise AssertionError(f"unexpected url {url}")

        with patch("blackbird.live.feeds.get_json", side_effect=fake_get_json):
            feed = AutoFeed("auto", retry_attempts=1, retry_delay=0)
            for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT",
                        "LINKUSDT", "SUIUSDT"):
                data = feed.market(sym)
                self.assertEqual(data.price, 100.5)
        self.assertEqual(feed.active, "okx")
        self.assertTrue(any("api.bybit.com" in u for u in seen))

    def test_recorded_real_fixture_has_all_six_symbols(self):
        path = Path(__file__).resolve().parent / "fixtures" / "live_candles.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["source"], "okx")
        for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT",
                    "LINKUSDT", "SUIUSDT"):
            rows = data["symbols"][sym]
            self.assertGreaterEqual(len(rows), 100)
            self.assertTrue(all(r[4] > 0 for r in rows))


class TestResetScript(unittest.TestCase):
    def test_reset_only_touches_named_files_and_backs_up_trades(self):
        with tempfile.TemporaryDirectory() as tmp:
            var = Path(tmp)
            (var / "spool").mkdir()
            (var / "spool" / "HALT").write_text("daily_loss=20.71%")
            (var / "trades.jsonl").write_text('{"id":"old"}\n')
            (var / "live_state.json").write_text('{"equity": 1200}')
            (var / "broker_paper.json").write_text('{"cash": 999}')
            (var / "equity_snapshots.jsonl").write_text('{"equity":1200}\n')
            (var / "other.json").write_text('{"keep": true}')
            res = reset(var, backup_suffix="20261229")
            self.assertFalse((var / "spool" / "HALT").exists())
            self.assertEqual((var / "trades.jsonl").read_text(), "")
            self.assertEqual((var / "equity_snapshots.jsonl").read_text(), "")
            backup = var / "trades.jsonl.corrupt-20261229"
            self.assertTrue(backup.exists())
            self.assertIn('"old"', backup.read_text())
            live = json.loads((var / "live_state.json").read_text())
            broker = json.loads((var / "broker_paper.json").read_text())
            self.assertEqual(live["equity"], 1000.0)
            self.assertEqual(live["peak_equity"], 1000.0)
            self.assertEqual(live["start_of_day_equity"], 1000.0)
            self.assertFalse(live["halted"])
            self.assertEqual(broker["cash"], 1000.0)
            self.assertEqual(broker["initial_balance"], 1000.0)
            self.assertEqual(broker["qty"], 0.0)
            self.assertEqual((var / "other.json").read_text(), '{"keep": true}')
            self.assertTrue(res["halt_removed"])


if __name__ == "__main__":
    unittest.main()
