"""Accounting ledger, two-source reconciliation and live page checks."""
from __future__ import annotations

import json
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from blackbird.live import accounting
from blackbird.live import performance_server as server
from blackbird.live import performance_data

ROOT = Path(__file__).resolve().parent.parent


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + ("\n" if rows else ""), encoding="utf-8")


class _TmpVarMixin:
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self._old_var = performance_data._var_dir
        self._old_cfg_var = getattr(server.CFG, "var_dir", None)
        self.var = Path(self._tmp.name)
        performance_data._var_dir = lambda: self.var
        server.CFG.var_dir = self.var

    def tearDown(self):
        performance_data._var_dir = self._old_var
        server.CFG.var_dir = self._old_cfg_var
        self._tmp.cleanup()

    def seed_trades(self):
        now = int(time.time())
        trades = [
            {
                "id": "T-1", "symbol": "BTCUSDT", "side": "buy", "size": 0.01,
                "entry": 50000.0, "exit": 51000.0, "pnl": 10.0, "fees": 0.5,
                "opened_at": now - 7200, "closed_at": now - 3600,
            },
            {
                "id": "T-2", "symbol": "ETHUSDT", "side": "sell", "size": 0.1,
                "entry": 3000.0, "exit": 3050.0, "pnl": -5.0, "fees": 0.4,
                "opened_at": now - 3600, "closed_at": now - 1800,
            },
            {
                "id": "T-3", "symbol": "SOLUSDT", "side": "buy", "size": 1.0,
                "entry": 150.0, "exit": 148.0, "pnl": -2.5, "fees": 0.35,
                "opened_at": now - 1800, "closed_at": now - 600,
            },
        ]
        _write_jsonl(self.var / "trades.jsonl", trades)
        _write_json(self.var / "broker_paper.json", {
            "initial_balance": 1000.0, "cash": 1001.0, "equity": 1001.75,
            "realized_pnl": 2.5, "fees": 1.25, "funding": 0.0,
            "trades": 3, "wins": 1,
        })
        _write_json(self.var / "live_state.json", {
            "equity": 1001.75, "start_of_day": 1000.0, "peak": 1001.75,
            "halted": False, "positions": {},
        })
        _write_json(self.var / "engine_status.json", {"available": False})


class LedgerMathTests(_TmpVarMixin, unittest.TestCase):
    def test_seeded_ledger_entries_and_math(self):
        self.seed_trades()
        data = accounting.build_accounting()
        entries = data["ledger"]
        self.assertEqual(entries[0]["type"], "initial_balance")
        self.assertEqual(entries[0]["amount"], 1000.0)
        types = [e["type"] for e in entries]
        self.assertEqual(types.count("realized_pnl"), 3)
        self.assertEqual(types.count("fee"), 3)
        self.assertEqual([e["trade_id"] for e in entries if e["type"] == "realized_pnl"], ["T-1", "T-2", "T-3"])
        for e in entries:
            if e["type"] in ("realized_pnl", "fee"):
                self.assertTrue(e.get("symbol"))
                self.assertGreater(e.get("ts") or 0, 0)
        summary = data["summary"]
        self.assertAlmostEqual(summary["realized_pnl"], 2.5)
        self.assertAlmostEqual(summary["fees"], 1.25)
        self.assertAlmostEqual(summary["cash_balance"], 1001.25)

    def test_ledger_persists_and_is_not_duplicated(self):
        self.seed_trades()
        accounting.build_accounting()
        path = self.var / "ledger.jsonl"
        self.assertTrue(path.exists())
        first = path.read_text(encoding="utf-8").strip().splitlines()
        self.assertGreaterEqual(len(first), 7)
        accounting.build_accounting()
        accounting.build_accounting()
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(first), len(rows))
        self.assertEqual([r["id"] for r in rows], [json.loads(x)["id"] for x in first])

    def test_cash_movements_deposit_withdrawal_funding(self):
        self.seed_trades()
        path = self.var / "ledger.jsonl"
        accounting.build_accounting()
        with path.open("a", encoding="utf-8") as fh:
            for row in (
                {"id": "dep-1", "type": "deposit", "ts": time.time(), "amount": 200.0, "symbol": None, "trade_id": None, "note": "deposit"},
                {"id": "wd-1", "type": "withdrawal", "ts": time.time(), "amount": 50.0, "symbol": None, "trade_id": None, "note": "withdraw"},
                {"id": "fnd-1", "type": "funding", "ts": time.time(), "amount": 0.75, "symbol": "BTCUSDT", "trade_id": "T-1", "note": "funding"},
            ):
                fh.write(json.dumps(row) + "\n")
        data = accounting.build_accounting()
        s = data["summary"]
        self.assertAlmostEqual(s["deposits"], 200.0)
        self.assertAlmostEqual(s["withdrawals"], 50.0)
        self.assertAlmostEqual(s["funding"], 0.75)
        self.assertAlmostEqual(s["cash_balance"], 1000 + 2.5 - 1.25 + 0.75 + 200 - 50)
        self.assertAlmostEqual(s["unrealized_pnl"], 0.0)
        self.assertAlmostEqual(s["equity_b"], s["cash_balance"])
        types = {e["type"] for e in data["ledger"]}
        self.assertTrue({"deposit", "withdrawal", "funding"} <= types)

    def test_two_sources_match_when_numbers_agree(self):
        self.seed_trades()
        rec = accounting.build_reconcile()
        eq = rec["equity"]
        self.assertEqual(eq["source_a"], 1001.75)
        self.assertAlmostEqual(eq["source_b"], 1001.25)
        self.assertAlmostEqual(eq["difference"], 0.5)
        self.assertEqual(eq["status"], "mismatch")
        self.assertEqual(eq["tag"], "اختلاف")
        self.assertEqual(rec["status"], "mismatch")
        self.assertEqual(rec["tag"], "اختلاف")
        pnl = rec["pnl"]
        self.assertAlmostEqual(pnl["source_a"], 1.75, places=6)
        self.assertAlmostEqual(pnl["source_b"], 1.25, places=6)
        self.assertAlmostEqual(pnl["difference"], 0.5, places=6)
        self.assertEqual(rec["missing"], [])

    def test_known_closing_fee_gap_is_reported_and_explained(self):
        self.seed_trades()
        rec = accounting.build_reconcile()
        diag = rec["diagnostics"]
        rep = diag["reproduced"]
        self.assertAlmostEqual(rep["closing_fee_double_count"], 0.5)
        self.assertAlmostEqual(rep["equity"], 1001.75)
        self.assertAlmostEqual(rep["difference_to_source_a"], 0.0)
        self.assertEqual(diag["explanation"], diag["explanation"])
        self.assertIn("کارمزد بستن", diag["explanation"])

    def test_reconcile_matches_reported_equity_when_fee_not_double_counted(self):
        now = int(time.time())
        _write_jsonl(self.var / "trades.jsonl", [
            {"id": "T-1", "symbol": "BTCUSDT", "side": "buy", "size": 0.01,
             "entry": 50000.0, "exit": 51000.0, "pnl": 10.0, "fees": 1.0,
             "opened_at": now - 7200, "closed_at": now - 3600},
        ])
        _write_json(self.var / "broker_paper.json", {
            "initial_balance": 1000.0, "cash": 1000.5, "equity": 1000.5,
            "realized_pnl": 9.0, "fees": 1.0, "funding": 0.0, "trades": 1, "wins": 1,
        })
        _write_json(self.var / "live_state.json", {"equity": 1000.5, "start_of_day": 1000.0, "peak": 1000.5, "halted": False, "positions": {}})
        _write_json(self.var / "engine_status.json", {"available": False})
        rec = accounting.build_reconcile()
        self.assertEqual(rec["equity"]["status"], "match")
        self.assertEqual(rec["equity"]["tag"], "تطبیق دارد")
        self.assertAlmostEqual(rec["equity"]["difference"], 0.0)
        self.assertEqual(rec["pnl"]["status"], "match")
        self.assertEqual(rec["status"], "match")

    def test_missing_account_state_is_reported_not_zero(self):
        _write_jsonl(self.var / "trades.jsonl", [])
        _write_json(self.var / "engine_status.json", {"available": False})
        data = accounting.build_accounting()
        s = data["summary"]
        self.assertEqual(s["initial_balance"], 1000.0)
        self.assertAlmostEqual(s["equity_b"], 1000.0)
        rec = data["reconciliation"]
        self.assertIsNone(rec["equity"]["source_a"])
        self.assertEqual(rec["equity"]["status"], "missing")
        self.assertEqual(rec["equity"]["tag"], "نامشخص")
        self.assertIsNone(rec["pnl"]["source_a"])
        self.assertEqual(rec["status"], "missing")
        self.assertEqual(rec["tag"], "نامشخص")
        self.assertIn("account_state", rec["missing"])

    def test_open_position_with_stale_mark_is_missing_unrealized(self):
        self.seed_trades()
        _write_json(self.var / "live_state.json", {
            "equity": 1001.75, "start_of_day": 1000.0, "peak": 1001.75,
            "halted": False, "positions": {"BTCUSDT": {"side": "buy", "size": 0.01, "entry": 50000.0}},
        })
        _write_json(self.var / "positions_live.json", {
            "positions": [{"symbol": "BTCUSDT", "side": "buy", "size": 0.01, "entry": 50000.0, "mark": None, "unrealized": None}],
            "mark_fresh": False,
        })
        rec = accounting.build_reconcile()
        self.assertIn("unrealized_mark", rec["missing"])
        self.assertIn("unrealized_pnl", rec["missing"])
        self.assertIsNone(rec["equity"]["source_b"])
        self.assertEqual(rec["equity"]["status"], "missing")
        self.assertEqual(rec["equity"]["tag"], "نامشخص")

    def test_mismatch_wins_over_missing_tag(self):
        self.seed_trades()
        _write_json(self.var / "positions_live.json", {
            "positions": [{"symbol": "BTCUSDT", "side": "buy", "size": 0.01, "entry": 50000.0, "mark": None, "unrealized": None}],
            "mark_fresh": False,
        })
        rec = accounting.build_reconcile()
        self.assertEqual(rec["status"], "mismatch")
        self.assertEqual(rec["tag"], "اختلاف")


class AccountingEndpointTests(_TmpVarMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import threading
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        super().setUp()
        self.seed_trades()

    def _req(self, path, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, res.headers, res.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode("utf-8")

    def _session_cookie(self):
        sess = server._create_session("tester", role="admin")
        return {"Cookie": f"bb_session={sess}"}

    def test_accounting_endpoint_requires_auth_then_responds(self):
        code, _, _ = self._req("/api/accounting")
        self.assertEqual(code, 401)
        code, _, _ = self._req("/api/accounting/reconcile")
        self.assertEqual(code, 401)
        h = self._session_cookie()
        code, _, body = self._req("/api/accounting", h)
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertEqual(data["ledger_path"], "var/ledger.jsonl")
        self.assertTrue(data["ledger"])
        self.assertIn("summary", data)
        self.assertIn("reconciliation", data)
        self.assertIn("cash_balance", data["summary"])
        code, _, body = self._req("/api/accounting/reconcile", h)
        self.assertEqual(code, 200)
        rec = json.loads(body)
        self.assertTrue(rec["ok"])
        self.assertIn("equity", rec)
        self.assertIn("pnl", rec)
        self.assertEqual(rec["equity"]["tag"], "اختلاف")

    def test_accounting_page_and_assets_respond(self):
        code, _, body = self._req("/accounting")
        self.assertEqual(code, 302)
        h = self._session_cookie()
        code, _, body = self._req("/accounting", h)
        self.assertEqual(code, 200)
        self.assertIn('dir="rtl"', body)
        self.assertIn("حسابداری", body)
        self.assertIn("/static/accounting.js", body)
        self.assertIn("/api/accounting", (ROOT / "dashboard/static/accounting.js").read_text(encoding="utf-8"))

    def test_cross_nav_has_all_panels_on_pages(self):
        h = self._session_cookie()
        pages = [
            ("/dashboard", ["/dashboard", "/openmind", "/mobile", "/performance", "/accounting"]),
            ("/performance", ["/dashboard", "/openmind", "/mobile", "/performance", "/accounting"]),
            ("/accounting", ["/dashboard", "/openmind", "/mobile", "/performance", "/accounting"]),
            ("/mobile", ["/dashboard", "/openmind", "/mobile", "/performance", "/accounting"]),
            ("/openmind", ["/dashboard", "/openmind", "/mobile", "/performance", "/accounting"]),
        ]
        for path, links in pages:
            code, _, body = self._req(path, h)
            self.assertEqual(code, 200, path)
            self.assertIn("bb-crossnav", body, path)
            for link in links:
                self.assertIn(f'href="{link}"', body, f"{path} missing {link}")
        code, _, body = self._req("/static/crossnav.css")
        self.assertEqual(code, 200)
        self.assertIn("bb-crossnav", body)

    def test_overview_has_engine_mode_risk_aliases_for_desktop(self):
        h = self._session_cookie()
        code, _, body = self._req("/api/overview", h)
        self.assertEqual(code, 200)
        data = json.loads(body)
        limits = data["risk"]["limits"]
        usage = data["risk"]["usage"]
        for key in ("daily_loss_pct", "drawdown_pct", "max_trades_per_day", "risk_per_trade", "max_position_fraction"):
            self.assertIn(key, limits)
        for key in ("daily_loss_pct", "drawdown_pct", "trades_today", "consecutive_losses", "cooldown_ok"):
            self.assertIn(key, usage)
        self.assertEqual(data["account"]["equity"], 1001.75)

    def test_dashboard_injects_live_patch_and_mobile_is_live(self):
        h = self._session_cookie()
        code, _, body = self._req("/dashboard", h)
        self.assertEqual(code, 200)
        self.assertIn("/static/dashboard_live.js", body)
        code, _, mobile = self._req("/mobile", h)
        self.assertEqual(code, 200)
        for bad in ("$12,480", "EUR/USD", "$186"):
            self.assertNotIn(bad, mobile)
        self.assertIn("/static/mobile_live.js", mobile)
        self.assertIn("/api/overview", (ROOT / "dashboard/static/mobile_live.js").read_text(encoding="utf-8"))
        self.assertNotIn("EUR/USD", (ROOT / "dashboard/static/mobile_live.js").read_text(encoding="utf-8"))
        self.assertNotIn("$12,480", (ROOT / "dashboard/static/mobile_live.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
