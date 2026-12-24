"""Tests for the Buffy trader dashboard role and the accounting reconciliation line."""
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
from types import SimpleNamespace
from unittest import mock

from blackbird.live import accounting, buffy_trader, performance


class BuffyTraderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.var = Path(self._tmp.name) / "var"
        (self.var / "journal").mkdir(parents=True)
        self.cfg = SimpleNamespace(var_dir=self.var, mode="paper", broker="paper")
        self.now = 1_000_000.0

    def _write_journal(self, rows):
        path = self.var / "journal" / "buffy_trader.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    def _write_intents(self, intents):
        (self.var / "buffy_intents.json").write_text(
            json.dumps({"intents": intents}, ensure_ascii=False), encoding="utf-8")

    def test_missing_files_are_honest_empty_state(self):
        env = {"BLACKBIRD_BUFFY_JOURNAL": "", "BLACKBIRD_BUFFY_INTENTS": ""}
        with mock.patch.dict(os.environ, env, clear=False):
            data = buffy_trader.status_payload(self.cfg, now=self.now)
        self.assertTrue(data["ok"])
        self.assertFalse(data["available"])
        self.assertEqual(data["state"], "empty")
        self.assertEqual(data["decisions"], [])
        self.assertEqual(data["active_intents"], [])
        self.assertIn("موجود نیست", data["message_fa"])
        self.assertEqual(data["counts"]["total_decisions"], 0)

    def test_active_intents_and_decisions_are_parsed_with_persian_states(self):
        self._write_intents([
            {"id": "i1", "symbol": "BTCUSDT", "side": "BUY", "entry": 100.0,
             "stop": 98.0, "target": 104.0, "expire": self.now + 600,
             "note": "منتظر لمس ورود"},
            {"id": "i2", "symbol": "ETHUSDT", "side": "SELL", "entry": 200.0,
             "stop": 205.0, "target": 190.0, "expire": self.now - 10,
             "note": "منقضی"},
            {"id": "i3", "symbol": "SOLUSDT", "side": "BUY", "entry": 50.0,
             "stop": 48.0, "target": 55.0, "expire": self.now + 600,
             "used_at": self.now - 5},
        ])
        self._write_journal([
            {"time": self.now - 30, "kind": "skip", "id": "i0",
             "symbol": "BTCUSDT", "side": "BUY", "entry": 90.0, "stop": 88.0,
             "target": 94.0, "price": 95.0, "reason": "price_far"},
            {"time": self.now - 5, "kind": "accept", "id": "i1",
             "symbol": "BTCUSDT", "side": "BUY", "entry": 100.0, "stop": 98.0,
             "target": 104.0, "price": 100.0, "reason": "accepted"},
        ])
        with mock.patch.dict(os.environ, {
                "BLACKBIRD_BUFFY_JOURNAL": "", "BLACKBIRD_BUFFY_INTENTS": ""}, clear=False):
            data = buffy_trader.status_payload(self.cfg, now=self.now)
        self.assertTrue(data["available"])
        self.assertEqual(data["state"], "active")
        self.assertEqual(data["state_fa"], "نیت فعال")
        self.assertEqual(len(data["active_intents"]), 1)
        self.assertEqual(data["active_intents"][0]["id"], "i1")
        self.assertEqual(data["active_intents"][0]["expire_ts"], self.now + 600)
        self.assertEqual(len(data["decisions"]), 2)
        newest, older = data["decisions"]
        self.assertEqual(newest["status"], "accepted")
        self.assertEqual(newest["status_fa"], "پذیرفته شد")
        self.assertEqual(newest["state_fa"], "پذیرفته")
        self.assertEqual(older["status"], "rejected")
        self.assertEqual(older["state_fa"], "رد شده")
        self.assertEqual(older["reason_fa"], "قیمت دور از ورود است")
        self.assertEqual(data["counts"], {
            "active_intents": 1, "total_intents": 3, "accept": 1,
            "skip": 1, "total_decisions": 2})
        self.assertEqual(data["last_decision"]["id"], "i1")

    def test_overall_state_uses_last_decision_when_no_active_intent(self):
        self._write_intents([])
        self._write_journal([
            {"time": self.now - 1, "kind": "skip", "id": "i1", "symbol": "BTCUSDT",
             "side": "BUY", "entry": 100.0, "stop": 98.0, "target": 104.0,
             "price": 101.0, "reason": "no_intent"},
        ])
        with mock.patch.dict(os.environ, {
                "BLACKBIRD_BUFFY_JOURNAL": "", "BLACKBIRD_BUFFY_INTENTS": ""}, clear=False):
            data = buffy_trader.status_payload(self.cfg, now=self.now)
        self.assertEqual(data["state"], "rejected")
        self.assertEqual(data["meaning"], "loss")

    def test_static_buffy_assets_have_persian_labels_and_semantic_colours(self):
        root = Path(__file__).resolve().parents[1]
        js = (root / "dashboard/static/model_onduty.js").read_text(encoding="utf-8")
        css = (root / "dashboard/static/onduty.css").read_text(encoding="utf-8")
        for text in ("Buffy Trader", "نیت‌های فعال", "آخرین تصمیم‌ها", "پذیرفته",
                     "رد شده", "buffy_trader"):
            self.assertIn(text, js)
        for cls in (".buffy-state-active", ".buffy-state-accepted", ".buffy-state-rejected"):
            self.assertIn(cls, css)
        self.assertIn("#fbbf24", css)
        self.assertIn("#34d399", css)


class BuffyHttpTests(unittest.TestCase):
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

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.var = Path(self._tmp.name)
        cfg = self.server.CFG
        self._saved_var = cfg.var_dir
        cfg.var_dir = self.var
        (self.var / "journal").mkdir(parents=True)
        (self.var / "journal" / "buffy_trader.jsonl").write_text(json.dumps({
            "time": time.time() - 2, "kind": "accept", "id": "i1",
            "symbol": "BTCUSDT", "side": "BUY", "entry": 100.0, "stop": 98.0,
            "target": 104.0, "price": 100.0, "reason": "accepted"}) + "\n",
            encoding="utf-8")
        (self.var / "buffy_intents.json").write_text(json.dumps({"intents": [{
            "id": "i2", "symbol": "ETHUSDT", "side": "SELL", "entry": 200.0,
            "stop": 205.0, "target": 190.0, "expire": time.time() + 600}]}),
            encoding="utf-8")

    def tearDown(self):
        self.server.CFG.var_dir = self._saved_var
        self._tmp.cleanup()

    def request(self, path, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path, headers=headers or {})
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except json.JSONDecodeError:
            payload = {"_raw": raw.decode("utf-8", "replace")}
        return res.status, payload

    def cookie(self):
        sess = self.server.ACCESS.create_session(
            "buffy-test@blackbird.ir", "Buffy", "", "sub-buffy-test", "user")
        return {"Cookie": f"bb_session={sess.token}"}

    def test_endpoint_is_protected_and_returns_buffy_payload(self):
        for path in ("/api/model/buffy", "/api/buffy"):
            status, _ = self.request(path)
            self.assertEqual(status, 401)
        env = {"BLACKBIRD_BUFFY_JOURNAL": "", "BLACKBIRD_BUFFY_INTENTS": ""}
        with mock.patch.dict(os.environ, env, clear=False):
            for path in ("/api/model/buffy", "/api/buffy"):
                status, body = self.request(path, self.cookie())
                self.assertEqual(status, 200)
                self.assertEqual(body["id"], "buffy_trader")
                self.assertTrue(body["available"])
                self.assertEqual(body["state"], "active")
                self.assertEqual(body["counts"]["active_intents"], 1)
                self.assertEqual(body["decisions"][0]["status"], "accepted")

    def test_onduty_and_overview_expose_buffy_block(self):
        cfg = self.server.CFG
        with mock.patch.dict(os.environ, {
                "BLACKBIRD_BUFFY_JOURNAL": "", "BLACKBIRD_BUFFY_INTENTS": ""}, clear=False):
            duty = performance.model_on_duty_payload(
                cfg, now=time.time(), router={"ok": False, "errors": {}, "stats": None,
                                              "logs": None, "quality": None})
        self.assertIn("buffy_trader", duty)
        self.assertEqual(duty["buffy_trader"]["state"], "active")


class AccountingBrokerViewTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.var = Path(self._tmp.name)
        self.cfg = SimpleNamespace(
            mode="paper", balance=1000.0, var_dir=self.var,
            maker_fee=0.0, taker_fee=0.0, symbol="BTCUSDT",
        )

    def write_json(self, name, data):
        (self.var / name).write_text(json.dumps(data), encoding="utf-8")

    def test_balance_check_matches_and_reports_real_fields(self):
        now = 1_000_000.0
        self.write_json("live_state.json", {
            "equity": 1010.0, "peak_equity": 1010.0,
            "start_of_day_equity": 1000.0, "day": "2026-12-24",
            "trades_today": 1, "closed": [], "open": None, "updated": now,
        })
        self.write_json("broker_paper.json", {
            "cash": 1010.0, "qty": 0.0, "entry": 0.0, "opened": 0.0,
            "fees": 0.0, "realized_pnl": 10.0, "trades": 1, "wins": 1,
            "initial_balance": 1000.0,
        })
        (self.var / "trades.jsonl").write_text(json.dumps({
            "id": "t1", "symbol": "BTCUSDT", "side": "BUY", "qty": 1.0,
            "entry": 100.0, "exit": 110.0, "opened": now - 60, "closed": now - 10,
            "pnl": 10.0, "fee": 0.0, "reason": "target"}) + "\n", encoding="utf-8")
        account = {"equity": 1010.0, "initial_balance": 1000.0,
                   "realized_pnl": 10.0, "fees": 0.0, "cash": 1010.0}
        data = accounting.build_accounting(self.cfg, account=account, now=now)
        s = data["summary"]
        self.assertEqual(s["initial_balance"], 1000.0)
        self.assertEqual(s["cash"], 1010.0)
        self.assertEqual(s["open_position_value"], 0.0)
        self.assertEqual(s["closed_pnl"], 10.0)
        self.assertEqual(s["fees"], 0.0)
        self.assertEqual(s["unrealized_pnl"], 0.0)
        self.assertEqual(s["equity"], 1010.0)
        bc = data["balance_check"]
        self.assertEqual(bc["status"], "match")
        self.assertEqual(bc["tag"], "می‌خواند")
        self.assertEqual(bc["expected_equity"], 1010.0)
        self.assertEqual(bc["formula"], "equity = initial_balance + closed_pnl + unrealized_pnl")

    def test_open_position_value_and_mismatch_are_real(self):
        now = 1_000_000.0
        self.write_json("live_state.json", {
            "equity": 1025.0, "peak_equity": 1025.0,
            "start_of_day_equity": 1000.0, "day": "2026-12-24",
            "trades_today": 0, "closed": [],
            "open": {"symbol": "BTCUSDT", "side": "BUY", "qty": 2.0, "entry": 100.0},
            "updated": now,
        })
        self.write_json("broker_paper.json", {
            "cash": 805.0, "qty": 2.0, "entry": 100.0, "opened": now - 30,
            "fees": 0.0, "realized_pnl": 0.0, "trades": 0, "wins": 0,
            "initial_balance": 1000.0,
        })
        self.write_json("engine_status.json", {
            "snapshot": {"ts": now - 1, "price": 110.0, "symbol": "BTCUSDT",
                         "stale_seconds": 180, "feed_stale": False},
        })
        account = {"equity": 1025.0, "initial_balance": 1000.0,
                   "realized_pnl": 0.0, "fees": 0.0, "cash": 805.0}
        data = accounting.build_accounting(self.cfg, account=account, now=now)
        self.assertEqual(data["summary"]["open_position_value"], 220.0)
        self.assertEqual(data["summary"]["unrealized_pnl"], 20.0)
        bc = data["balance_check"]
        self.assertEqual(bc["status"], "mismatch")
        self.assertEqual(bc["tag"], "اختلاف دارد")
        self.assertAlmostEqual(bc["expected_equity"], 1020.0)
        self.assertAlmostEqual(bc["difference"], 5.0)

    def test_accounting_static_shows_recon_line_labels(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / "dashboard/accounting.html").read_text(encoding="utf-8")
        js = (root / "dashboard/static/accounting.js").read_text(encoding="utf-8")
        css = (root / "dashboard/static/accounting.css").read_text(encoding="utf-8")
        for label in ("سرمایه اولیه", "موجودی نقد", "ارزش پوزیشن باز",
                      "سود بسته‌شده", "کارمزد", "سود شناور"):
            self.assertIn(label, html)
        for text in ("می‌خواند", "اختلاف دارد", "balance_check",
                     "سرمایه اولیه + سود بسته‌شده + سود شناور"):
            self.assertIn(text, js)
        self.assertIn(".recon-line.match", css)
        self.assertIn(".recon-line.mismatch", css)


if __name__ == "__main__":
    unittest.main()
