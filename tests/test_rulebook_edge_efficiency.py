"""Regression tests for the fail-closed, cost-adjusted RuleBook."""
from __future__ import annotations

import time
import unittest

from blackbird.live.config import LiveConfig
from blackbird.live.feeds import Candle
from blackbird.live.rulebook import RuleBook, RuleConfig, candle_data_quality_reason, net_reward_risk
from blackbird.models import Side


def rising_candles(count: int = 120, step: float = 2.0,
                   spread: float = 3.0, start: float | None = None):
    now = time.time()
    base = 1_000.0 if start is None else float(start)
    rows = []
    for i in range(count):
        close = base + step * i
        rows.append(Candle(
            ts=now - (count - i - 1) * 300,
            open=close - step,
            high=close + spread,
            low=close - spread,
            close=close,
            volume=100.0,
        ))
    return rows


class RuleBookEdgeEfficiencyTests(unittest.TestCase):
    def setUp(self):
        self.cfg = LiveConfig(mode="paper", broker="paper", interval="5")
        self.rules = RuleConfig(
            ema_fast=5, ema_slow=20, atr_period=14,
            atr_mult=1.5, rr=2.0, min_edge_mult=1.5,
            min_atr_mult=1.2, slope_lookback=3,
        )
        self.book = RuleBook(self.cfg, self.rules)

    def test_valid_trend_produces_paper_proposal(self):
        candles = rising_candles()
        now = candles[-1].ts + 10
        result = self.book.evaluate(
            candles, candles[-1].close, "BTCUSDT",
            10_000.0, 0, 0.0, now,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.side, Side.BUY)
        self.assertIn("net RR=", result.rationale)

    def test_invalid_ohlc_fails_closed(self):
        candles = rising_candles()
        last = candles[-1]
        candles[-1] = Candle(last.ts, last.open, last.low - 1,
                             last.low, last.close, last.volume)
        self.assertEqual(
            self.book.data_quality_reason(candles, last.ts + 1),
            "invalid_high:119",
        )
        self.assertIsNone(self.book.evaluate(
            candles, last.close, "BTCUSDT", 10_000.0, 0, 0.0, last.ts + 1,
        ))

    def test_duplicate_or_reversed_timestamps_fail_closed(self):
        candles = rising_candles()
        candles[-1].ts = candles[-2].ts
        self.assertEqual(
            self.book.data_quality_reason(candles, candles[-2].ts + 1),
            "non_increasing_timestamp:119",
        )

    def test_large_missing_candle_gap_fails_closed(self):
        candles = rising_candles()
        candles[-1].ts += 901
        self.assertEqual(
            self.book.data_quality_reason(candles, candles[-1].ts + 1),
            "missing_candles_gap",
        )

    def test_stale_candles_fail_closed(self):
        candles = rising_candles()
        self.assertEqual(
            candle_data_quality_reason(candles, candles[-1].ts + 901, max_age_sec=900),
            "stale_candles",
        )

    def test_non_finite_price_fails_closed(self):
        candles = rising_candles()
        candles[-1].close = float("nan")
        self.assertEqual(
            self.book.data_quality_reason(candles, candles[-1].ts + 1),
            "non_finite_candle:119",
        )

    def test_future_candle_fails_closed_when_age_limit_is_enabled(self):
        candles = rising_candles()
        now = candles[-1].ts - 31
        self.assertEqual(
            candle_data_quality_reason(candles, now, max_age_sec=900),
            "future_candle",
        )

    def test_net_rr_charges_round_trip_cost_on_both_sides(self):
        ratio = net_reward_risk(
            entry=100.0, stop=98.0, target=104.0,
            side=Side.BUY, round_trip_cost=1.0,
        )
        self.assertAlmostEqual(ratio, 1.0)

    def test_negative_net_reward_is_rejected(self):
        ratio = net_reward_risk(
            entry=100.0, stop=99.0, target=100.5,
            side=Side.BUY, round_trip_cost=1.0,
        )
        self.assertEqual(ratio, 0.0)

    def test_short_net_rr_is_directionally_correct(self):
        ratio = net_reward_risk(
            entry=100.0, stop=102.0, target=96.0,
            side=Side.SELL, round_trip_cost=1.0,
        )
        self.assertAlmostEqual(ratio, 1.0)

    def test_gross_one_to_one_reward_risk_fails_after_costs(self):
        rules = RuleConfig(
            ema_fast=5, ema_slow=20, atr_period=14,
            atr_mult=1.5, rr=1.0, min_edge_mult=1.5,
            min_atr_mult=1.2, slope_lookback=3,
        )
        book = RuleBook(self.cfg, rules)
        candles = rising_candles()
        self.assertIsNone(book.evaluate(
            candles, candles[-1].close, "BTCUSDT",
            10_000.0, 0, 0.0, candles[-1].ts + 1,
        ))

    def test_invalid_rule_parameters_fail_closed(self):
        bad = RuleBook(self.cfg, RuleConfig(ema_fast=20, ema_slow=10))
        candles = rising_candles()
        self.assertIsNone(bad.evaluate(
            candles, candles[-1].close, "BTCUSDT",
            10_000.0, 0, 0.0, candles[-1].ts + 1,
        ))


if __name__ == "__main__":
    unittest.main()
