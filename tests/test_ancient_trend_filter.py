"""Tests for the counter-trend filter on the ancient rotation entries.

Rule (2026-12-23): long only when the symbol's own price is above its EMA and
its lookback momentum is positive; short only when price is below EMA and
momentum is negative. Missing data drops the candidate (fail-closed).
"""

import unittest

from blackbird.live.ancient_node_rules import (
    AncientConfig, filter_counter_trend, symbol_trend_up,
)
from blackbird.live.feeds import Candle


def _candles(closes):
    out = []
    for i, c in enumerate(closes):
        out.append(Candle(ts=1000.0 + i * 3600, open=c, high=c, low=c, close=c,
                          volume=1.0))
    return out


class TestSymbolTrendUp(unittest.TestCase):
    def test_rising_series_is_up(self):
        self.assertTrue(symbol_trend_up(_candles([100 + i for i in range(60)]), 20))

    def test_falling_series_is_down(self):
        self.assertFalse(symbol_trend_up(_candles([200 - i for i in range(60)]), 20))

    def test_short_history_returns_none(self):
        self.assertIsNone(symbol_trend_up(_candles([100, 101, 102]), 20))

    def test_bad_period_raises(self):
        with self.assertRaises(ValueError):
            symbol_trend_up(_candles([100] * 30), 1)


class TestFilterCounterTrend(unittest.TestCase):
    def test_blocks_short_into_rising_symbol(self):
        # Live failure case: SUI and ETH were shorted while they rallied.
        longs, shorts = filter_counter_trend(
            [], ["SUIUSDT", "ETHUSDT"],
            {"SUIUSDT": 0.08, "ETHUSDT": 0.05},
            {"SUIUSDT": True, "ETHUSDT": True})
        self.assertEqual(longs, [])
        self.assertEqual(shorts, [])

    def test_keeps_short_when_trend_down_and_momentum_negative(self):
        longs, shorts = filter_counter_trend(
            [], ["SUIUSDT"], {"SUIUSDT": -0.04}, {"SUIUSDT": False})
        self.assertEqual(shorts, ["SUIUSDT"])

    def test_keeps_long_when_trend_up_and_momentum_positive(self):
        longs, shorts = filter_counter_trend(
            ["ETHUSDT"], [], {"ETHUSDT": 0.06}, {"ETHUSDT": True})
        self.assertEqual(longs, ["ETHUSDT"])

    def test_blocks_long_when_trend_down(self):
        longs, _ = filter_counter_trend(
            ["ETHUSDT"], [], {"ETHUSDT": 0.06}, {"ETHUSDT": False})
        self.assertEqual(longs, [])

    def test_missing_trend_or_momentum_drops_candidate(self):
        longs, shorts = filter_counter_trend(
            ["BTCUSDT"], ["LINKUSDT"], {"BTCUSDT": 0.01},
            {"BTCUSDT": True, "LINKUSDT": None})
        self.assertEqual(longs, ["BTCUSDT"])
        self.assertEqual(shorts, [])


class TestConfig(unittest.TestCase):
    def test_defaults_enable_filter(self):
        cfg = AncientConfig()
        self.assertTrue(cfg.counter_trend_filter)
        self.assertEqual(cfg.counter_trend_ema, 20)
        self.assertTrue(cfg.is_valid())

    def test_invalid_ema_period(self):
        cfg = AncientConfig(counter_trend_ema=1)
        self.assertIn("counter_trend_ema must be >= 2", cfg.validate())


if __name__ == "__main__":
    unittest.main()
