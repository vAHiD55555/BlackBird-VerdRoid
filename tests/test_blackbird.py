"""تست‌های واحد BlackBird — python -m unittest discover -s tests"""

import unittest

from blackbird.cognitive.angrybird import AngryBird
from blackbird.cognitive.jev import JEV
from blackbird.cognitive.scouts import TrendScout, RangeScout
from blackbird.core.engine import CoreEngine
from blackbird.core.execution import ExecutionUnit
from blackbird.core.killswitch import KillSwitch
from blackbird.evolution.journal import Journal
from blackbird.evolution.learner import Learner, Outcome
from blackbird.governance.commander import Commander
from blackbird.governance.council import Council
from blackbird.governance.crisis import CrisisProtocol
from blackbird.immune.auditors import Auditor, Lawyer
from blackbird.immune.dolphin import Dolphin
from blackbird.immune.witness import Witness
from blackbird.lifecycle import BlackBird
from blackbird.models import (Account, MarketData, Order, Proposal, Side,
                              Verdict, Vote, Bias)


def make_account():
    return Account(equity=10_000.0, start_of_day_equity=10_000.0, peak_equity=10_000.0)


def make_proposal(confidence=0.6):
    return Proposal(scout="trend-scout", side=Side.BUY, symbol="BTCUSDT",
                    entry=100.0, stop=98.0, target=104.0,
                    rationale="test", confidence=confidence)


class TestCore(unittest.TestCase):
    def test_killswitch_daily(self):
        acc = make_account()  # daily_loss_limit=4%, total_loss_limit=12%
        ks = KillSwitch(acc)
        ks.update_equity(9_500.0)  # -5% > 4%
        self.assertTrue(ks.active)

    def test_killswitch_total(self):
        acc = make_account()
        ks = KillSwitch(acc)
        ks.update_equity(10_500.0)   # peak
        ks.update_equity(9_100.0)    # -13% from peak > 12%
        self.assertTrue(ks.active)

    def test_engine_size_and_order(self):
        acc = make_account()
        eng = CoreEngine(acc)
        p = make_proposal()
        qty = eng.size_position(p, 1.0)
        self.assertGreater(qty, 0)
        order = eng.build_order(
            __import__("blackbird.models", fromlist=["Decision"]).Decision(
                p, True, 1.0, "ok"))
        self.assertIsNotNone(order)

    def test_execution_maker(self):
        o = Order("BTCUSDT", Side.BUY, 1.0, 100.0, maker=True)
        filled = ExecutionUnit().submit(o)
        self.assertTrue(filled.filled)
        self.assertTrue(filled.maker)


class TestCognitive(unittest.TestCase):
    def test_scout_requires_rationale(self):
        with self.assertRaises(ValueError):
            Proposal("s", Side.BUY, "X", 1, 0.9, 1.2, rationale="")

    def test_trend_and_range(self):
        up = MarketData("BTC", 100.0, 99.0, "up")
        rng = MarketData("BTC", 99.0, 100.0, "range")
        self.assertIsNotNone(TrendScout().scan(up))
        self.assertIsNone(TrendScout().scan(rng))
        self.assertIsNotNone(RangeScout().scan(rng))

    def test_jev_arbitration(self):
        p = make_proposal()
        votes = [Vote("a", Bias.AGGRESSIVE, Verdict.APPROVE),
                 Vote("b", Bias.CONSERVATIVE, Verdict.REJECT)]
        mult, note = JEV().arbitrate(p, votes)
        self.assertLess(mult, 1.0)
        self.assertTrue(note)

    def test_angrybird_maturity(self):
        ab = AngryBird()
        self.assertFalse(ab.voting_right)
        for _ in range(8):
            ab.reward(10.0)
        self.assertTrue(ab.voting_right)


class TestGovernance(unittest.TestCase):
    def test_council_disagreement(self):
        c = Council()
        votes = c.debate(make_proposal())
        self.assertGreater(Council.disagreement(votes), 0.0)

    def test_commander_hibernation(self):
        d = Commander().decide(make_proposal(), [], 1.0, hibernation=True)
        self.assertTrue(d.hibernation)
        self.assertFalse(d.approved)

    def test_crisis_escalation(self):
        cp = CrisisProtocol()
        self.assertTrue(cp.escalate("boom", consensus=False))
        self.assertTrue(cp.hibernating)
        cp.resolve()
        self.assertFalse(cp.hibernating)


class TestImmune(unittest.TestCase):
    def test_dolphin_veto_low_conf(self):
        ok, _ = Dolphin().review(make_proposal(confidence=0.1))
        self.assertFalse(ok)

    def test_witness_spread(self):
        self.assertTrue(Witness().verify(100.0, 100.1).ok)
        self.assertFalse(Witness().verify(100.0, 102.0).ok)

    def test_auditor_and_lawyer(self):
        o = Order("BTC", Side.BUY, 1.0, 100.0, slippage=0.005)
        self.assertFalse(Auditor().audit(o).ok)
        critical = Lawyer().check(o, risk_fraction=0.05)
        self.assertEqual(critical.severity, "critical")


class TestEvolution(unittest.TestCase):
    def test_journal_chain(self):
        j = Journal()
        j.append("a", {"x": 1})
        j.append("b", {"x": 2})
        self.assertTrue(j.verify())
        j.entries[0].payload = '{"x": 999}'
        self.assertFalse(j.verify())

    def test_learner_bias(self):
        l = Learner()
        l.observe(Outcome("trend-scout", True))
        self.assertGreater(l.bias_of("trend-scout"), 0.5)


class TestLifecycle(unittest.TestCase):
    def test_full_cycle(self):
        bird = BlackBird(make_account())
        data = MarketData("BTCUSDT", 100_000.0, 99_000.0, "up")
        res = bird.run_cycle(data, 100_000.0, 100_050.0)
        self.assertTrue(res.journal_ok)
        self.assertIn("proposal", [e.kind for e in bird.journal.entries])

    def test_cycle_halted(self):
        acc = make_account()
        bird = BlackBird(acc)
        acc.halted = True
        res = bird.run_cycle(MarketData("BTC", 1, 1, "up"))
        self.assertFalse(res.decision.approved)
        self.assertIsNone(res.order)


if __name__ == "__main__":
    unittest.main()