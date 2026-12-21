"""Tests for the event-triggered model advisor (paper only, free models)."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from blackbird.live import event_advisor as ea
from blackbird.live.config import LiveConfig
from blackbird.live.costs import CostModel
from blackbird.live.feeds import Candle
from blackbird.live.rulebook import RuleConfig


def flat_candles(n=300, price=100.0):
    out = []
    for i in range(n):
        out.append(Candle(ts=1_700_000_000.0 + i * 3600, open=price,
                          high=price + 0.5, low=price - 0.5,
                          close=price, volume=10.0))
    return out


def breakout_candles():
    c = flat_candles(300)
    # bar 250: close breaks the prior 20-bar high
    c[250] = Candle(ts=c[250].ts, open=100.0, high=101.6, low=100.0,
                    close=101.5, volume=10.0)
    # bars after the event trend up so the locked target can be reached
    for j in range(251, 270):
        px = 101.5 + (j - 250) * 1.0
        c[j] = Candle(ts=c[j].ts, open=px - 0.8, high=px + 0.5,
                      low=px - 0.9, close=px, volume=10.0)
    # bars 251-260 are inside the cooldown and should not be events
    return c


def volume_candles():
    c = flat_candles(300)
    c[250] = Candle(ts=c[250].ts, open=100.0, high=100.5, low=99.5,
                    close=100.0, volume=80.0)  # 8x average volume
    return c


def fake_transport(text):
    def transport(model, payload):
        return {
            "success": True,
            "result": {
                "response": text,
                "usage": {"prompt_tokens": 120, "completion_tokens": 25,
                          "total_tokens": 145},
            },
        }
    return transport


class TestEventDetection(unittest.TestCase):
    def test_only_event_bars_trigger_and_not_every_candle(self):
        c = breakout_candles()
        events = ea.scan_events(c, symbol="BTCUSDT", timeframe="1H")
        self.assertTrue(events)
        self.assertEqual(events[0].index, 250)
        self.assertEqual(events[0].kind, ea.EVENT_BREAKOUT)
        self.assertEqual(events[0].rule_side, "BUY")
        # far fewer events than candles: event-driven, not per candle
        self.assertLess(len(events), len(c) // 5)
        self.assertNotIn(250, [])  # sanity

    def test_quiet_candles_make_no_event(self):
        c = flat_candles(300)
        self.assertEqual(ea.scan_events(c, symbol="BTCUSDT", timeframe="1H"), [])

    def test_volume_event_is_detected(self):
        events = ea.scan_events(volume_candles(), symbol="BTCUSDT", timeframe="1H")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, ea.EVENT_VOLUME)
        self.assertGreaterEqual(events[0].details["volume_ratio"], 2.0)

    def test_cooldown_blocks_back_to_back_events(self):
        c = breakout_candles()
        # force another event on the very next bar
        c[251] = Candle(ts=c[251].ts, open=101.5, high=104.0, low=101.0,
                        close=103.5, volume=90.0)
        events = ea.scan_events(c, symbol="BTCUSDT", timeframe="1H", cooldown_bars=6)
        self.assertEqual(events[0].index, 250)
        for a, b in zip(events, events[1:]):
            self.assertGreater(b.index - a.index, 6)

    def test_detect_uses_no_future_bars(self):
        c = breakout_candles()
        before = ea.scan_events(c[:251], symbol="BTCUSDT", timeframe="1H")
        after = ea.scan_events(c, symbol="BTCUSDT", timeframe="1H")
        self.assertEqual(before[0].as_dict(), after[0].as_dict())


class TestLockedRisk(unittest.TestCase):
    def test_stop_target_and_size_come_from_code(self):
        cfg = LiveConfig()
        rules = RuleConfig()
        plan = ea.locked_plan("BUY", 100.0, 2.0, cfg, rules, equity=10_000.0)
        self.assertAlmostEqual(plan.stop, 100.0 - rules.atr_mult * 2.0)
        self.assertAlmostEqual(plan.target, 100.0 + rules.rr * rules.atr_mult * 2.0)
        expected_qty = min(10_000.0 * cfg.risk_per_trade / (rules.atr_mult * 2.0),
                           10_000.0 * cfg.max_position_fraction / 100.0)
        self.assertAlmostEqual(plan.qty, expected_qty)
        # short mirrors the geometry
        short = ea.locked_plan("SELL", 100.0, 2.0, cfg, rules, equity=10_000.0)
        self.assertGreater(short.stop, 100.0)
        self.assertLess(short.target, 100.0)

    def test_model_cannot_change_stop_target_or_size(self):
        cfg = LiveConfig()
        rules = RuleConfig()
        c = breakout_candles()
        ev = ea.scan_events(c, symbol="BTCUSDT", timeframe="1H")[0]
        malicious = json.dumps({
            "side": "BUY", "reason": "strong breakout",
            "stop": 1.0, "target": 999999.0, "qty": 1000.0,
            "leverage": 100, "risk": 0.5,
        })
        with tempfile.TemporaryDirectory() as tmp:
            rec = ea.advise_event(
                ev, c, cfg=cfg, rules=rules,
                model="@cf/daily-co/phonellm-mini-alpha-2",
                transport=fake_transport(malicious),
                log_path=Path(tmp) / "calls.jsonl", write_log=False)
        expected = ea.locked_plan("BUY", ev.price, ev.atr, cfg, rules, cfg.balance)
        self.assertEqual(rec["locked"]["stop"], round(expected.stop, 6))
        self.assertEqual(rec["locked"]["target"], round(expected.target, 6))
        self.assertEqual(rec["locked"]["qty"], round(expected.qty, 8))
        self.assertEqual(rec["locked"]["locked_by"], "code")
        self.assertNotEqual(rec["locked"]["stop"], 1.0)
        self.assertNotEqual(rec["locked"]["target"], 999999.0)
        self.assertNotEqual(rec["locked"]["qty"], 1000.0)
        for key in ("stop", "target", "qty", "leverage", "risk"):
            self.assertIn(key, rec["proposal"]["ignored_fields"])
        # model only supplies direction and a short reason
        self.assertEqual(rec["proposal"]["side"], "BUY")
        self.assertEqual(rec["proposal"]["reason"], "strong breakout")

    def test_model_hold_means_no_trade(self):
        c = breakout_candles()
        ev = ea.scan_events(c, symbol="BTCUSDT", timeframe="1H")[0]
        rec = ea.advise_event(
            ev, c, model="@cf/daily-co/phonellm-mini-alpha-2",
            transport=fake_transport('{"side":"HOLD","reason":"weak"}'),
            write_log=False)
        self.assertFalse(rec["accepted"])
        self.assertEqual(rec["decision"], "NO_TRADE")
        self.assertEqual(rec["reason_code"], "model_hold")


class TestCostGateAndFreeModels(unittest.TestCase):
    def test_gate_rejects_when_expected_profit_not_above_cost(self):
        cfg = LiveConfig()
        costs = CostModel.from_config(cfg)
        tight = ea.LockedPlan(side="BUY", entry=100.0, stop=99.99, target=100.02,
                              qty=1.0, risk_amount=1.0, risk_per_unit=0.01,
                              stop_distance=0.01, rr=2.0)
        g = ea.cost_gate(tight, costs)
        self.assertFalse(g["passed"])
        self.assertLessEqual(g["expected_profit"], g["round_trip_cost"])

    def test_gate_accepts_normal_locked_geometry(self):
        cfg = LiveConfig()
        costs = CostModel.from_config(cfg)
        plan = ea.locked_plan("BUY", 100.0, 2.0, cfg, RuleConfig())
        g = ea.cost_gate(plan, costs)
        self.assertTrue(g["passed"])
        self.assertGreater(g["expected_profit"], g["round_trip_cost"])

    def test_gate_rejection_blocks_trade(self):
        cfg = LiveConfig()
        rules = RuleConfig()
        c = breakout_candles()
        ev = ea.scan_events(c, symbol="BTCUSDT", timeframe="1H")[0]
        # huge slippage makes every trade fail the cost gate
        expensive = CostModel(maker_fee=0.01, taker_fee=0.01, slippage=0.02)
        rec = ea.advise_event(
            ev, c, cfg=cfg, costs=expensive, rules=rules,
            model="@cf/daily-co/phonellm-mini-alpha-2",
            transport=fake_transport('{"side":"BUY","reason":"breakout"}'),
            write_log=False)
        self.assertFalse(rec["accepted"])
        self.assertEqual(rec["reason_code"], "cost_gate")
        self.assertFalse(rec["gate"]["passed"])

    def test_only_free_models_allowed(self):
        for free in ea.FREE_MODELS:
            self.assertEqual(ea.validate_model(free), free)
        with self.assertRaises(ValueError):
            ea.validate_model("@cf/openai/gpt-oss-120b")
        with self.assertRaises(ValueError):
            ea.call_workers_ai("@cf/zai-org/glm-5.3", [], transport=fake_transport("{}"))

    def test_active_model_reads_tested_selection_and_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "selection.json"
            p.write_text(json.dumps({"active_model": "@cf/ibm-granite/granite-4.0-h-micro",
                                     "reason_fa": "test"}), encoding="utf-8")
            with mock.patch.object(ea, "selection_path", return_value=p):
                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("BLACKBIRD_MODEL_ADVISOR_MODEL", None)
                    self.assertEqual(ea.active_model(), "@cf/ibm-granite/granite-4.0-h-micro")
                    payload = ea.model_selection_payload()
                    self.assertTrue(payload["free_only"])
                    self.assertEqual(payload["active_model"], "@cf/ibm-granite/granite-4.0-h-micro")


class TestJsonlLoggingAndReplay(unittest.TestCase):
    def test_live_log_path_is_separate_from_replay(self):
        import os as _os
        self.assertNotEqual(ea.live_log_path(), ea.default_log_path())
        self.assertTrue(str(ea.live_log_path()).endswith("live_calls.jsonl"))

    def test_advise_event_tags_source_field(self):
        c = breakout_candles()
        ev = ea.scan_events(c, symbol="BTCUSDT", timeframe="1H")[0]
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "calls.jsonl"
            rec = ea.advise_event(
                ev, c, model="@cf/daily-co/phonellm-mini-alpha-2",
                transport=lambda m, p: {"ok": True, "model": "@cf/daily-co/phonellm-mini-alpha-2", "latency_ms": 200.0, "text": "{\"side\":\"BUY\",\"reason\":\"breakout\"}", "tokens": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}},
                log_path=log, write_log=True, source="live")
            self.assertEqual(rec["source"], "live")
            item = json.loads(log.read_text(encoding="utf-8").strip())
            self.assertEqual(item["source"], "live")

    def test_replay_records_tagged_as_replay(self):
        c = breakout_candles()
        ev = ea.scan_events(c, symbol="BTCUSDT", timeframe="1H")[0]
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "replay.jsonl"
            rec = ea.advise_event(
                ev, c, model="@cf/daily-co/phonellm-mini-alpha-2",
                transport=lambda m, p: {"ok": True, "model": "@cf/daily-co/phonellm-mini-alpha-2", "latency_ms": 200.0, "text": "{\"side\":\"BUY\",\"reason\":\"breakout\"}", "tokens": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}},
                log_path=log, write_log=True, source="replay")
            self.assertEqual(rec["source"], "replay")

    def test_each_call_is_one_jsonl_line_with_required_fields(self):
        c = breakout_candles()
        ev = ea.scan_events(c, symbol="BTCUSDT", timeframe="1H")[0]
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "calls.jsonl"
            rec = ea.advise_event(
                ev, c, model="@cf/daily-co/phonellm-mini-alpha-2",
                transport=fake_transport('{"side":"BUY","reason":"breakout above range"}'),
                log_path=log, write_log=True)
            lines = log.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1)
            item = json.loads(lines[0])
            for key in ("ts", "model", "latency_ms", "tokens", "event",
                        "proposal", "outcome"):
                self.assertIn(key, item)
            self.assertEqual(item["model"], "@cf/daily-co/phonellm-mini-alpha-2")
            self.assertEqual(item["event"]["kind"], ea.EVENT_BREAKOUT)
            self.assertEqual(item["proposal"]["side"], "BUY")
            self.assertGreater(item["tokens"]["total_tokens"], 0)
            self.assertEqual(len(ea.load_calls(log)), 1)

    def test_replay_writes_outcome_and_compares_model_with_rule(self):
        c = breakout_candles()
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "calls.jsonl"
            report = ea.run_replay(
                {"BTCUSDT": c}, timeframe="1H",
                model="@cf/daily-co/phonellm-mini-alpha-2",
                max_events=5, log_path=log, write_log=True,
                transport=fake_transport('{"side":"BUY","reason":"momentum breakout"}'))
            calls = ea.load_calls(log)
            self.assertGreaterEqual(len(calls), 1)
            self.assertEqual(len(calls), report["calls"])
            for call in calls:
                self.assertIsNotNone(call["outcome"])
                self.assertIn("model_trade", call["outcome"])
                self.assertIn("rule_trade", call["outcome"])
            for key in ("model_strategy", "rule_strategy", "difference", "better"):
                self.assertIn(key, report)
            for key in ("net", "fees", "trades", "win_rate_pct"):
                self.assertIn(key, report["model_strategy"])
                self.assertIn(key, report["rule_strategy"])
            self.assertEqual(report["free_only"], True)
            self.assertIn(report["model"], ea.FREE_MODELS)
            # event-driven: calls are far fewer than candles
            self.assertLess(report["calls"], len(c))

    def test_replay_model_can_be_worse_than_rule_honestly(self):
        c = breakout_candles()
        # model says SELL on a BUY breakout and the market rises -> loses
        report = ea.run_replay(
            {"BTCUSDT": c}, timeframe="1H",
            model="@cf/daily-co/phonellm-mini-alpha-2",
            max_events=5, write_log=False,
            transport=fake_transport('{"side":"SELL","reason":"contrarian"}'))
        self.assertEqual(report["better"], "rule")
        self.assertLess(report["model_strategy"]["net"], report["rule_strategy"]["net"])


class TestAdvisorDashboard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from blackbird import server
        cls.server = server
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)

    def request(self, method, path, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        try:
            payload = json.loads(data.decode("utf-8")) if data else {}
        except json.JSONDecodeError:
            payload = {"_raw": data.decode("utf-8", "replace")}
        result = (response.status, dict(response.getheaders()), payload)
        conn.close()
        return result

    def cookie(self):
        sess = self.server.ACCESS.create_session(
            "advisor-perf@blackbird.ir", "Advisor", "", "sub-advisor-perf", "user")
        return {"Cookie": f"bb_session={sess.token}"}

    def test_advisor_payload_reads_live_log(self):
        import os as _os
        with tempfile.TemporaryDirectory() as tmp:
            live = Path(tmp) / "live_calls.jsonl"
            rec = {
                "ts": "2026-01-01T00:00:00Z", "ts_epoch": 1.0, "mode": "paper",
                "source": "live", "model": "@cf/ibm-granite/granite-4.0-h-micro",
                "latency_ms": 100.0, "tokens": {"total_tokens": 50},
                "symbol": "BTCUSDT", "decision": "BUY", "accepted": True,
                "reason_code": "accepted", "proposal": {"side": "BUY", "reason": "breakout"},
                "gate": {"passed": True}, "event": {"kind": "level_breakout"},
            }
            live.write_text(json.dumps(rec) + "\n", encoding="utf-8")
            with mock.patch.dict(_os.environ, {"BLACKBIRD_MODEL_ADVISOR_LIVE_LOG": str(live)}, clear=False):
                payload = ea.advisor_payload()
                self.assertEqual(payload["calls"], 1)
                self.assertIsNotNone(payload["last_call"])
                self.assertEqual(payload["last_call"]["decision"], "BUY")

    def test_advisor_api_requires_auth_and_reports_active_model(self):
        status, _, _ = self.request("GET", "/api/model/advisor")
        self.assertEqual(status, 401)

        status, _, body = self.request("GET", "/api/model/advisor", headers=self.cookie())
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertIn(body["active_model"], ea.FREE_MODELS)
        self.assertTrue(body["free_only"])
        self.assertIn("replay", body)
        self.assertIn("last_call", body)

    def test_performance_page_shows_advisor_model_without_secrets(self):
        status, _, page = self.request("GET", "/performance", headers=self.cookie())
        self.assertEqual(status, 200)
        html = page.get("_raw", "")
        self.assertIn("مشاور مدل روی رویداد", html)
        self.assertIn("advisorSection", html)
        self.assertIn("/static/model_advisor.js", html)
        self.assertNotIn("CLOUDFLARE_API_TOKEN", html)
        self.assertNotIn("blackbird-ai-router", html)

        status, _, mobile = self.request("GET", "/mobile")
        self.assertEqual(status, 200)
        mhtml = mobile.get("_raw", "")
        self.assertIn("advisorSection", mhtml)
        self.assertIn("/static/model_advisor.js", mhtml)


if __name__ == "__main__":
    unittest.main()
