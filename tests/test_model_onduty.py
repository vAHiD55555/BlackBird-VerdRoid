"""Tests for the model-on-duty (مدل کشیک) API, parser and dashboard section."""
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


class TestModelOnDuty(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from blackbird import server
        from blackbird.live import performance
        cls.server = server
        cls.perf = performance
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.var = Path(self.tmp.name)
        cfg = self.server.CFG
        keys = (
            "mode", "symbol", "symbols", "balance", "var_dir", "broker",
            "max_trades_day", "maker_fee", "taker_fee", "daily_loss_limit",
            "total_loss_limit", "cooldown_sec", "risk_per_trade",
            "max_position_fraction",
        )
        self._saved = {k: getattr(cfg, k) for k in keys}
        cfg.mode = "paper"
        cfg.symbol = "BTCUSDT"
        cfg.symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "LINKUSDT", "SUIUSDT"]
        cfg.balance = 10_000.0
        cfg.var_dir = self.var
        cfg.broker = "paper"
        cfg.max_trades_day = 30
        cfg.maker_fee = 0.0002
        cfg.taker_fee = 0.0006
        self.perf.clear_router_cache()

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(self.server.CFG, k, v)
        self.perf.clear_router_cache()
        self.tmp.cleanup()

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
            "duty-perf@blackbird.ir", "Duty", "", "sub-duty-perf", "user"
        )
        return {"Cookie": f"bb_session={sess.token}"}

    def write_live(self, *, equity=10_000.0, peak=10_000.0, closed=None, updated=None):
        data = {
            "equity": equity, "day": time.strftime("%Y-%m-%d", time.gmtime()),
            "start_of_day_equity": 10_000.0, "peak_equity": peak,
            "trades_today": 0, "last_trade_ts": 0.0, "halted": False,
            "halt_reason": "", "cycles": 1,
            "updated": updated if updated is not None else 10_000.0,
            "closed": list(closed or []), "open": None,
        }
        (self.var / "live_state.json").write_text(json.dumps(data), encoding="utf-8")

    @staticmethod
    def trade(tid, opened, closed, pnl, symbol="BTCUSDT"):
        return {
            "id": tid, "symbol": symbol, "side": "BUY", "qty": 1.0,
            "entry": 100.0, "exit": 100.0 + pnl, "stop": 95.0, "target": 120.0,
            "opened": opened, "closed": closed, "r_multiple": 1.0,
            "pnl": pnl, "fee": 0.1, "reason": "target" if pnl > 0 else "stop",
        }

    def duty(self, router, now):
        return self.perf.model_on_duty_payload(self.server.CFG, now=now, router=router)

    # ---------- tests ----------
    def test_auth_page_section_and_no_secret_in_client(self):
        status, _, _ = self.request("GET", "/api/model/onduty")
        self.assertEqual(status, 401)

        self.write_live()
        router = {"ok": False, "errors": {"router": "down"}, "stats": None,
                  "logs": None, "quality": None}
        with mock.patch.object(self.perf, "fetch_ai_router", return_value=router):
            status, _, body = self.request("GET", "/api/model/onduty", headers=self.cookie())
            self.assertEqual(status, 200)
            self.assertTrue(body["ok"])
            self.assertEqual(body["state"], "unknown")
            status, _, perf_body = self.request("GET", "/api/performance", headers=self.cookie())
            self.assertEqual(status, 200)
            self.assertIn("model_on_duty", perf_body["ai_vs_system"])

        status, _, page = self.request("GET", "/performance", headers=self.cookie())
        self.assertEqual(status, 200)
        html = page.get("_raw", "")
        self.assertIn("مدل کشیک", html)
        self.assertIn("/static/model_onduty.js", html)
        self.assertIn("/static/onduty.css", html)
        self.assertNotIn("blackbird-ai-router", html)

        status, _, mobile = self.request("GET", "/mobile")
        self.assertEqual(status, 200)
        mhtml = mobile.get("_raw", "")
        self.assertIn("مدل کشیک", mhtml)
        self.assertIn("/static/model_onduty.js", mhtml)
        self.assertIn("/static/onduty.css", mhtml)

        root = Path(__file__).resolve().parents[1]
        js = (root / "dashboard/static/model_onduty.js").read_text(encoding="utf-8")
        self.assertIn("/api/model/onduty", js)
        self.assertNotIn("blackbird-ai-router", js)
        self.assertNotIn("BLACKBIRD_AI_ROUTER", js)

    def test_active_model_shows_live_state_last_reply_and_quality(self):
        t0 = 1_000_000.0
        now = t0 + 1000.0
        self.write_live(updated=t0 + 500.0)
        router = {
            "ok": True, "errors": {},
            "stats": {"ai_on_duty_sessions": 1, "on_duty_hours": 0.1, "total_requests": 2},
            "logs": {
                "entries": [
                    {"ts": t0 + 100, "on_duty": True, "duty_start": t0, "duty_end": None,
                     "model": "free-cf-qwen", "ok": True, "tokens": 120, "latency": 340},
                    {"ts": t0 + 500, "on_duty": True, "duty_start": t0, "duty_end": None,
                     "model": "free-cf-qwen", "ok": True, "tokens": 90, "latency": 210,
                     "reply": "hold position"},
                ],
                "duty_intervals": [],
            },
            "quality": {"models": [{
                "model": "free-cf-qwen", "quality_type": "balanced",
                "tags": ["fa", "trading"], "today_neurons": 1234,
                "budget": {"limit": 5000, "used": 1234},
            }]},
        }
        data = self.duty(router, now)
        self.assertTrue(data["ok"])
        self.assertTrue(data["available"])
        self.assertEqual(data["state"], "active")
        self.assertIs(data["active"], True)
        self.assertEqual(data["model"], "free-cf-qwen")
        self.assertEqual(data["active_model"], "free-cf-qwen")
        self.assertEqual(data["provider_route_fa"], "Workers AI از طریق AI Router")
        self.assertIn("Workers AI", data["provider"])
        self.assertIn("AI Router", data["route"])
        self.assertAlmostEqual(data["on_duty_since"], t0)
        self.assertIsNone(data["stopped_at"])
        self.assertEqual(data["decisions"], 2)
        self.assertEqual(data["last_reply"]["ts"], t0 + 500)
        self.assertIs(data["last_reply"]["ok"], True)
        self.assertEqual(data["last_reply"]["tokens"], 90)
        self.assertEqual(data["last_reply"]["latency_ms"], 210)
        self.assertEqual(data["last_reply"]["text"], "hold position")
        self.assertEqual(data["last_event"]["event"], "on_duty")
        self.assertTrue(data["quality"]["available"])
        self.assertEqual(data["quality"]["quality_type"], "balanced")
        self.assertEqual(data["quality"]["tags"], ["fa", "trading"])
        self.assertEqual(data["quality"]["today_neurons"], 1234)
        self.assertEqual(data["quality"]["budget"]["limit"], 5000)
        self.assertAlmostEqual(data["stats"]["on_duty_hours"], 0.1, places=3)
        self.assertEqual(data["stats"]["ai_on_duty_sessions"], 1)
        self.assertNotIn("model", data["missing"])
        self.assertNotIn("decisions", data["missing"])

        with mock.patch.object(self.perf, "fetch_ai_router", return_value=router):
            status, _, api = self.request("GET", "/api/model/onduty", headers=self.cookie())
            self.assertEqual(status, 200)
            self.assertEqual(api["state"], "active")
            self.assertEqual(api["model"], "free-cf-qwen")
            self.assertAlmostEqual(api["on_duty_since"], t0)
            status, _, perf_body = self.request("GET", "/api/performance", headers=self.cookie())
            self.assertEqual(status, 200)
            duty_block = perf_body["ai_vs_system"]["model_on_duty"]
            self.assertEqual(duty_block["state"], "active")
            self.assertEqual(duty_block["model"], "free-cf-qwen")
            self.assertAlmostEqual(duty_block["on_duty_since"], t0)

    def test_last_stopped_model_result_for_its_window(self):
        t0 = 1_000_000.0
        now = t0 + 10_000.0
        closed = [
            self.trade("old", t0 - 7000, t0 - 100, 99.0),
            self.trade("in1", t0 - 500, t0 + 1000, 25.5),
            self.trade("in2", t0 + 1500, t0 + 2500, -10.5),
            self.trade("after", t0 + 3500, t0 + 4000, 100.0),
            self.trade("later", t0 + 900, t0 + 5000, 50.0),
        ]
        self.write_live(closed=closed, updated=t0 + 5000.0)
        router = {
            "ok": True, "errors": {},
            "stats": {"ai_on_duty_sessions": 2, "on_duty_hours": 2.0, "total_requests": 5},
            "logs": {
                "logs": [
                    {"event": "off_duty", "ts": t0 - 3600, "duty_start": t0 - 7200,
                     "duty_end": t0 - 3600, "model": "old-model"},
                    {"ts": t0 + 300, "on_duty": True, "duty_start": t0,
                     "duty_end": t0 + 3600, "model": "free-cf-qwen",
                     "ok": True, "tokens": 50, "latency": 100},
                    {"ts": t0 + 2200, "on_duty": True, "duty_start": t0,
                     "duty_end": t0 + 3600, "model": "free-cf-qwen",
                     "ok": False, "tokens": 10, "latency": 80, "error": "timeout"},
                    {"event": "off_duty", "on_duty": False, "ts": t0 + 3600,
                     "duty_start": t0, "duty_end": t0 + 3600, "model": "free-cf-qwen"},
                ],
                "duty_intervals": [{"start": t0, "end": t0 + 3600}],
            },
            "quality": {"data": {"free-cf-qwen": {
                "quality": "high", "tags": ["fast"], "neurons_today": 500,
                "daily_budget": 2000,
            }}},
        }
        data = self.duty(router, now)
        self.assertEqual(data["state"], "stopped")
        self.assertIs(data["active"], False)
        self.assertEqual(data["model"], "free-cf-qwen")
        self.assertEqual(data["last_model"], "free-cf-qwen")
        self.assertIsNone(data["active_model"])
        self.assertEqual(data["provider_route_fa"], "Workers AI از طریق AI Router")
        self.assertAlmostEqual(data["stopped_at"], t0 + 3600)
        self.assertAlmostEqual(data["duty_start"], t0)
        self.assertAlmostEqual(data["duty_end"], t0 + 3600)
        self.assertEqual(data["decisions"], 2)
        self.assertEqual(data["last_reply"]["ts"], t0 + 2200)
        self.assertIs(data["last_reply"]["ok"], False)
        self.assertEqual(data["last_reply"]["error"], "timeout")
        self.assertEqual(data["last_event"]["event"], "off_duty")

        win = data["window"]
        self.assertAlmostEqual(win["start"], t0)
        self.assertAlmostEqual(win["end"], t0 + 3600)
        self.assertAlmostEqual(win["hours"], 1.0, places=3)
        self.assertAlmostEqual(win["realized_pnl"], 15.0)
        self.assertEqual(win["trades"], 2)
        self.assertEqual(win["wins"], 1)
        self.assertEqual(win["losses"], 1)
        self.assertAlmostEqual(win["win_rate_pct"], 50.0)
        self.assertEqual(win["decisions"], 2)
        self.assertAlmostEqual(data["realized_pnl"], 15.0)
        self.assertEqual(data["trades_count"], 2)
        self.assertEqual(data["wins"], 1)
        self.assertEqual(data["losses"], 1)
        self.assertTrue(data["quality"]["available"])
        self.assertEqual(data["quality"]["quality_type"], "high")
        self.assertEqual(data["quality"]["today_neurons"], 500)
        self.assertEqual(data["quality"]["budget"], 2000)
        for key in ("realized_pnl", "trades", "wins", "losses", "decisions", "model"):
            self.assertNotIn(key, data["missing"])

    def test_advisor_fallback_shows_model_and_last_result(self):
        import os as _os
        from blackbird.live import event_advisor as ea
        t0 = 1_000_000.0
        now = t0 + 1000.0
        # no router duty records
        router = {"ok": True, "errors": {}, "stats": None, "logs": None, "quality": None}
        with tempfile.TemporaryDirectory() as tmp:
            live = Path(tmp) / "live_calls.jsonl"
            rec = {
                "ts": "2026-01-01T00:00:00Z", "ts_epoch": t0 + 100, "mode": "paper",
                "source": "live", "model": "@cf/ibm-granite/granite-4.0-h-micro",
                "latency_ms": 120.0, "tokens": {"total_tokens": 45},
                "symbol": "BTCUSDT", "decision": "BUY", "accepted": True,
                "reason_code": "accepted", "proposal": {"side": "BUY", "reason": "breakout"},
                "gate": {"passed": True}, "event": {"kind": "level_breakout"},
            }
            live.write_text(json.dumps(rec) + "\n", encoding="utf-8")
            with mock.patch.dict(_os.environ, {"BLACKBIRD_MODEL_ADVISOR": "1",
                                                "BLACKBIRD_MODEL_ADVISOR_LIVE_LOG": str(live)}, clear=False):
                ea.clear_router_cache() if hasattr(ea, "clear_router_cache") else None
                data = self.perf.model_on_duty_payload(self.server.CFG, now=now, router=router)
                self.assertEqual(data["model"], "@cf/ibm-granite/granite-4.0-h-micro")
                self.assertIsNotNone(data["last_reply"])
                self.assertEqual(data["last_reply"]["model"], "@cf/ibm-granite/granite-4.0-h-micro")

    def test_openmind_route_authenticated(self):
        # /api/openmind requires auth; we skip the full panel rendering
        # and just check that the route is defined and 401 without session
        status, _, _ = self.request("GET", "/api/openmind")
        self.assertEqual(status, 401)

    def test_missing_data_shows_unknown_never_invents_zero(self):
        t0 = 1_000_000.0
        self.write_live(updated=t0)
        # Router unavailable.
        data = self.duty({"ok": False, "errors": {"logs": "HTTP 503"},
                          "stats": None, "logs": None, "quality": None}, t0 + 100)
        self.assertEqual(data["state"], "unknown")
        self.assertIsNone(data["active"])
        self.assertIsNone(data["model"])
        self.assertIsNone(data["provider_route_fa"])
        self.assertIsNone(data["on_duty_since"])
        self.assertIsNone(data["stopped_at"])
        self.assertIsNone(data["decisions"])
        self.assertIsNone(data["realized_pnl"])
        self.assertIsNone(data["trades_count"])
        self.assertIsNone(data["wins"])
        self.assertIsNone(data["losses"])
        self.assertIsNone(data["window"]["realized_pnl"])
        self.assertIsNone(data["last_reply"])
        self.assertFalse(data["quality"]["available"])
        self.assertFalse(data["available"])
        for key in ("model", "state", "realized_pnl", "trades", "wins", "losses", "decisions"):
            self.assertIn(key, data["missing"])
        self.assertTrue(data["reason_fa"])  # reason is present; numbers stay None

        with mock.patch.object(self.perf, "fetch_ai_router", return_value={
            "ok": False, "errors": {"router": "down"}, "stats": None,
            "logs": None, "quality": None,
        }):
            status, _, api = self.request("GET", "/api/model/onduty", headers=self.cookie())
            self.assertEqual(status, 200)
            self.assertTrue(api["ok"])
            self.assertEqual(api["state"], "unknown")
            self.assertIsNone(api["realized_pnl"])
            self.assertIsNone(api["decisions"])

        # Stats-only (hours known, no intervals): last model and result stay unknown.
        stats_only = {"ok": True, "errors": {},
                      "stats": {"on_duty_hours": 2.0, "ai_on_duty_sessions": 3},
                      "logs": {"logs": []}, "quality": None}
        data = self.duty(stats_only, t0 + 100)
        self.assertEqual(data["state"], "unknown")
        self.assertIsNone(data["model"])
        self.assertIsNone(data["realized_pnl"])
        self.assertIsNone(data["decisions"])
        self.assertAlmostEqual(data["stats"]["on_duty_hours"], 2.0, places=3)
        self.assertEqual(data["stats"]["ai_on_duty_sessions"], 3)

        # Explicit zero stats: never on duty, still no invented PnL.
        never = {"ok": True, "errors": {},
                 "stats": {"on_duty_hours": 0, "ai_on_duty_sessions": 0},
                 "logs": {"logs": []}, "quality": None}
        data = self.duty(never, t0 + 100)
        self.assertEqual(data["state"], "never")
        self.assertIs(data["active"], False)
        self.assertIsNone(data["model"])
        self.assertIsNone(data["realized_pnl"])
        self.assertIsNone(data["trades_count"])

    def test_router_fetch_includes_quality_and_keeps_token_server_side(self):
        from blackbird.live import performance_ai
        calls = []

        def fake_get(url, token="", timeout=2.5):
            calls.append((url, token))
            if url.endswith("/stats"):
                return {"ai_on_duty_sessions": 2, "on_duty_hours": 1.5}, ""
            if url.endswith("/logs"):
                return {"entries": []}, ""
            if url.endswith("/models/quality"):
                return {"models": [{"model": "m1", "quality_type": "fast"}]}, ""
            return None, "unexpected"

        env = {
            "BLACKBIRD_AI_ROUTER_URL": "https://router.example",
            "BLACKBIRD_AI_ROUTER_TOKEN": "secret-router-key",
            "BLACKBIRD_AI_ROUTER_DISABLE": "0",
        }
        performance_ai.clear_router_cache()
        try:
            with mock.patch.dict(os.environ, env, clear=False):
                with mock.patch.object(performance_ai, "_http_get_json", side_effect=fake_get):
                    result = performance_ai.fetch_ai_router(force=True)
        finally:
            performance_ai.clear_router_cache()
        urls = {u for u, _ in calls}
        self.assertEqual(urls, {
            "https://router.example/stats",
            "https://router.example/logs",
            "https://router.example/models/quality",
        })
        self.assertTrue(all(tok == "secret-router-key" for _, tok in calls))
        self.assertTrue(result["ok"])
        self.assertEqual(result["quality"], {"models": [{"model": "m1", "quality_type": "fast"}]})
        self.assertEqual(result["errors"], {})
        self.assertNotIn("secret-router-key", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
