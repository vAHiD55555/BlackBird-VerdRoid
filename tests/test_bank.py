"""تست‌های بانک استراتژی و پژوهشگر (داده‌محور)."""

import unittest

from blackbird.live.bank import StrategyBank
from blackbird.live.config import LiveConfig
from blackbird.live.researcher import Researcher
from blackbird.live.strategy import Strategy, default_params


def make_cfg(tmp_path=None):
    cfg = LiveConfig.from_env()
    if tmp_path is not None:
        from pathlib import Path
        cfg.var_dir = Path(tmp_path)
    cfg.feed = "synthetic"
    cfg.research_interval = 10.0
    cfg.research_candidates = 6
    cfg.promote_min_expectancy = 0.0
    cfg.promote_min_profit_factor = 0.0
    cfg.promote_min_trades = 1
    return cfg


class TestBank(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix="bbank_test_")
        self.cfg = make_cfg(self.tmp)
        self.bank = StrategyBank(self.cfg)

    def test_seeded_baseline_exists(self):
        self.assertGreaterEqual(self.bank.count(), 1)
        active = self.bank.active()
        self.assertGreaterEqual(len(active), 1)
        self.assertEqual(active[0].source, "seeded")

    def test_select_by_regime(self):
        s = self.bank.select("up")
        self.assertIsNotNone(s)
        self.assertTrue(s.is_usable)

    def test_add_and_retire(self):
        s = Strategy.new(name="t", kind="trend", regime="up",
                         params=default_params(), source="manual", status="active")
        self.bank.add(s)
        self.assertIsNotNone(self.bank.get(s.id))
        self.assertTrue(self.bank.retire(s.id))
        self.assertEqual(self.bank.get(s.id).status, "retired")
        self.assertFalse(self.bank.retire("does-not-exist"))

    def test_record_result_updates_stats(self):
        s = Strategy.new(name="t", kind="trend", regime="any",
                         params=default_params(), source="manual", status="active")
        self.bank.add(s)
        self.bank.record_result(s.id, 1.5, 50.0)
        self.bank.record_result(s.id, -1.0, -30.0)
        got = self.bank.get(s.id)
        self.assertEqual(got.stats.trades, 2)
        self.assertEqual(got.stats.wins, 1)
        self.assertAlmostEqual(got.stats.expectancy, 0.25)

    def test_bank_persists(self):
        s = Strategy.new(name="p", kind="range", regime="range",
                         params=default_params(), source="manual", status="active")
        self.bank.add(s)
        bank2 = StrategyBank(self.cfg)   # بارگذاری دوباره از دیسک
        self.assertIsNotNone(bank2.get(s.id))


class TestResearcher(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix="bbank_res_")
        self.cfg = make_cfg(self.tmp)
        self.res = Researcher(self.cfg)

    def test_candidates_generated(self):
        cands = self.res._candidates(5)
        self.assertEqual(len(cands), 5)
        for c in cands:
            self.assertEqual(c.status, "paper")
            self.assertTrue(c.params)

    def test_research_once_runs(self):
        cfg = self.cfg
        cfg.research_candidates = 4
        cfg.promote_min_expectancy = 0.0
        cfg.promote_min_profit_factor = 0.0
        cfg.promote_min_trades = 1
        out = self.res.research_once()
        self.assertIn("candidates", out)
        self.assertGreaterEqual(out["candidates"], 0)
        # بانک باید حداقل بذر مبنا را داشته باشد
        self.assertGreaterEqual(self.res.bank.count(), 1)


class TestIntegrationWithAlpha(unittest.TestCase):
    def test_alpha_uses_bank(self):
        import tempfile
        tmp = tempfile.mkdtemp(prefix="bbank_alpha_")
        cfg = make_cfg(tmp)
        from blackbird.cores.core_alpha import CoreAlpha
        alpha = CoreAlpha(cfg)
        self.assertIsNotNone(alpha.bank)
        prep = alpha.prepare()
        # prepare ممکن است بدون پیشنهاد برگردد، اما نباید بشکند
        if prep is not None:
            self.assertIn("strategy", prep)


if __name__ == "__main__":
    unittest.main()