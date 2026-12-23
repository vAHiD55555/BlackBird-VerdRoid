"""Tests for the free-rein model mode (paper only)."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from blackbird.live import model_free as mf
from blackbird.live.config import LiveConfig


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.cfg = LiveConfig(
            mode="paper", symbol="BTCUSDT", balance=1000.0,
            var_dir=self.tmp / "var", broker="paper", feed="synthetic",
            interval="60", klines=100, respect_market_session=False)
        self.cfg.ensure_dirs()
        self.summary = {
            "market": "crypto", "allowed_symbols": ["BTCUSDT", "ETHUSDT"],
            "equity": 985.0, "halted": False, "open_position": None,
            "symbols": [{"symbol": "BTCUSDT", "price": 100.0},
                        {"symbol": "ETHUSDT", "price": 50.0}],
        }

    def _env(self, **kw):
        env = {"BLACKBIRD_FREE_REIN": "1"}
        env.update(kw)
        return mock.patch.dict(os.environ, env, clear=False)


class TestValidate(unittest.TestCase):
    def _s(self):
        return {"allowed_symbols": ["BTCUSDT", "ETHUSDT"],
                "symbols": [{"symbol": "BTCUSDT", "price": 100.0}]}

    def test_good_buy(self):
        clean, err = mf.validate({"symbol": "BTCUSDT", "side": "BUY",
                                  "entry": 100.0, "stop": 95.0, "target": 112.0,
                                  "risk_pct": 0.5, "reason": "x"}, self._s())
        self.assertEqual(err, "")
        self.assertEqual(clean["side"], "BUY")

    def test_good_sell(self):
        clean, err = mf.validate({"symbol": "BTCUSDT", "side": "SELL",
                                  "entry": 100.0, "stop": 105.0, "target": 88.0,
                                  "risk_pct": 0.4}, self._s())
        self.assertEqual(err, "")

    def test_unknown_symbol(self):
        _, err = mf.validate({"symbol": "DOGEUSDT", "side": "BUY", "entry": 100.0,
                              "stop": 95.0, "target": 112.0, "risk_pct": 0.5}, self._s())
        self.assertEqual(err, "unknown_symbol")

    def test_entry_far_from_price(self):
        _, err = mf.validate({"symbol": "BTCUSDT", "side": "BUY", "entry": 200.0,
                              "stop": 195.0, "target": 220.0, "risk_pct": 0.5}, self._s())
        self.assertEqual(err, "entry_far_from_price")

    def test_stop_on_wrong_side(self):
        _, err = mf.validate({"symbol": "BTCUSDT", "side": "BUY", "entry": 100.0,
                              "stop": 101.0, "target": 112.0, "risk_pct": 0.5}, self._s())
        self.assertEqual(err, "wrong_side_stop_or_target")

    def test_target_below_cost(self):
        _, err = mf.validate({"symbol": "BTCUSDT", "side": "BUY", "entry": 100.0,
                              "stop": 95.0, "target": 100.1, "risk_pct": 0.5}, self._s())
        self.assertEqual(err, "target_below_cost")

    def test_risk_above_cap(self):
        _, err = mf.validate({"symbol": "BTCUSDT", "side": "BUY", "entry": 100.0,
                              "stop": 95.0, "target": 112.0, "risk_pct": 1.0}, self._s())
        self.assertEqual(err, "risk_above_cap")


class TestFlow(_Base):
    def _meta(self, data):
        return (data, {"ok": data is not None, "model": "gemma-4-31b-it",
                       "latency_ms": 10.0, "error": "" if data else "invalid_json"})

    def test_disabled_returns_none(self):
        with mock.patch.dict(os.environ, {"BLACKBIRD_FREE_REIN": "0"}, clear=False):
            prop, why = mf.propose(self.cfg, self.summary, transport=lambda m, p: (200, {}))
        self.assertIsNone(prop)
        self.assertEqual(why, "free_disabled")

    def test_trade_builds_proposal(self):
        trade = {"action": "TRADE", "symbol": "BTCUSDT", "side": "BUY",
                 "entry": 100.0, "stop": 95.0, "target": 112.0,
                 "risk_pct": 0.5, "reason": "breakout"}
        with self._env(), mock.patch.object(mf.go, "call_gemini_meta",
                                            return_value=self._meta(trade)):
            prop, why = mf.propose(self.cfg, self.summary)
        self.assertIsNotNone(prop)
        self.assertEqual(prop.scout, "model-free")
        self.assertEqual(prop.side.value, "BUY")
        self.assertEqual(prop.stop, 95.0)

    def test_no_trade_is_not_an_error(self):
        with self._env(), mock.patch.object(mf.go, "call_gemini_meta",
                                            return_value=self._meta({"action": "NO_TRADE"})):
            prop, why = mf.propose(self.cfg, self.summary)
        self.assertIsNone(prop)
        self.assertEqual(why, "free_no_trade")
        self.assertEqual(mf._load(self.cfg)["errors"], 0)

    def test_three_errors_stop_and_advisor_then_supervised(self):
        bad = {"action": "TRADE", "symbol": "BTCUSDT", "side": "BUY",
               "entry": 200.0, "stop": 195.0, "target": 220.0,
               "risk_pct": 0.5}
        with self._env(), \
                mock.patch.object(mf.go, "call_gemini_meta", return_value=self._meta(bad)), \
                mock.patch.object(mf, "_advisor_feedback", return_value="weak stop math"):
            for _ in range(2):
                prop, why = mf.propose(self.cfg, self.summary)
                self.assertIsNone(prop)
                self.assertTrue(why.startswith("free_error:"))
            self.assertEqual(mf._load(self.cfg)["mode"], "free_rein")
            prop, why = mf.propose(self.cfg, self.summary)
            self.assertIsNone(prop)
            st = mf._load(self.cfg)
            self.assertEqual(st["errors"], 3)
            self.assertEqual(st["mode"], "advisor_supervised")
            self.assertEqual(st["advisor_feedback"], "weak stop math")

    def test_advisor_review_gate(self):
        trade = {"action": "TRADE", "symbol": "BTCUSDT", "side": "SELL",
                 "entry": 100.0, "stop": 105.0, "target": 88.0,
                 "risk_pct": 0.4}
        with self._env():
            st = mf._load(self.cfg)
            st["mode"] = "advisor_supervised"
            mf._save(st, self.cfg)
            with mock.patch.object(mf.go, "call_gemini_meta", return_value=self._meta(trade)), \
                    mock.patch.object(mf, "_advisor_review", return_value=(False, "no")):
                prop, why = mf.propose(self.cfg, self.summary)
            self.assertIsNone(prop)
            self.assertEqual(why, "advisor_rejected")
            with mock.patch.object(mf.go, "call_gemini_meta", return_value=self._meta(trade)), \
                    mock.patch.object(mf, "_advisor_review", return_value=(True, "ok")):
                prop, why = mf.propose(self.cfg, self.summary)
            self.assertIsNotNone(prop)
            self.assertEqual(mf._load(self.cfg)["advisor_reviews"], 2)

    def test_three_wins_return_to_free(self):
        with self._env():
            st = mf._load(self.cfg)
            st["mode"] = "advisor_supervised"
            st["errors"] = 3
            mf._save(st, self.cfg)
            mf.record_outcome(self.cfg, 2.0)
            mf.record_outcome(self.cfg, 1.5)
            self.assertEqual(mf._load(self.cfg)["mode"], "advisor_supervised")
            mf.record_outcome(self.cfg, 3.0)
            st = mf._load(self.cfg)
            self.assertEqual(st["mode"], "free_rein")
            self.assertEqual(st["errors"], 0)
            self.assertEqual(st["consecutive_wins"], 0)

    def test_loss_resets_win_streak(self):
        with self._env():
            st = mf._load(self.cfg)
            st["mode"] = "advisor_supervised"
            mf._save(st, self.cfg)
            mf.record_outcome(self.cfg, 1.0)
            mf.record_outcome(self.cfg, 1.0)
            mf.record_outcome(self.cfg, -2.0)
            self.assertEqual(mf._load(self.cfg)["consecutive_wins"], 0)

    def test_separate_state_per_market(self):
        fx = LiveConfig(mode="paper", symbol="EURUSD", balance=100.0,
                        var_dir=self.tmp / "var", broker="forex_paper",
                        feed="frankfurter", interval="60", klines=100)
        self.assertEqual(mf.market_of(self.cfg), "crypto")
        self.assertEqual(mf.market_of(fx), "forex")
        self.assertNotEqual(mf.state_path(self.cfg), mf.state_path(fx))
        self.assertNotEqual(mf.journal_path(self.cfg), mf.journal_path(fx))

    def test_halted_or_open_position_skips(self):
        with self._env():
            s = dict(self.summary, halted=True)
            self.assertEqual(mf.propose(self.cfg, s)[1], "free_halted")
            s = dict(self.summary, open_position={"symbol": "BTCUSDT"})
            self.assertEqual(mf.propose(self.cfg, s)[1], "free_position_open")

    def test_pending_trade_and_history_recorded(self):
        trade = {"action": "TRADE", "symbol": "BTCUSDT", "side": "BUY",
                 "entry": 100.0, "stop": 95.0, "target": 112.0,
                 "risk_pct": 0.5, "reason": "breakout"}
        with self._env(), mock.patch.object(mf.go, "call_gemini_meta",
                                            return_value=self._meta(trade)), \
                mock.patch.object(mf, "_advisor_lessons", return_value=[]) :
            prop, _ = mf.propose(self.cfg, self.summary)
            self.assertIsNotNone(prop)
            self.assertEqual(mf._load(self.cfg)["pending_trade"]["side"], "BUY")
            st = mf.record_outcome(self.cfg, -1.25)
        self.assertIsNone(st["pending_trade"])
        self.assertEqual(st["closed_trades"], 1)
        h = st["history"][-1]
        self.assertEqual(h["symbol"], "BTCUSDT")
        self.assertEqual(h["side"], "BUY")
        self.assertEqual(h["reason"], "breakout")
        self.assertFalse(h["win"])
        self.assertEqual(st["loss_streak"], 1)

    def test_fallback_lessons_after_losses(self):
        with self._env(), mock.patch.object(mf, "_advisor_lessons", return_value=[]), \
                mock.patch.object(mf, "_self_lessons", return_value=[]):
            st = mf._load(self.cfg)
            st["pending_trade"] = {"symbol": "BTCUSDT", "side": "SELL", "reason": "x"}
            mf._save(st, self.cfg)
            mf.record_outcome(self.cfg, -1.0)
            st = mf._load(self.cfg)
            st["pending_trade"] = {"symbol": "BTCUSDT", "side": "SELL", "reason": "x"}
            mf._save(st, self.cfg)
            mf.record_outcome(self.cfg, -1.0)
            st = mf._load(self.cfg)
        self.assertTrue(st["lessons"])
        self.assertTrue(any("lost" in l.lower() for l in st["lessons"]))

    def test_lessons_appear_in_prompt(self):
        seen = {}

        def fake(prompt, **kw):
            seen["prompt"] = prompt
            return self._meta({"action": "NO_TRADE"})

        with self._env(), mock.patch.object(mf.go, "call_gemini_meta", side_effect=fake):
            st = mf._load(self.cfg)
            st["history"] = [{"symbol": "ETHUSDT", "side": "SELL", "win": False,
                              "pnl": -1.0, "reason": "rejection"}]
            st["lessons"] = ["Avoid shorting weak ETHUSDT bounces."]
            mf._save(st, self.cfg)
            mf.propose(self.cfg, self.summary)
        self.assertIn("LESSONS FROM YOUR OWN TRADES", seen["prompt"])
        self.assertIn("Avoid shorting weak ETHUSDT bounces.", seen["prompt"])
        self.assertIn("SELL ETHUSDT LOSS -1.00", seen["prompt"])

    def test_advisor_lessons_parsed_from_json_array(self):
        class _R(dict):
            pass

        fake_res = {"text": 'Here you go: ["Wait for a clean breakout.", "Skip late shorts."]'}
        with mock.patch("blackbird.live.event_advisor.call_workers_ai",
                        return_value=fake_res), \
                mock.patch("blackbird.live.event_advisor.active_model", return_value="m"):
            out = mf._advisor_lessons(self.cfg, [{"win": False, "pnl": -1.0}], [], "crypto")
        self.assertEqual(out, ["Wait for a clean breakout.", "Skip late shorts."])

    def test_training_flag_off_disables_learning(self):
        with self._env(BLACKBIRD_MODEL_TRAINING="0"):
            self.assertEqual(mf.build_training_text({"history": [{"win": True, "pnl": 1.0}]}), "")
            with mock.patch.object(mf, "_advisor_lessons") as m:
                st = mf.record_outcome(self.cfg, -1.0)
            m.assert_not_called()
            self.assertEqual(st["lessons"], [])

    def test_model_writes_its_own_lessons(self):
        with self._env(), \
                mock.patch.object(mf, "_self_lessons",
                                  return_value=["Wait for a clean breakout."]) as sm:
            st = mf.record_outcome(self.cfg, -1.0)
        sm.assert_called()
        self.assertEqual(st["lessons"], ["Wait for a clean breakout."])
        self.assertEqual(st["lessons_source"], "self")

    def test_memory_note_from_decision_is_saved(self):
        trade = {"action": "TRADE", "symbol": "BTCUSDT", "side": "BUY",
                 "entry": 100.0, "stop": 95.0, "target": 112.0,
                 "risk_pct": 0.5, "reason": "breakout",
                 "memory": "Do not buy into green vertical candles."}
        with self._env(), mock.patch.object(mf.go, "call_gemini_meta",
                                            return_value=self._meta(trade)):
            prop, _ = mf.propose(self.cfg, self.summary)
        self.assertIsNotNone(prop)
        st = mf._load(self.cfg)
        self.assertIn("Do not buy into green vertical candles.", st["lessons"])
        self.assertEqual(st["lessons_source"], "self_note"
                         )

    def test_self_lessons_parsed(self):
        with mock.patch.object(mf.go, "call_gemini_meta",
                               return_value=(
                                   {"lessons": ["a", "b", "a", "", "c", "d", "e", "f", "g"]},
                                   {"model": "m"})):
            out = mf._self_lessons(self.cfg, [{"win": False, "pnl": -1.0}], [], "crypto")
        self.assertEqual(out, ["a", "b", "c", "d", "e", "f"])


if __name__ == "__main__":
    unittest.main()
