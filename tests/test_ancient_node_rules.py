"""Tests for the Ancient Node v17 rules module."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from blackbird.cores.core_alpha import CoreAlpha
from blackbird.live.config import LiveConfig

from blackbird.live.ancient_node_rules import (
    AncientConfig,
    DEFAULT_SYMBOLS,
    apply_drawdown_throttle,
    atr14,
    blend_variants,
    check_trend_gate,
    compute_vol_scale,
    cross_sectional_momentum,
    disaster_stop_price,
    rank_symbols,
    realized_vol_annual,
    size_position,
    trailing_ladder_stop,
    validate_data,
)
from blackbird.live.feeds import Candle


def _candles(prices):
    ts = 1_700_000_000.0
    out = []
    for i, p in enumerate(prices):
        out.append(Candle(ts=ts + i * 3600, open=p, high=p + 0.5, low=p - 0.5,
                         close=p, volume=100.0))
    return out


class TestConfig(unittest.TestCase):
    def test_default_symbols_six(self):
        cfg = AncientConfig()
        self.assertEqual(cfg.symbols, DEFAULT_SYMBOLS)
        self.assertEqual(len(cfg.symbols), 6)
        self.assertEqual(cfg.rebalance_hours, 168)
        self.assertTrue(cfg.is_valid())
        self.assertEqual(cfg.validate(), [])

    def test_variants_exact(self):
        cfg = AncientConfig()
        v = cfg.variants
        self.assertEqual(len(v), 1)
        self.assertEqual(v[0], {"lookback_hours": 72, "top": 3, "gate": True, "skip_hours": 0})

    def test_risk_and_caps(self):
        cfg = AncientConfig()
        self.assertAlmostEqual(cfg.risk_per_trade, 0.005)
        self.assertEqual(cfg.max_positions, 8)
        self.assertAlmostEqual(cfg.disaster_stop_atr_mult, 6.0)

    def test_tuned_defaults_pinned(self):
        # Guard the measured OKX 1H defaults against silent revert.
        cfg = AncientConfig()
        self.assertAlmostEqual(cfg.trailing_r_mult, 1.5)
        self.assertEqual(cfg.trend_ema_period, 2400)
        self.assertAlmostEqual(cfg.disaster_stop_atr_mult, 6.0)
        self.assertAlmostEqual(cfg.trail_atr_mult, 1.5)

    def test_vol_and_dd(self):
        cfg = AncientConfig()
        self.assertAlmostEqual(cfg.vol_target_annual, 0.45)
        self.assertAlmostEqual(cfg.vol_floor, 0.3)
        self.assertAlmostEqual(cfg.vol_cap, 1.6)
        self.assertEqual(cfg.dd_steps, [0.08, 0.6, 0.15, 0.35, 0.22, 0.2])

    def test_maker_flags(self):
        cfg = AncientConfig()
        self.assertTrue(cfg.maker_entry)
        self.assertTrue(cfg.maker_exit)
        self.assertAlmostEqual(cfg.min_notional_usd, 15.0)
        self.assertEqual(cfg.emergency_exit_ms, 15 * 60 * 1000)

    def test_invalid_config_fails(self):
        cfg = AncientConfig(symbols=[])
        self.assertFalse(cfg.is_valid())
        self.assertTrue(cfg.validate())
        cfg2 = AncientConfig(risk_per_trade=0.5)
        self.assertFalse(cfg2.is_valid())
        cfg3 = AncientConfig(dd_steps=[0.1, 0.5, 0.2])  # odd
        self.assertFalse(cfg3.is_valid())
        cfg4 = AncientConfig(vol_floor=2.0, vol_cap=1.0)
        self.assertFalse(cfg4.is_valid())


class TestMomentum(unittest.TestCase):
    def test_cross_sectional_momentum(self):
        # symbol A strong uptrend, B flat, C downtrend
        a = _candles([100 + i for i in range(20)])
        b = _candles([100.0] * 20)
        c = _candles([100 - i for i in range(20)])
        data = {"A": a, "B": b, "C": c}
        mom = cross_sectional_momentum(data, lookback_bars=10, skip_bars=0)
        self.assertIn("A", mom)
        self.assertIn("C", mom)
        self.assertGreater(mom["A"], mom["C"])
        # skip bars changes result
        mom2 = cross_sectional_momentum(data, lookback_bars=10, skip_bars=2)
        self.assertNotEqual(mom["A"], mom2.get("A", 0))

    def test_skip_validation(self):
        data = {"A": _candles([100.0] * 5)}
        with self.assertRaises(ValueError):
            cross_sectional_momentum(data, lookback_bars=3, skip_bars=3)
        with self.assertRaises(ValueError):
            cross_sectional_momentum(data, lookback_bars=0)

    def test_rank_symbols_gate(self):
        mom = {"A": 0.1, "B": 0.05, "C": -0.05, "D": -0.1}
        longs, shorts = rank_symbols(mom, top=2, gate=True)
        self.assertEqual(longs, ["A", "B"])
        self.assertEqual(shorts, ["D", "C"])
        # gate=False -> no shorts
        longs2, shorts2 = rank_symbols(mom, top=2, gate=False)
        self.assertEqual(longs2, ["A", "B"])
        self.assertEqual(shorts2, [])

    def test_blend_variants(self):
        v1 = (["A", "B"], [])
        v2 = (["A", "C"], ["D", "E"])
        v3 = (["A", "B", "C"], ["D", "F", "G"])
        longs, shorts = blend_variants([v1, v2, v3])
        # A is long in all 3 -> long; B in 2 -> long; C in 2 but also? C long in v2,v3, not short anywhere -> long
        self.assertIn("A", longs)
        self.assertIn("B", longs)
        # D short in v2,v3 -> short
        self.assertIn("D", shorts)
        # no overlap
        self.assertEqual(set(longs) & set(shorts), set())


class TestTrendGate(unittest.TestCase):
    def test_trend_gate_up(self):
        prices = [100.0 + i * 0.1 for i in range(250)]
        cands = _candles(prices)
        self.assertTrue(check_trend_gate(cands, 200))

    def test_trend_gate_down(self):
        prices = [200.0 - i * 0.1 for i in range(250)]
        cands = _candles(prices)
        self.assertFalse(check_trend_gate(cands, 200))

    def test_trend_gate_insufficient(self):
        cands = _candles([100.0] * 10)
        self.assertFalse(check_trend_gate(cands, 200))

    def test_trend_gate_invalid_period(self):
        with self.assertRaises(ValueError):
            check_trend_gate(_candles([100.0] * 10), 1)


class TestVolAndDD(unittest.TestCase):
    def test_vol_scale(self):
        cfg = AncientConfig()
        # realized vol 0.3 -> scale = 0.45/0.3 = 1.5, clamped to cap 1.6 -> 1.5
        self.assertAlmostEqual(compute_vol_scale(0.3, cfg), 1.5, places=6)
        # very low vol -> cap
        self.assertAlmostEqual(compute_vol_scale(0.1, cfg), 1.6, places=6)
        # high vol -> floor
        self.assertAlmostEqual(compute_vol_scale(2.0, cfg), 0.3, places=6)
        with self.assertRaises(ValueError):
            compute_vol_scale(0, cfg)

    def test_dd_throttle(self):
        cfg = AncientConfig()
        # dd < 0.08 -> 1.0 (base)
        self.assertAlmostEqual(apply_drawdown_throttle(0.0, cfg), 1.0)
        self.assertAlmostEqual(apply_drawdown_throttle(0.05, cfg), 1.0)
        # 0.08 <= dd < 0.15 -> 0.6 then 0.35
        self.assertAlmostEqual(apply_drawdown_throttle(0.08, cfg), 0.6)
        self.assertAlmostEqual(apply_drawdown_throttle(0.1, cfg), 0.6)
        # 0.15 <= dd < 0.22 -> 0.35
        self.assertAlmostEqual(apply_drawdown_throttle(0.18, cfg), 0.35)
        # dd >= 0.22 -> 0.2
        self.assertAlmostEqual(apply_drawdown_throttle(0.22, cfg), 0.2)
        self.assertAlmostEqual(apply_drawdown_throttle(0.3, cfg), 0.2)
        with self.assertRaises(ValueError):
            apply_drawdown_throttle(-0.1, cfg)


class TestDisasterStop(unittest.TestCase):
    def test_disaster_stop_long(self):
        cfg = AncientConfig()
        # ATR=2, mult=6 -> dist=12; entry=100 -> stop=88
        self.assertAlmostEqual(disaster_stop_price(100.0, 2.0, "BUY", cfg), 88.0)
        self.assertAlmostEqual(disaster_stop_price(100.0, 2.0, "long", cfg), 88.0)

    def test_disaster_stop_short(self):
        cfg = AncientConfig()
        self.assertAlmostEqual(disaster_stop_price(100.0, 2.0, "SELL", cfg), 112.0)

    def test_disaster_stop_invalid(self):
        cfg = AncientConfig()
        with self.assertRaises(ValueError):
            disaster_stop_price(0, 2.0, "BUY", cfg)
        with self.assertRaises(ValueError):
            disaster_stop_price(100.0, 0, "BUY", cfg)
        with self.assertRaises(ValueError):
            disaster_stop_price(100.0, 2.0, "FOO", cfg)


class TestTrailingLadder(unittest.TestCase):
    def test_below_1r_keeps_stop(self):
        cfg = AncientConfig()
        # R = 1.5*ATR = 3 (atr=2). price moved 1 (below 1R=3). keep stop=90
        new = trailing_ladder_stop(100.0, 2.0, 101.0, 101.0, "BUY", 90.0, cfg)
        self.assertAlmostEqual(new, 90.0)

    def test_at_1r_breakeven(self):
        cfg = AncientConfig()
        # price moved 4 (>1R=3, <2R=6). move to breakeven 100, tighten from 90
        new = trailing_ladder_stop(100.0, 2.0, 104.0, 104.0, "BUY", 90.0, cfg)
        self.assertAlmostEqual(new, 100.0)

    def test_at_2r_lock_and_trail(self):
        cfg = AncientConfig()
        # price moved 8 (>2R=6). lock 1R=3 -> 103; trail 1.5*atr=3 behind best 108 -> 105. max=105
        new = trailing_ladder_stop(100.0, 2.0, 108.0, 108.0, "BUY", 90.0, cfg)
        self.assertAlmostEqual(new, 105.0)

    def test_stop_only_tightens(self):
        cfg = AncientConfig()
        # current stop 120, computed would be 100 -> keep 120
        new = trailing_ladder_stop(100.0, 2.0, 101.0, 101.0, "BUY", 120.0, cfg)
        self.assertGreaterEqual(new, 120.0)

    def test_short_side(self):
        cfg = AncientConfig()
        # short entry 100, price moved down 8 (>2R=6). lock 1R -> 97; trail behind best (lowest) 92 + 3 = 95. min=95
        new = trailing_ladder_stop(100.0, 2.0, 92.0, 92.0, "SELL", 110.0, cfg)
        self.assertAlmostEqual(new, 95.0)


class TestSizing(unittest.TestCase):
    def test_size_position(self):
        cfg = AncientConfig()
        # equity 10000, entry 100, stop 88 (risk 12), risk_per_trade 0.005 -> budget 50; qty=50/12=4.1667
        qty = size_position(10000.0, 100.0, 88.0, 0.005, 0.20, 1.0)
        self.assertAlmostEqual(qty, 4.1667, places=3)
        # cap by max_position_fraction: 0.20*10000/100 = 20, min(4.16,20)=4.16
        # with vol_scale 0.5 -> budget 25 -> 2.0833
        qty2 = size_position(10000.0, 100.0, 88.0, 0.005, 0.20, 0.5)
        self.assertAlmostEqual(qty2, 2.0833, places=3)

    def test_size_invalid(self):
        with self.assertRaises(ValueError):
            size_position(0, 100.0, 88.0, 0.005, 0.2)
        with self.assertRaises(ValueError):
            size_position(10000.0, 0, 88.0, 0.005, 0.2)


class TestATRAndVol(unittest.TestCase):
    def test_atr14(self):
        prices = [100.0 + (i % 5) for i in range(30)]
        cands = _candles(prices)
        a = atr14(cands)
        self.assertGreaterEqual(a, 0.0)

    def test_realized_vol(self):
        closes = [100.0 + i for i in range(50)]
        v = realized_vol_annual(closes)
        self.assertGreater(v, 0.0)
        with self.assertRaises(ValueError):
            realized_vol_annual([100.0])


class TestValidateData(unittest.TestCase):
    def test_valid_data(self):
        data = {"A": _candles([100.0, 101.0, 102.0, 103.0, 104.0])}
        self.assertEqual(validate_data(data), [])

    def test_empty_data(self):
        self.assertTrue(validate_data({}))

    def test_invalid_candle(self):
        cands = _candles([100.0, 101.0, 102.0, 103.0, 104.0])
        cands[0] = Candle(ts=cands[0].ts, open=100, high=90, low=95, close=100, volume=1)
        errs = validate_data({"A": cands})
        self.assertTrue(errs)


class TestLiveAncientWiring(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _cfg(self, interval="60", klines=2400):
        cfg = LiveConfig(
            mode="paper", symbol="BTCUSDT", balance=10_000.0,
            var_dir=self.tmp / "var", broker="paper", feed="synthetic",
            interval=interval, klines=klines, poll=0.01,
            respect_market_session=False, plugins_enabled=False)
        cfg.ensure_dirs()
        return cfg

    def _alpha(self, flag, interval="60", klines=2400):
        with mock.patch.dict(os.environ, {"BLACKBIRD_ANCIENT_RULES": flag}, clear=False):
            return CoreAlpha(self._cfg(interval, klines))

    def test_flag_off_keeps_old_ladder(self):
        alpha = self._alpha("0", interval="5", klines=120)
        self.assertFalse(alpha.ancient_enabled)
        tr = alpha.tracker
        self.assertAlmostEqual(tr.be_at_r, 1.0)
        self.assertAlmostEqual(tr.lock_at_r, 2.0)
        self.assertAlmostEqual(tr.trail_atr, 1.5)
        pos = {"entry": 100.0, "stop": 94.0, "side": "BUY", "risk_unit": 6.0}
        # At 1R gained, old ladder moves to breakeven/trail (106 - 3 = 103).
        new = tr._update_stop(pos, 106.0, 2.0)
        self.assertAlmostEqual(new, 103.0)

    def test_flag_on_uses_1_5r_ladder(self):
        alpha = self._alpha("1")
        self.assertTrue(alpha.ancient_enabled)
        tr = alpha.tracker
        self.assertAlmostEqual(tr.be_at_r, 1.0)
        self.assertAlmostEqual(tr.lock_at_r, 2.0)
        self.assertAlmostEqual(tr.trail_atr, 1.5)
        self.assertEqual(tr.max_hold_bars, 168)
        # Backtest ladder: R = 1.5*ATR = 3 (ATR=2, 6xATR stop at 6).
        pos = {"entry": 100.0, "stop": 94.0, "side": "BUY", "risk_unit": 6.0,
               "trail_r_unit": 3.0, "trail_atr_value": 2.0}
        # Below 1R no move; at +4 points (>= 1R) stop moves to breakeven.
        self.assertIsNone(tr._update_stop(pos, 102.0, 2.0))
        self.assertAlmostEqual(pos["stop"], 94.0)
        moved = tr._update_stop(pos, 104.0, 2.0)
        self.assertNotAlmostEqual(moved, 100.0, places=6)
        self.assertGreater(moved, 100.0)
        self.assertAlmostEqual(moved, 100.0001)
        # At +9 points (>= 2R) lock 1R profit and trail 1.5 ATR behind best.
        new = tr._update_stop(pos, 109.0, 2.0)
        self.assertAlmostEqual(new, 106.0)
        self.assertAlmostEqual(pos["stop"], 106.0)

    def test_warmup_fails_closed_short_klines(self):
        with self.assertRaises(ValueError) as ctx:
            self._alpha("1", interval="60", klines=2399)
        msg = str(ctx.exception)
        self.assertIn("BLACKBIRD_INTERVAL=60", msg)
        self.assertIn("BLACKBIRD_KLINES>=2400", msg)
        self.assertIn("2399", msg)

    def test_warmup_fails_closed_wrong_interval(self):
        with self.assertRaises(ValueError) as ctx:
            self._alpha("1", interval="5", klines=5000)
        msg = str(ctx.exception)
        self.assertIn("BLACKBIRD_INTERVAL=60", msg)
        self.assertIn("BLACKBIRD_KLINES>=2400", msg)
        self.assertIn("'5'", msg)

    def test_runtime_warmup_guard_rejects_short_history(self):
        alpha = self._alpha("1")
        rows = _candles([100.0 + i * 0.1 for i in range(120)])

        class _ShortFeed:
            def candles(self, symbol, interval, limit):
                return list(rows)

        alpha.feed = _ShortFeed()
        self.assertIsNone(alpha._ancient_proposal(rows, rows[-1].close, 10_000.0))
        self.assertEqual(alpha._last_rejection, "ancient_warmup_insufficient")


if __name__ == "__main__":
    unittest.main()
