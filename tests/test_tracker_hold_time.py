"""توقف زمانی نباید با تکرار بررسی در یک کندل فعال شود."""
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from blackbird.live.config import LiveConfig
from blackbird.live.feeds import Candle
from blackbird.live.state import Store
from blackbird.live.tracker import Tracker


class FakeBroker:
    def close(self, qty, price, reason):
        return 0.1


class FakeProposal:
    symbol = "BTCUSDT"
    stop = 90.0
    target = 120.0
    entry = 100.0
    side = SimpleNamespace(value="BUY")


class FakeOrder:
    quantity = 1.0
    price = 100.0


class TrackerHoldTimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = LiveConfig(var_dir=Path(self.tmp.name), interval="60")
        self.cfg.mode = "paper"
        self.cfg.ensure_dirs()
        self.store = Store(self.cfg)
        self.store.state.equity = 1000.0
        self.store.state.peak_equity = 1000.0
        self.store.state.start_of_day_equity = 1000.0
        self.tracker = Tracker(self.cfg, self.store, FakeBroker(), max_hold_bars=12)
        self.now = time.time()
        self.tracker.register(FakeProposal(), FakeOrder(), "t1")

    def tearDown(self):
        self.tmp.cleanup()

    def test_repeated_checks_on_same_candle_do_not_hit_time_exit(self):
        candle = Candle(ts=self.now + 10, open=100, high=101, low=99,
                        close=100, volume=1.0)
        for _ in range(40):
            self.assertIsNone(self.tracker.check(candle, 100.0))
        self.assertIsNotNone(self.store._open)

    def test_twelve_new_candles_trigger_time_exit(self):
        closed = None
        for i in range(12):
            candle = Candle(ts=self.now + 60 + i * 3600, open=100, high=101,
                            low=99, close=100, volume=1.0)
            closed = self.tracker.check(candle, 100.0)
        self.assertIsNotNone(closed)
        self.assertEqual(closed.reason, "time")


if __name__ == "__main__":
    unittest.main()
