"""تست اتصال حلقه‌های ریسک — حدود سخت باید واقعاً در چرخه اجرا شوند."""

from __future__ import annotations

import time
import unittest

from blackbird.core.engine import CoreEngine
from blackbird.lifecycle import BlackBird
from blackbird.models import Account, MarketData, Proposal, Side


def fresh_data() -> MarketData:
    return MarketData(symbol="BTCUSDT", price=100_000.0, vwap=99_900.0,
                      trend="up", timestamp=time.time())


def new_bird() -> BlackBird:
    account = Account(10_000.0, 10_000.0, 10_000.0)
    account.day_key = time.strftime("%Y-%m-%d", time.gmtime())
    return BlackBird(account)


class TestConstitutionLimits(unittest.TestCase):
    def test_defaults_match_constitution(self):
        bird = new_bird()
        self.assertAlmostEqual(bird.account.daily_loss_limit, 0.04)
        self.assertAlmostEqual(bird.account.total_loss_limit, 0.12)
        self.assertAlmostEqual(bird.risk_limits.max_daily_loss_pct, 0.04)
        self.assertAlmostEqual(bird.risk_limits.kill_switch_drawdown_pct, 0.12)
        self.assertEqual(bird.risk_limits.max_trades_per_day, 30)
        self.assertEqual(bird.risk_limits.max_consecutive_losses, 4)
        self.assertAlmostEqual(bird.engine.limits.max_risk_per_trade, 0.005)
        self.assertAlmostEqual(bird.engine.limits.max_position_fraction, 0.20)

    def test_engine_caps_position_at_twenty_percent(self):
        account = Account(10_000.0, 10_000.0, 10_000.0)
        engine = CoreEngine(account)
        proposal = Proposal(scout="s", side=Side.BUY, symbol="BTCUSDT",
                            entry=100.0, stop=99.0, target=102.0,
                            rationale="test", confidence=0.8)
        # ریسک ۰.۵٪ = ۵۰ دلار؛ فاصلهٔ استاپ ۱ دلار → ۵۰ واحد، اما سقف ۲۰٪ = ۲۰ واحد
        self.assertAlmostEqual(engine.size_position(proposal, 1.0), 20.0)

    def test_daily_loss_halts_cycle(self):
        bird = new_bird()
        bird.account.start_of_day_equity = 10_000.0
        bird.account.equity = 9_500.0  # ۵٪ > ۴٪
        result = bird.run_cycle(fresh_data())
        self.assertEqual(result.step, "daily_loss_halt")
        self.assertTrue(bird.account.halted)

    def test_drawdown_triggers_kill_switch(self):
        bird = new_bird()
        bird.account.peak_equity = 10_000.0
        bird.account.start_of_day_equity = 8_700.0
        bird.account.equity = 8_700.0  # ۱۳٪ دراوداون
        result = bird.run_cycle(fresh_data())
        self.assertEqual(result.step, "kill_switch")
        self.assertTrue(bird.killswitch.active)

    def test_four_losses_start_cooldown(self):
        bird = new_bird()
        for _ in range(3):
            bird.record_outcome("scout-a", correct=False)
        self.assertEqual(bird.account.consecutive_losses, 3)
        bird.record_outcome("scout-a", correct=False)
        self.assertGreater(bird.account.cooldown_until, time.time())
        result = bird.run_cycle(fresh_data())
        self.assertEqual(result.step, "cooldown")

    def test_win_resets_loss_streak(self):
        bird = new_bird()
        bird.record_outcome("scout-a", correct=False)
        bird.record_outcome("scout-a", correct=False)
        bird.record_outcome("scout-a", correct=True)
        self.assertEqual(bird.account.consecutive_losses, 0)

    def test_daily_trade_cap(self):
        bird = new_bird()
        bird.account.trades_today = 30
        result = bird.run_cycle(fresh_data())
        self.assertEqual(result.step, "max_trades")

    def test_resume_refused_during_drawdown(self):
        bird = new_bird()
        bird.account.peak_equity = 10_000.0
        bird.account.equity = 8_000.0
        bird.account.halted = True
        self.assertFalse(bird.resume())
        self.assertTrue(bird.account.halted)

    def test_resume_resets_daily_baseline(self):
        bird = new_bird()
        bird.account.halted = True
        bird.account.start_of_day_equity = 10_000.0
        bird.account.peak_equity = 10_000.0
        bird.account.equity = 9_700.0  # ۳٪ روزانه، ۳٪ دراوداون
        self.assertTrue(bird.resume())
        self.assertFalse(bird.account.halted)
        self.assertAlmostEqual(bird.account.start_of_day_equity, 9_700.0)

    def test_stale_price_blocks_entry(self):
        bird = new_bird()
        stale = MarketData(symbol="BTCUSDT", price=100_000.0, vwap=99_900.0,
                           trend="up", timestamp=time.time() - 120)
        result = bird.run_cycle(stale)
        self.assertEqual(result.step, "stale")

    def test_journal_records_risk_events(self):
        bird = new_bird()
        bird.account.start_of_day_equity = 10_000.0
        bird.account.equity = 9_000.0
        bird.run_cycle(fresh_data())
        kinds = [entry.kind for entry in bird.journal.entries]
        self.assertIn("daily_loss_halt", kinds)


if __name__ == "__main__":
    unittest.main()
