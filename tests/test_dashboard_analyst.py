"""Tests for dashboard AI visibility, data fixes, forwarder, analyst sidecar
and the layout-hint whitelist."""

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

from blackbird.live import ai_activity, analyst_client, analyst_forward
from blackbird.live import gemini_onduty as go
from blackbird.live import model_free as mf
from blackbird.live import performance
from services.dashboard_analyst import analyst as svc
from services.dashboard_analyst import layout as svc_layout
from services.dashboard_analyst.app import make_handler


def _ok(obj):
    text = obj if isinstance(obj, str) else json.dumps(obj)
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.var = self.tmp / "var"
        (self.var / "journal").mkdir(parents=True, exist_ok=True)
        self.cfg = type("Cfg", (), {"var_dir": self.var, "mode": "paper",
                                    "broker": "paper", "symbol": "BTCUSDT"})()
        self.journal = self.var / "journal" / "gemini_onduty.jsonl"
        self.state = self.var / "journal" / "gemini_onduty_state.json"
        self.env_base = {
            "BLACKBIRD_GEMINI_ONDUTY": "1", "GEMINI_API_KEY": "k",
            "BLACKBIRD_GEMINI_ONDUTY_MIN_INTERVAL": "0",
            "BLACKBIRD_GEMINI_ONDUTY_DAILY_CAP": "100",
            "BLACKBIRD_GEMINI_ONDUTY_BACKOFF": "0",
            "BLACKBIRD_GEMINI_ONDUTY_JOURNAL": str(self.journal),
            "BLACKBIRD_GEMINI_ONDUTY_STATE": str(self.state),
        }
        self.proposal = {"scout": "c", "side": "BUY", "symbol": "BTCUSDT",
                         "entry": 100.0, "stop": 98.0, "target": 104.0}
        self.summary = {"mode": "paper", "active_symbol": "BTCUSDT",
                        "equity": 1000.0, "halted": False}

    def env(self, **kw):
        e = dict(self.env_base)
        e.update(kw)
        return mock.patch.dict(os.environ, e, clear=False)


class VisibilityTests(Base):
    def _seed(self):
        answers = iter([
            {"watch": "NOTE", "note": "wide", "confidence": 0.9},
            {"watch": "QUIET", "note": "ok", "confidence": 0.8},
            {"verdict": "ALLOW", "reason": "fine", "confidence": 0.7},
            {"verdict": "VETO", "reason": "bad", "confidence": 0.9},
        ])
        now = time.time() - 30

        def transport(model, payload):
            try:
                return 200, _ok(next(answers))
            except StopIteration:
                return 503, {"error": "down"}

        def fake_post(model, payload, key=None, timeout=None):
            return transport(model, payload)

        with self.env(), mock.patch.object(go, "_http_post", side_effect=fake_post):
            go.watch_check(self.cfg, self.summary, transport=transport, now=now)
            go.watch_check(self.cfg, self.summary, transport=transport, now=now + 1)
            go.veto_check(self.cfg, self.proposal, self.summary, now=now + 2)
            go.veto_check(self.cfg, self.proposal, self.summary, now=now + 3)
            go.watch_check(self.cfg, self.summary, transport=transport, now=now + 4)
        live = self.tmp / "live_calls.jsonl"
        live.write_text(json.dumps({
            "ts": "2026-12-24T00:03:07Z", "ts_epoch": now + 5, "source": "shadow",
            "model": "@cf/daily-co/phonellm-mini-alpha-2",
            "latency_ms": 1000.0, "tokens": {"total_tokens": 30},
            "symbol": "SOLUSDT", "decision": "HOLD", "reason_code": "shadow_only",
            "proposal": {"side": "HOLD", "reason": "wait"},
            "event": {"kind": "level_breakout"},
        }) + "\n", encoding="utf-8")
        hist = [{"pnl": -1.0, "win": False, "symbol": "BTCUSDT", "side": "BUY"} for _ in range(4)]
        hist += [{"pnl": -1.0, "win": False, "symbol": "SUIUSDT", "side": "SELL"} for _ in range(3)]
        hist.append({"pnl": -2.0, "win": False, "symbol": "BTCUSDT"})
        mf_state = self.var / "journal" / "model_free_crypto.json"
        mf_state.write_text(json.dumps({
            "mode": "free_rein", "closed_trades": 8, "loss_streak": 8,
            "history": hist, "lessons": ["a", "b", "c", "d", "e", "f"],
            "lessons_source": "self_note"}), encoding="utf-8")
        (self.var / "engine_status.json").write_text(json.dumps({
            "gemini_onduty": {"enabled": True, "calls_today": 24, "daily_cap": 1200},
            "model_free": {"enabled": False}}), encoding="utf-8")
        env = {"BLACKBIRD_MODEL_ADVISOR_LIVE_LOG": str(live),
               "BLACKBIRD_GEMINI_ONDUTY_DAILY_CAP": "100",
               "BLACKBIRD_MODEL_ADVISOR": "1",
               "BLACKBIRD_FREE_REIN_STATE": str(mf_state),
               "BLACKBIRD_FREE_REIN": "0"}
        router = {"ok": True, "errors": {}, "stats": {"on_duty_seconds": 0},
                  "logs": {"logs": []}, "quality": None}
        with mock.patch.dict(os.environ, env, clear=False):
            duty = performance.model_on_duty_payload(self.cfg, now=now + 6, router=router)
            perf = performance.build_performance(
                self.cfg, now=now + 6, router=router, write_snapshot=False)
        return duty, perf, now

    def test_gemini_and_advisor_in_onduty_and_ai_vs_system(self):
        duty, perf, now = self._seed()
        gem = duty["gemini_onduty"]
        self.assertEqual((gem["veto_allow"], gem["veto_veto"]), (1, 1))
        self.assertEqual((gem["watch_note"], gem["watch_quiet"], gem["watch_errors"]), (1, 1, 1))
        self.assertEqual((gem["calls_today"], gem["daily_cap"]), (5, 100))
        self.assertEqual(gem["state"], "active")
        self.assertIn("gemini_onduty", duty["live_lanes"])
        adv = duty["model_advisor"]
        self.assertEqual(adv["calls"], 1)
        self.assertEqual(adv["active_model"], "@cf/daily-co/phonellm-mini-alpha-2")
        self.assertEqual(adv["last_call_ts"], now + 5)
        self.assertEqual(len(adv["free_models"]), 3)
        self.assertEqual(len(adv["recent_calls"]), 1)
        self.assertEqual(duty["state"], "active")
        free = duty["model_free"]
        self.assertIs(free["enabled"], False)
        self.assertEqual(free["closed_trades"], 8)
        self.assertEqual(free["record"]["n"], 8)
        self.assertEqual(free["record"]["by_side_sum"], 8)
        self.assertEqual(sum(v["n"] for v in free["record"]["by_side"].values()), 8)
        self.assertEqual(free["lessons_count"], 6)

        cmp = perf["ai_vs_system"]
        act = cmp["ai_activity"]
        self.assertEqual(act["gemini_onduty"]["decisions_total"], 2)
        self.assertEqual(act["gemini_onduty"]["watch_total"], 3)
        self.assertIsNotNone(act["gemini_onduty"]["last_activity_iso"])
        self.assertEqual(act["model_advisor"]["calls"], 1)
        self.assertEqual(act["model_advisor"]["last_call_ts"], now + 5)
        self.assertIs(act["model_free"]["enabled"], False)
        self.assertEqual(act["model_free"]["closed_trades"], 8)
        services = {s["id"]: s for s in act["services"]}
        self.assertEqual(services["gemini_onduty"]["veto"], 1)
        self.assertEqual(services["gemini_onduty"]["allow"], 1)
        self.assertEqual(services["model_advisor"]["calls"], 1)
        self.assertIn("window_fa", services["gemini_onduty"])
        self.assertIn("attribution", cmp)
        self.assertEqual(cmp["ai_assisted"]["trades"], 0)
        self.assertEqual(cmp["system_only"]["trades"], 0)

    def test_trade_attribution_rule_is_honest(self):
        t0 = time.time() - 5000
        trades = [
            {"id": "m1", "symbol": "BTCUSDT", "side": "BUY", "qty": 1.0, "entry": 100.0,
             "exit": 101.0, "opened": t0, "closed": t0 + 600, "pnl": 1.0, "fee": 0.1,
             "reason": "target", "scout": "model-free", "rationale": "model free-rein"},
            {"id": "s1", "symbol": "ETHUSDT", "side": "SELL", "qty": 1.0, "entry": 100.0,
             "exit": 99.0, "opened": t0 + 1000, "closed": t0 + 1600, "pnl": 1.0,
             "fee": 0.1, "reason": "target"},
        ]
        (self.var / "trades.jsonl").write_text(
            "\n".join(json.dumps(t) for t in trades) + "\n", encoding="utf-8")
        router = {"ok": True, "errors": {}, "stats": {"on_duty_seconds": 0},
                  "logs": {"logs": []}, "quality": None}
        perf = performance.build_performance(
            self.cfg, now=t0 + 2000, router=router, write_snapshot=False)
        cmp = perf["ai_vs_system"]
        self.assertEqual(cmp["ai_assisted"]["trades"], 1)
        self.assertEqual(cmp["system_only"]["trades"], 1)
        self.assertEqual(cmp["attribution"]["trades_by_rule"]["model_originated"], 1)


class CounterTests(Base):
    def test_quiet_and_errors_journaled_and_counters_match_journal(self):
        answers = iter([
            {"watch": "QUIET", "note": "ok", "confidence": 0.5},
            {"watch": "NOTE", "note": "wide", "confidence": 0.9},
            {"watch": "NOTE", "note": "again", "confidence": 0.9},
        ])

        def transport(model, payload):
            try:
                return 200, _ok(next(answers))
            except StopIteration:
                return 0, {"error": "network down"}

        def fake_post(model, payload, key=None, timeout=None):
            return transport(model, payload)

        now = time.time() - 30
        with self.env(), mock.patch.object(go, "_http_post", side_effect=fake_post):
            go.watch_check(self.cfg, self.summary, transport=transport, now=now)
            go.watch_check(self.cfg, self.summary, transport=transport, now=now + 1)
            go.watch_check(self.cfg, self.summary, transport=transport, now=now + 2)
            go.watch_check(self.cfg, self.summary, transport=transport, now=now + 3)
            go.veto_check(self.cfg, self.proposal, self.summary, now=now + 4)
            status = go.status_payload(self.cfg)
        rows = [json.loads(x) for x in self.journal.read_text().splitlines() if x.strip()]
        kinds = [r["kind"] for r in rows]
        self.assertEqual((kinds.count("watch"), kinds.count("watch_error"), kinds.count("veto")), (3, 1, 1))
        expect = {
            "watch_quiet": sum(1 for r in rows if r["kind"] == "watch" and r.get("watch") == "QUIET"),
            "watch_note": sum(1 for r in rows if r["kind"] == "watch" and r.get("watch") == "NOTE"),
            "watch_errors": sum(1 for r in rows if r["kind"] == "watch_error"),
            "veto_allow": sum(1 for r in rows if r["kind"] == "veto" and r.get("verdict") == "ALLOW"),
            "veto_veto": sum(1 for r in rows if r["kind"] == "veto" and r.get("verdict") == "VETO"),
        }
        for key, val in expect.items():
            self.assertEqual(status[key], val, key)
            self.assertEqual(status["counters_window"][key], "lifetime")
        self.assertEqual(status["counters_source"], "journal")
        self.assertEqual(status["calls_today"], 5)
        self.assertEqual(status["today"]["window"], "today")
        self.assertIn("۰۳:۳۰", status["today"]["resets_fa"])
        self.assertEqual(status["lifetime"]["source"], "journal")
        for r in rows:
            self.assertNotIn("GEMINI_API_KEY", json.dumps(r))

    def test_legacy_state_counters_absorbed_once_as_baseline(self):
        self.journal.write_text(json.dumps({
            "time": "2026-12-23T01:00:00Z", "kind": "watch",
            "watch": "NOTE", "reason": "legacy note"}) + "\n", encoding="utf-8")
        self.state.write_text(json.dumps({
            "day": "2026-12-24", "calls_today": 5, "watch_quiet": 10,
            "watch_note": 4, "watch_errors": 2, "veto_allow": 3, "veto_veto": 1,
            "last_watch": None, "last_note": None, "last_veto": None}), encoding="utf-8")
        with self.env():
            first = go.status_payload(self.cfg)
            second = go.status_payload(self.cfg)
        self.assertEqual((first["watch_quiet"], first["watch_note"], first["watch_errors"]), (10, 4, 2))
        self.assertEqual((first["veto_allow"], first["veto_veto"]), (3, 1))
        self.assertEqual((second["watch_quiet"], second["watch_note"]), (10, 4))
        rows = [json.loads(x) for x in self.journal.read_text().splitlines() if x.strip()]
        self.assertEqual(sum(1 for r in rows if r.get("kind") == "baseline"), 1)

    def test_by_side_sums_to_n_when_one_trade_has_no_side(self):
        hist = [
            {"pnl": -1.0, "win": False, "symbol": "BTCUSDT", "side": "BUY"},
            {"pnl": -1.0, "win": False, "symbol": "BTCUSDT", "side": "BUY"},
            {"pnl": -1.0, "win": False, "symbol": "SUIUSDT", "side": "SELL"},
            {"pnl": -2.0, "win": False, "symbol": "BTCUSDT"},
        ]
        rec = mf._record_stats(hist)
        self.assertEqual(rec["n"], 4)
        self.assertEqual(rec["by_side_sum"], 4)
        self.assertEqual(sum(v["n"] for v in rec["by_side"].values()), 4)
        self.assertIn("UNKNOWN", rec["by_side"])


class AdvisorFreshnessTests(Base):
    def test_advisor_payload_fresh_every_call(self):
        live = self.tmp / "live_calls.jsonl"
        t0 = time.time() - 100

        def row(i):
            return {"ts": "2026-12-24T00:00:%02dZ" % i, "ts_epoch": t0 + i,
                    "source": "shadow", "model": "@cf/ibm-granite/granite-4.0-h-micro",
                    "latency_ms": 100.0, "tokens": {"total_tokens": 10},
                    "symbol": "BTCUSDT", "decision": "HOLD", "reason_code": "shadow_only",
                    "proposal": {"side": "HOLD", "reason": "wait"},
                    "event": {"kind": "level_breakout"}}

        live.write_text(json.dumps(row(1)) + "\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"BLACKBIRD_MODEL_ADVISOR_LIVE_LOG": str(live)}, clear=False):
            first = ai_activity.advisor_dashboard_status(self.cfg, now=t0 + 10)
            with live.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row(2)) + "\n")
            second = ai_activity.advisor_dashboard_status(self.cfg, now=t0 + 11)
        self.assertEqual(first["calls"], 1)
        self.assertEqual(second["calls"], 2)
        self.assertEqual(second["last_call_ts"], t0 + 2)
        self.assertIsNotNone(second["last_call_iso"])
        self.assertGreaterEqual(second["last_call_age_sec"], 0)
        self.assertEqual(second["free_models"], [
            "@cf/ibm-granite/granite-4.0-h-micro",
            "@cf/daily-co/phonellm-mini-alpha-2",
            "@cf/mistral/mistral-7b-instruct-v0.2-lora"])
        self.assertEqual(len(second["recent_calls"]), 2)
        self.assertEqual(second["state"], "active")
        self.assertIn("generated_at", second)


class ForwarderTests(Base):
    def tearDown(self):
        analyst_forward.reset_for_tests()

    def test_disabled_is_noop(self):
        with mock.patch.dict(os.environ, {"BLACKBIRD_ANALYST_URL": ""}, clear=False):
            self.assertFalse(analyst_forward.enabled())
            self.assertFalse(analyst_forward.forward_event("trade_closed", {"pnl": 1.0}))

    def test_failure_never_blocks_and_queue_is_bounded(self):
        calls = []

        def slow_fail(event):
            calls.append(event)
            time.sleep(0.3)
            return False

        stream = self.tmp / "stream.jsonl"
        with mock.patch.dict(os.environ, {
            "BLACKBIRD_ANALYST_URL": "http://127.0.0.1:1",
            "BLACKBIRD_ANALYST_SECRET": "s",
            "BLACKBIRD_ANALYST_TIMEOUT": "0.2",
            "BLACKBIRD_LOG_STREAM_PATH": str(stream)}, clear=False), \
                mock.patch.object(analyst_forward, "_SENDER", slow_fail):
            started = time.time()
            results = [analyst_forward.forward_event("watch_note", {"i": i})
                       for i in range(analyst_forward.MAX_QUEUE + 40)]
            elapsed = time.time() - started
        self.assertLess(elapsed, 0.5)
        self.assertTrue(any(results))
        self.assertFalse(all(results))
        self.assertLessEqual(len(calls), analyst_forward.MAX_QUEUE + 2)

    def test_unreachable_url_drops_without_raising(self):
        with mock.patch.dict(os.environ, {
            "BLACKBIRD_ANALYST_URL": "http://127.0.0.1:1",
            "BLACKBIRD_ANALYST_SECRET": "s",
            "BLACKBIRD_ANALYST_TIMEOUT": "0.1"}, clear=False):
            self.assertTrue(analyst_forward.forward_event("trade_opened", {"symbol": "BTCUSDT"}))
            analyst_forward.drain(2.0)


class SidecarTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = svc.Store(Path(self._tmp.name))
        self.store.append_events([
            {"ts": 1000.0, "kind": "trade_closed", "data": {"symbol": "BTCUSDT", "pnl": 2.5}},
            {"ts": 1001.0, "kind": "proposal_vetoed", "data": {"symbol": "ETHUSDT"}},
            {"ts": 1002.0, "kind": "watch_error", "data": {"error": "timeout"}},
            {"ts": 1003.0, "kind": "advisor_call", "data": {"model": "m"}},
        ], now=2000.0)

    def test_batch_parse_and_persist(self):
        reply = json.dumps({
            "summary_fa": "یک معامله بسته شد و یک پیشنهاد وتو شد.",
            "highlights_fa": ["سود ۲.۵ دلار", "یک خطای شبکه"],
            "layout": {"panels": [
                {"id": "analyst", "order": 0, "visible": True, "size": "lg"},
                {"id": "onduty", "order": 1, "visible": True, "size": "md"},
            ], "reason_fa": "خطا دیده شد"}}, ensure_ascii=False)

        def transport(model, prompt):
            self.assertIn("BTCUSDT", prompt)
            return 200, reply

        rec = svc.run_batch(self.store, transport=transport, chain=["free-model"], now=3000.0)
        self.assertEqual((rec["source"], rec["model"]), ("model", "free-model"))
        self.assertIn("وتو", rec["summary_fa"])
        self.assertEqual(len(rec["highlights_fa"]), 2)
        self.assertEqual(rec["layout"]["panels"][0]["id"], "analyst")
        self.assertEqual(rec["layout"]["panels"][0]["size"], "lg")
        self.assertFalse(rec["layout_rejected"])
        self.assertEqual(self.store.get_cursor(), 4)
        payload = svc.dashboard_payload(self.store, now=3001.0)
        self.assertEqual(len(payload["interpretations"]), 1)
        self.assertEqual(payload["layout"]["panels"][0]["id"], "analyst")
        self.assertIsNone(svc.run_batch(self.store, transport=transport, now=3002.0))

    def test_fallback_when_model_fails_or_no_key(self):
        def broken(model, prompt):
            raise RuntimeError("network down")

        rec = svc.run_batch(self.store, transport=broken, chain=["m1", "m2"], now=3001.0)
        self.assertEqual(rec["source"], "fallback")
        self.assertIsNone(rec["model"])
        self.assertIn("معامله", rec["summary_fa"])
        self.assertIn("خطا", rec["summary_fa"])
        self.assertEqual(rec["counts"]["trade_closed"], 1)
        self.assertEqual(rec["counts"]["watch_error"], 1)
        self.assertIsNotNone(svc_layout.sanitize_layout_hint(rec["layout"]))

        store2 = svc.Store(Path(self._tmp.name) / "second")
        store2.append_events([{"ts": 1.0, "kind": "watch_note", "data": {"symbol": "BTCUSDT"}}])
        with mock.patch.dict(os.environ, {
            "ANALYST_LLM_URL": "", "ANALYST_LLM_KEY": "",
            "ANALYST_CF_ACCOUNT_ID": "", "ANALYST_CF_API_TOKEN": "",
            "CLOUDFLARE_API_TOKEN": ""}, clear=False):
            rec2 = svc.run_batch(store2, now=3000.0)
        self.assertEqual(rec2["source"], "fallback")
        self.assertEqual(rec2["events_count"], 1)

    def test_plain_prose_answer_is_model_summary(self):
        store2 = svc.Store(Path(self._tmp.name) / "prose")
        store2.append_events([{"ts": 1.0, "kind": "watch_note", "data": {"symbol": "BTCUSDT"}}])
        rec = svc.run_batch(store2, transport=lambda m, p: (200, "وضعیت عادی است."), now=3000.0)
        self.assertEqual(rec["source"], "model")
        self.assertIn("عادی", rec["summary_fa"])

    def test_bad_model_layout_is_rejected_but_summary_kept(self):
        reply = json.dumps({
            "summary_fa": "وضعیت عادی است.",
            "layout": {"panels": [{"id": "evil-panel", "order": 0, "visible": True, "size": "md"}]}},
            ensure_ascii=False)
        rec = svc.interpret_batch(self.store.read_events(), transport=lambda m, p: (200, reply), now=3000.0)
        self.assertEqual(rec["source"], "model")
        self.assertTrue(rec["layout_rejected"])
        self.assertIsNone(rec["layout"])

    def test_layout_whitelist_rejects_bad_input(self):
        good = {"panels": [
            {"id": "onduty", "order": 2, "visible": True, "size": "md"},
            {"id": "analyst", "order": 0, "visible": True, "size": "lg"},
        ], "reason_fa": "دلیل"}
        for sanitize in (svc_layout.sanitize_layout_hint, analyst_client.sanitize_layout_hint):
            out = sanitize(good)
            self.assertIsNotNone(out)
            self.assertEqual([p["id"] for p in out["panels"]], ["analyst", "onduty"])
            bad = [
                None, [], "x", {}, {"panels": []},
                {"panels": [{"id": "evil", "order": 0, "visible": True, "size": "md"}]},
                {"panels": [{"id": "hero", "order": -1, "visible": True, "size": "md"}]},
                {"panels": [{"id": "hero", "order": 101, "visible": True, "size": "md"}]},
                {"panels": [{"id": "hero", "order": True, "visible": True, "size": "md"}]},
                {"panels": [{"id": "hero", "order": 0, "visible": "yes", "size": "md"}]},
                {"panels": [{"id": "hero", "order": 0, "visible": True, "size": "huge"}]},
                {"panels": [{"id": "hero", "order": 0, "visible": True, "size": "md", "color": "#ff0000"}]},
                {"panels": [{"id": "hero", "order": 0, "visible": True, "size": "md"},
                            {"id": "hero", "order": 1, "visible": True, "size": "md"}]},
                {"panels": [{"id": "hero", "order": 0, "visible": True, "size": "md"}], "color": "red"},
                {"panels": [{"id": f"p{i}", "order": i, "visible": True, "size": "md"} for i in range(7)]},
            ]
            for hint in bad:
                self.assertIsNone(sanitize(hint), f"accepted bad hint: {hint!r}")


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.store = svc.Store(Path(cls._tmp.name))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.store))
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)
        cls._tmp.cleanup()

    def req(self, method, path, body=None, secret="top-secret"):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"X-BlackBird-Secret": secret} if secret is not None else {}
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(raw))
        conn.request(method, path, body=raw, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        try:
            payload = json.loads(data.decode("utf-8")) if data else {}
        except json.JSONDecodeError:
            payload = {}
        return resp.status, payload

    def test_health_auth_ingest_dashboard_and_client_fallback(self):
        status, body = self.req("GET", "/healthz", secret=None)
        self.assertEqual((status, body["status"]), (200, "ok"))
        with mock.patch.dict(os.environ, {"ANALYST_SECRET": "top-secret"}, clear=False):
            status, _ = self.req("POST", "/api/events", {"events": [
                {"ts": 1.0, "kind": "watch_note", "data": {"symbol": "BTCUSDT"}}]}, secret="wrong")
            self.assertEqual(status, 401)
            status, body = self.req("POST", "/api/events", {"events": [
                {"ts": 1.0, "kind": "watch_note", "data": {"symbol": "BTCUSDT"}},
                {"ts": 2.0, "kind": "trade_closed", "data": {"symbol": "BTCUSDT", "pnl": -1.5}}]})
            self.assertEqual((status, body["accepted"]), (200, 2))
            env = {"ANALYST_SECRET": "top-secret", "ANALYST_LLM_URL": "",
                   "ANALYST_LLM_KEY": "", "ANALYST_CF_ACCOUNT_ID": "",
                   "ANALYST_CF_API_TOKEN": "", "CLOUDFLARE_API_TOKEN": ""}
            with mock.patch.dict(os.environ, env, clear=False):
                status, body = self.req("POST", "/api/analyst/run", {})
                self.assertEqual((status, body["interpretation"]["source"]), (200, "fallback"))
                status, dash = self.req("GET", "/api/analyst/dashboard")
                self.assertTrue(dash["available"])
                self.assertEqual(len(dash["interpretations"]), 1)
                self.assertIsNotNone(dash["layout"])
        with mock.patch.dict(os.environ, {
            "BLACKBIRD_ANALYST_URL": "http://127.0.0.1:1",
            "BLACKBIRD_ANALYST_SECRET": "s",
            "BLACKBIRD_ANALYST_TIMEOUT": "0.2"}, clear=False):
            data = analyst_client.fetch_dashboard()
        self.assertTrue(data["ok"])
        self.assertFalse(data["available"])
        self.assertEqual(data["interpretations"], [])
        self.assertIsNone(data["layout"])


if __name__ == "__main__":
    unittest.main()
