"""Tests for the Buffy slow-timeframe trader role."""
import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from blackbird.live import buffy_trader as bt


class FakeCfg:
    symbol = "BTCUSDT"
    symbols = ["BTCUSDT", "ETHUSDT"]
    var_dir = None


class FakeFeed:
    def __init__(self, price):
        self.price = price

    def market(self, symbol):
        class D:
            pass
        d = D()
        d.price = self.price
        return d


def _intent(**over):
    now = time.time()
    base = {
        "id": "t1", "created": now, "expire": now + 3600,
        "symbol": "BTCUSDT", "side": "BUY",
        "entry": 100.0, "stop": 99.5, "target": 103.0, "note": "test",
    }
    base.update(over)
    return base


class BuffyTraderTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = FakeCfg()
        self.cfg.var_dir = self.tmp.name
        self.path = Path(self.tmp.name) / "buffy_intents.json"
        self.env = patch.dict("os.environ", {"BLACKBIRD_BUFFY_TRADER": "1"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def _write(self, intents):
        self.path.write_text(json.dumps({"intents": intents}), encoding="utf-8")

    def test_disabled_by_default(self):
        with patch.dict("os.environ", {"BLACKBIRD_BUFFY_TRADER": "0"}):
            self.assertFalse(bt.enabled())

    def test_accepts_valid_intent_and_marks_used(self):
        self._write([_intent()])
        prop, why = bt.propose(self.cfg, FakeFeed(100.2), equity=1000)
        self.assertIsNotNone(prop, why)
        self.assertEqual(prop.symbol, "BTCUSDT")
        self.assertEqual(prop.stop, 99.5)
        self.assertEqual(prop.target, 103.0)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertIn("used_at", saved["intents"][0])

    def test_applies_once(self):
        self._write([_intent()])
        bt.propose(self.cfg, FakeFeed(100.2), equity=1000)
        prop, why = bt.propose(self.cfg, FakeFeed(100.2), equity=1000)
        self.assertIsNone(prop)
        self.assertEqual(why, "already_used")

    def test_expired(self):
        self._write([_intent(expire=time.time() - 10)])
        self.assertEqual(bt.propose(self.cfg, FakeFeed(100.2))[1], "expired")

    def test_bad_sides(self):
        self._write([_intent(stop=101)])
        self.assertEqual(bt.propose(self.cfg, FakeFeed(100.2))[1], "bad_sides")

    def test_wrong_symbol(self):
        self._write([_intent(symbol="DOGEUSDT")])
        self.assertIsNone(bt.propose(self.cfg, FakeFeed(100.2))[0])

    def test_far_from_price(self):
        self._write([_intent(entry=110.0, stop=109.5, target=113.0)])
        self.assertEqual(bt.propose(self.cfg, FakeFeed(100.2))[1], "far_from_price")

    def test_fees_eat_profit(self):
        self._write([_intent(stop=99.9, target=100.1)])
        self.assertEqual(bt.propose(self.cfg, FakeFeed(100.0))[1], "fees_eat_profit")

    def test_stop_too_wide(self):
        self._write([_intent(stop=98.0, target=106.0)])
        self.assertEqual(bt.propose(self.cfg, FakeFeed(100.0))[1], "stop_too_wide")

    def test_bad_json_does_not_raise(self):
        self.path.write_text("{not json", encoding="utf-8")
        prop, why = bt.propose(self.cfg, FakeFeed(100.0))
        self.assertIsNone(prop)
        self.assertEqual(why, "buffy_no_intent")
