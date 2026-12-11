"""آزمون مدل هزینه — خروج همیشه taker؛ maker فقط برای ورود limit."""

from __future__ import annotations

import unittest

from blackbird.live.config import LiveConfig
from blackbird.live.rulebook import RuleBook, RuleConfig


class CostModelTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = LiveConfig()

    def test_market_entry_round_trip_is_taker_both_sides(self) -> None:
        """ورود market و خروج حد ضرر هر دو taker هستند + اسلیپیج دو سمت."""
        expected = 2 * self.cfg.taker_fee + 2 * self.cfg.slip_buffer
        self.assertAlmostEqual(self.cfg.round_trip_cost, expected, places=12)
        self.assertAlmostEqual(self.cfg.round_trip_cost, 0.0022, places=12)

    def test_maker_entry_is_cheaper_than_taker_entry(self) -> None:
        maker = self.cfg.round_trip_cost_for(maker_entry=True)
        self.assertAlmostEqual(maker, self.cfg.maker_fee + self.cfg.taker_fee
                               + 2 * self.cfg.slip_buffer, places=12)
        self.assertLess(maker, self.cfg.round_trip_cost)

    def test_rulebook_cost_gate_uses_the_honest_cost(self) -> None:
        """فیلتر لبه باید هزینهٔ واقعی را ببیند، نه فقط کارمزد maker."""
        book = RuleBook(self.cfg, RuleConfig())
        self.assertAlmostEqual(book.cost_price(100.0), 100.0 * self.cfg.round_trip_cost,
                               places=9)
        self.assertGreater(book.cost_price(100.0), 100.0 * (2 * self.cfg.maker_fee))


if __name__ == "__main__":
    unittest.main()
