"""آزمون مدل هزینه — خروج همیشه taker؛ maker فقط برای ورود limit."""

from __future__ import annotations

import unittest

from blackbird.live import costs, risk_limits
from blackbird.live.config import LiveConfig
from blackbird.live.rulebook import RuleBook, RuleConfig
from blackbird.rules.engine import ConstitutionEngine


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

    def test_paper_round_trip_at_entry_price_loses_both_fees(self) -> None:
        from blackbird.live.brokers.paper import PaperBroker
        from blackbird.models import Order, Side

        broker = PaperBroker(1000.0, self.cfg.maker_fee, self.cfg.taker_fee)
        broker.submit(Order(symbol="BTCUSDT", side=Side.BUY, quantity=1.0,
                            price=100.0, maker=False))
        entry_fee = 100.0 * self.cfg.taker_fee
        exit_fee = 100.0 * self.cfg.maker_fee
        pnl = broker.close(1.0, 100.0, "target", symbol="BTCUSDT")
        self.assertAlmostEqual(pnl, -(entry_fee + exit_fee), places=9)
        self.assertAlmostEqual(broker.cash, 1000.0 - entry_fee - exit_fee,
                               places=9)
        broker.record_trade(pnl)
        rec = broker.reconcile()
        self.assertTrue(rec["check"])
        self.assertAlmostEqual(rec["equity"], broker.cash, places=9)

    def test_single_fee_source_matches_config_risk_limits_and_gate(self) -> None:
        model = costs.CostModel()
        self.assertAlmostEqual(model.maker_fee, 0.0002, places=12)
        self.assertAlmostEqual(model.taker_fee, 0.0006, places=12)
        self.assertAlmostEqual(model.slippage, 0.0005, places=12)
        self.assertAlmostEqual(self.cfg.maker_fee, model.maker_fee, places=12)
        self.assertAlmostEqual(self.cfg.taker_fee, model.taker_fee, places=12)
        self.assertAlmostEqual(self.cfg.slip_buffer, model.slippage, places=12)
        self.assertAlmostEqual(risk_limits.MAKER_FEE_BPS,
                               model.maker_fee / costs.BPS, places=9)
        self.assertAlmostEqual(risk_limits.TAKER_FEE_BPS,
                               model.taker_fee / costs.BPS, places=9)
        eng = ConstitutionEngine.from_constitution()
        self.assertAlmostEqual(eng.round_trip_cost(), model.round_trip_cost(), places=12)
        self.assertAlmostEqual(eng.round_trip_cost(True),
                               model.round_trip_cost(True), places=12)


if __name__ == "__main__":
    unittest.main()
