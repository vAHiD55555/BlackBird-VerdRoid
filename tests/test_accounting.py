"""Tests for the accounting ledger, two-source reconciliation, endpoints and live mobile wiring."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace


def _trade(tid, symbol="BTCUSDT", side="BUY", qty=1.0, entry=100.0, exit=110.0,
           pnl=9.978, closed=1_000_000.0, fee=0.0, reason="target"):
    return {
        "id": tid, "symbol": symbol, "side": side, "qty": qty,
        "entry": entry, "exit": exit, "stop": 95.0, "target": 110.0,
        "opened": closed - 100.0, "closed": closed, "r_multiple": 1.0,
        "pnl": pnl, "fee": fee, "reason": reason,
    }


class TestAccountingUnit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.var = Path(self.tmp.name)
        self.cfg = SimpleNamespace(
            mode="paper", balance=1000.0, var_dir=self.var,
            maker_fee=0.0002, taker_fee=0.0006, symbol="BTCUSDT",
        )
        from blackbird.live import accounting
        self.acc = accounting

    def tearDown(self):
        self.tmp.cleanup()

    def write_json(self, name, data):
        (self.var / name).write_text(json.dumps(data), encoding="utf-8")

    def write_jsonl(self, name, rows):
        with (self.var / name).open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")

    def test_seeded_ledger_math_idempotence_and_physics(self):
        trades = [
            _trade("t1", closed=1_000_000.0, pnl=9.978),
            _trade("t2", symbol="ETHUSDT", side="SELL", qty=2.0, entry=200.0,
                   exit=190.0, pnl=-1.2, closed=1_003_600.0),
        ]
        # Broker cash = initial + realized - opening fees = 1000 + 8.778 - 0.30.
        self.write_json("live_state.json", {
            "equity": 1008.478, "peak_equity": 1008.478,
            "start_of_day_equity": 1000.0, "day": "2026-12-18",
            "trades_today": 2, "closed": trades, "open": None,
        })
        # Target exits stay maker (no slippage): t1 1*110*0.0002=0.022;
        # t2 2*190*0.0002=0.076. A stop/time exit would be taker+slippage.
        self.write_json("broker_paper.json", {
            "cash": 1008.478, "qty": 0.0, "entry": 0.0, "opened": 0.0,
            "fees": 0.082 + 0.24 + 0.076, "realized_pnl": 9.978 - 1.2,
            "trades": 2, "wins": 1, "initial_balance": 1000.0,
        })
        account = {
            "equity": 1008.478, "initial_balance": 1000.0,
            "realized_pnl": 8.778, "fees": 0.398, "cash": 1008.478,
            "trades": 2, "wins": 1, "source": "engine",
        }
        data = self.acc.build_accounting(self.cfg, account=account, now=1_010_000.0)
        self.assertTrue(data["ok"])
        self.assertEqual(data["initial_balance"], 1000.0)
        self.assertEqual(data["summary"]["realized_pnl"], 8.778)
        self.assertAlmostEqual(data["summary"]["fees"], 0.398, places=6)
        self.assertAlmostEqual(data["summary"]["unrealized_pnl"], 0.0)
        # B = initial + realized - fees + unrealized = 1008.38
        self.assertAlmostEqual(data["source_b"]["equity"], 1008.38, places=6)
        self.assertAlmostEqual(data["source_b"]["pnl"], 8.38, places=6)
        self.assertAlmostEqual(data["equity"]["difference"], 0.098, places=6)  # closing fees
        self.assertEqual(data["equity"]["status"], "mismatch")
        self.assertEqual(data["pnl"]["status"], "mismatch")
        self.assertEqual(data["status"], "mismatch")
        self.assertEqual(data["tag"], "اختلاف")
        # Ledger reproduces broker equity once the closing-fee double count is removed.
        rep = data["diagnostics"]["reproduced"]
        self.assertAlmostEqual(rep["closing_fee_double_count"], 0.098, places=6)
        self.assertAlmostEqual(rep["equity"], 1008.478, places=6)
        self.assertAlmostEqual(rep["difference_to_source_a"], 0.0, places=6)
        self.assertIn("کارمزد بستن", data["diagnostics"]["explanation"])

        # Ledger entries: initial + 2 trades * (realized + fee), linked + persisted.
        path = self.var / "ledger.jsonl"
        self.assertTrue(path.exists())
        lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertEqual(lines[0]["type"], "initial_balance")
        self.assertEqual(lines[0]["amount"], 1000.0)
        self.assertEqual(len(lines), 5)
        ids = {e["id"] for e in lines}
        self.assertIn("trade:t1:realized", ids)
        self.assertIn("trade:t1:fee", ids)
        self.assertIn("trade:t2:realized", ids)
        self.assertIn("trade:t2:fee", ids)
        realized_entry = next(e for e in lines if e["id"] == "trade:t1:realized")
        self.assertEqual(realized_entry["trade_id"], "t1")
        self.assertEqual(realized_entry["symbol"], "BTCUSDT")
        self.assertTrue(realized_entry["time"])
        live_entries = [e for e in data["ledger"] if e["type"] == "unrealized_pnl"]
        self.assertEqual(len(live_entries), 1)
        self.assertNotIn("unrealized:current", ids)

        # Second call and a simulated restart must not duplicate entries.
        data2 = self.acc.build_accounting(self.cfg, account=account, now=1_010_000.0)
        self.assertEqual(len(data2["persistent_ledger"]), 5)
        lines2 = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertEqual(len(lines2), 5)
        cfg2 = SimpleNamespace(**vars(self.cfg))
        data3 = self.acc.build_accounting(cfg2, account=account, now=1_010_000.0)
        self.assertEqual(len(data3["persistent_ledger"]), 5)

    def test_paper_broker_close_fee_model_stop_time_vs_target(self):
        from blackbird.live.brokers.paper import PaperBroker
        from blackbird.models import Order, Side

        maker = 0.0002
        taker = 0.0006
        slip = 0.0005

        # Target / take_profit exits are limit exits: maker fee, no slippage.
        for reason in ("target", "take_profit"):
            path = self.var / f"broker_{reason}.json"
            broker = PaperBroker(10_000.0, maker, taker, path)
            order = Order(symbol="BTCUSDT", side=Side.BUY,
                          quantity=1.0, price=100.0)
            broker.submit(order)
            self.assertAlmostEqual(broker.fees, 100.0 * maker, places=9)
            self.assertEqual(order.slippage, 0.0)
            pnl = broker.close(1.0, 110.0, reason, symbol="BTCUSDT")
            close_fee = 110.0 * maker
            entry_fee = 100.0 * maker
            self.assertAlmostEqual(pnl, (110.0 - 100.0) - close_fee - entry_fee, places=9)
            self.assertAlmostEqual(broker.fees, 100.0 * maker + close_fee, places=9)
            self.assertAlmostEqual(
                broker.cash,
                10_000.0 - 100.0 * (1 + maker) + 110.0 - close_fee,
                places=9,
            )

        # Stop / time exits are market exits: taker fee + adverse slippage on
        # the exit price used for pnl and cash.
        for reason in ("stop", "time"):
            path = self.var / f"broker_{reason}.json"
            broker = PaperBroker(10_000.0, maker, taker, path)
            order = Order(symbol="BTCUSDT", side=Side.BUY,
                          quantity=1.0, price=100.0)
            broker.submit(order)
            self.assertAlmostEqual(broker.fees, 100.0 * maker, places=9)
            pnl = broker.close(1.0, 95.0, reason, symbol="BTCUSDT")
            exit_px = 95.0 * (1.0 - slip)
            close_fee = exit_px * taker
            entry_fee = 100.0 * maker
            self.assertAlmostEqual(pnl, (exit_px - 100.0) - close_fee - entry_fee, places=9)
            self.assertAlmostEqual(broker.fees, 100.0 * maker + close_fee, places=9)
            self.assertAlmostEqual(
                broker.cash,
                10_000.0 - 100.0 * (1 + maker) + exit_px - close_fee,
                places=9,
            )

        # Short market exit pays up with slippage (adverse exit price).
        path = self.var / "broker_short_stop.json"
        broker = PaperBroker(10_000.0, maker, taker, path)
        order = Order(symbol="BTCUSDT", side=Side.SELL,
                      quantity=1.0, price=100.0)
        broker.submit(order)
        pnl = broker.close(1.0, 95.0, "stop", symbol="BTCUSDT")
        exit_px = 95.0 * (1.0 + slip)
        close_fee = exit_px * taker
        entry_fee = 100.0 * maker
        self.assertAlmostEqual(pnl, (100.0 - exit_px) - close_fee - entry_fee, places=9)
        self.assertAlmostEqual(
            broker.cash,
            10_000.0 + 100.0 - 100.0 * maker - exit_px - close_fee,
            places=9,
        )

    def test_accounting_close_fee_estimate_depends_on_exit_reason(self):
        target = self.acc._trade_fee_info(
            _trade("t1", reason="target"), self.cfg,
        )
        stop = self.acc._trade_fee_info(
            _trade("t2", reason="stop"), self.cfg,
        )
        self.assertAlmostEqual(target["open_fee"], 100.0 * 0.0006, places=8)
        self.assertAlmostEqual(target["close_fee"], 110.0 * 0.0002, places=8)
        self.assertAlmostEqual(stop["open_fee"], 100.0 * 0.0006, places=8)
        self.assertAlmostEqual(stop["close_fee"],
                               110.0 * (1.0 - 0.0005) * 0.0006, places=8)
        self.assertGreater(stop["fee"], target["fee"])
        short_stop = self.acc._trade_fee_info(
            _trade("t3", side="SELL", reason="stop"), self.cfg,
        )
        self.assertAlmostEqual(short_stop["close_fee"],
                               110.0 * (1.0 + 0.0005) * 0.0006, places=8)

    def test_cash_movements_and_match(self):
        self.cfg.maker_fee = 0.0
        self.cfg.taker_fee = 0.0
        trades = [_trade("t1", closed=1_000_000.0, pnl=5.0)]
        self.write_json("live_state.json", {
            "equity": 1034.0, "peak_equity": 1034.0,
            "start_of_day_equity": 1020.0, "day": "2026-12-18",
            "trades_today": 1, "closed": trades, "open": None,
            "cash_movements": [
                {"id": "d1", "type": "deposit", "amount": 50.0, "ts": 1_000_100.0, "note": "واریز آزمایشی"},
                {"id": "w1", "type": "withdrawal", "amount": 20.0, "ts": 1_000_200.0},
                {"id": "f1", "type": "funding", "amount": -1.0, "ts": 1_000_300.0, "symbol": "BTCUSDT"},
            ],
        })
        self.write_json("broker_paper.json", {
            "cash": 1034.0, "qty": 0.0, "fees": 0.0, "realized_pnl": 5.0,
            "trades": 1, "wins": 1, "initial_balance": 1000.0,
        })
        account = {
            "equity": 1034.0, "initial_balance": 1000.0, "realized_pnl": 5.0,
            "fees": 0.0, "cash": 1034.0, "trades": 1, "wins": 1,
        }
        data = self.acc.build_accounting(self.cfg, account=account, now=1_010_000.0)
        self.assertEqual(data["summary"]["deposits"], 50.0)
        self.assertEqual(data["summary"]["withdrawals"], 20.0)
        self.assertEqual(data["summary"]["funding"], -1.0)
        self.assertAlmostEqual(data["source_b"]["equity"], 1034.0)
        self.assertAlmostEqual(data["source_b"]["pnl"], 4.0)  # deposits/withdrawals excluded from PnL
        self.assertAlmostEqual(data["source_a"]["pnl"], 4.0)
        self.assertEqual(data["status"], "match")
        self.assertEqual(data["tag"], "تطبیق دارد")
        types = [e["type"] for e in data["persistent_ledger"]]
        self.assertIn("deposit", types)
        self.assertIn("withdrawal", types)
        self.assertIn("funding", types)

    def test_round_trip_at_entry_price_loses_entry_and_exit_fees(self):
        from blackbird.live.brokers.paper import PaperBroker
        from blackbird.models import Order, Side

        maker, taker = 0.0002, 0.0006
        for side, open_side in ((Side.BUY, "long"), (Side.SELL, "short")):
            broker = PaperBroker(1000.0, maker, taker)
            broker.submit(Order(symbol="BTCUSDT", side=side, quantity=1.0,
                                price=100.0, maker=False))
            entry_fee = 100.0 * taker
            pnl = broker.close(1.0, 100.0, "target", symbol="BTCUSDT")
            exit_fee = 100.0 * maker
            self.assertAlmostEqual(pnl, -(entry_fee + exit_fee), places=9, msg=open_side)
            self.assertAlmostEqual(broker.cash, 1000.0 - entry_fee - exit_fee,
                                   places=9, msg=open_side)
            self.assertAlmostEqual(broker.fees, entry_fee + exit_fee,
                                   places=9, msg=open_side)
            broker.record_trade(pnl)
            rec = broker.reconcile()
            self.assertTrue(rec["check"], open_side)
            self.assertAlmostEqual(rec["equity"], broker.cash, places=9)

    def test_reconcile_no_position_open_position_and_after_close(self):
        from blackbird.live.brokers.paper import PaperBroker
        from blackbird.models import Order, Side

        broker = PaperBroker(1000.0, 0.0002, 0.0006)
        rec0 = broker.reconcile()
        for key in ("initial_balance", "cash", "position_value", "equity",
                    "realized_pnl", "fees", "unrealized_pnl", "check"):
            self.assertIn(key, rec0)
        self.assertTrue(rec0["check"])
        self.assertAlmostEqual(rec0["equity"], 1000.0, places=9)

        broker.submit(Order(symbol="BTCUSDT", side=Side.BUY, quantity=1.0,
                            price=100.0, maker=False))
        rec1 = broker.reconcile({"BTCUSDT": 120.0})
        self.assertTrue(rec1["check"])
        self.assertAlmostEqual(rec1["position_value"], 120.0, places=9)
        self.assertAlmostEqual(rec1["entry_fees_open"], 0.06, places=9)
        self.assertAlmostEqual(rec1["unrealized_pnl"], 20.0 - 0.06, places=9)
        self.assertAlmostEqual(
            rec1["equity"],
            broker.initial_balance + broker.realized_pnl + rec1["unrealized_pnl"],
            places=9,
        )

        pnl = broker.close(1.0, 120.0, "target", symbol="BTCUSDT")
        broker.record_trade(pnl)
        rec2 = broker.reconcile()
        self.assertTrue(rec2["check"])
        self.assertEqual(rec2["position_value"], 0.0)
        self.assertAlmostEqual(rec2["unrealized_pnl"], 0.0, places=9)
        self.assertAlmostEqual(rec2["realized_pnl"], pnl, places=9)
        self.assertAlmostEqual(rec2["equity"], broker.cash, places=9)
        self.assertAlmostEqual(broker.cash, 1000.0 + pnl, places=9)

    def test_legacy_position_without_entry_fee_loads_and_estimates_fee(self):
        from blackbird.live.brokers.paper import PaperBroker

        maker = 0.0002  # old broker charged maker on entry
        entry_fee = 0.01 * 100.0 * maker
        self.write_json("broker_paper.json", {
            "cash": 1000.0 - 0.01 * 100.0 - entry_fee,
            "positions": {"BTCUSDT": {
                "symbol": "BTCUSDT", "qty": 0.01, "entry": 100.0,
                "opened": 900.0,
            }},
            "fees": entry_fee, "realized_pnl": 0.0, "trades": 0, "wins": 0,
            "initial_balance": 1000.0,
        })
        broker = PaperBroker(1000.0, taker_fee=0.0006,
                             path=self.var / "broker_paper.json")
        pos = broker.position("BTCUSDT")
        self.assertIsNotNone(pos)
        self.assertAlmostEqual(pos["entry_fee"], entry_fee, places=9)
        self.assertTrue(broker.reconcile({"BTCUSDT": 100.0})["check"])

    def test_missing_data_is_not_silent_zero(self):
        data = self.acc.build_accounting(self.cfg, account={}, now=1_010_000.0)
        self.assertIsNone(data["source_a"]["equity"])
        self.assertIsNone(data["source_a"]["pnl"])
        self.assertEqual(data["equity"]["status"], "missing")
        self.assertEqual(data["equity"]["tag"], "نامشخص")
        self.assertEqual(data["status"], "missing")
        self.assertEqual(data["tag"], "نامشخص")
        self.assertIn("account.equity", data["missing"])
        self.assertIn("source_a_pnl", data["missing"])
        self.assertIsNone(data["equity"]["difference"])
        # A trade-less, account-less ledger still records the configured initial balance.
        self.assertEqual(data["initial_balance"], 1000.0)

    def test_unrealized_missing_when_mark_is_stale(self):
        self.write_json("live_state.json", {
            "equity": 1000.0, "peak_equity": 1000.0, "start_of_day_equity": 1000.0,
            "day": "2026-12-18", "trades_today": 0, "closed": [],
            "open": {"symbol": "BTCUSDT", "side": "BUY", "qty": 1.0, "entry": 100.0},
        })
        self.write_json("broker_paper.json", {
            "cash": 900.0, "qty": 1.0, "entry": 100.0, "opened": 900.0,
            "fees": 0.0, "realized_pnl": 0.0, "trades": 0, "wins": 0,
            "initial_balance": 1000.0,
        })
        data = self.acc.build_accounting(
            self.cfg, account={"equity": 1000.0, "initial_balance": 1000.0}, now=1_010_000.0
        )
        self.assertIn("unrealized_mark", data["missing"])
        self.assertIsNone(data["source_b"]["equity"])
        self.assertEqual(data["status"], "missing")
        live = [e for e in data["ledger"] if e["type"] == "unrealized_pnl"][0]
        self.assertIsNone(live["amount"])


class TestAccountingHTTP(unittest.TestCase):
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
        cfg.balance = 1000.0
        cfg.var_dir = self.var
        cfg.broker = "paper"
        cfg.max_trades_day = 12
        cfg.maker_fee = 0.0002
        cfg.taker_fee = 0.0006
        cfg.daily_loss_limit = 0.02
        cfg.total_loss_limit = 0.08
        cfg.cooldown_sec = 300
        cfg.risk_per_trade = 0.005
        cfg.max_position_fraction = 0.25

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(self.server.CFG, k, v)
        self.tmp.cleanup()

    def request(self, method, path, headers=None, body=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = dict(headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
            hdrs["Content-Length"] = str(len(raw))
        conn.request(method, path, body=raw, headers=hdrs)
        res = conn.getresponse()
        data = res.read()
        try:
            payload = json.loads(data.decode("utf-8")) if data else {}
        except json.JSONDecodeError:
            payload = {"_raw": data.decode("utf-8", "replace")}
        out = (res.status, dict(res.getheaders()), payload)
        conn.close()
        return out

    def cookie(self, role="user"):
        sess = self.server.ACCESS.create_session(
            f"{role}-acct@blackbird.ir", "Acct", "", f"sub-{role}-acct", role
        )
        return {"Cookie": f"bb_session={sess.token}"}

    def seed_engine(self):
        trade = _trade("t1", closed=1_000_000.0, pnl=9.978)
        (self.var / "trades.jsonl").write_text(json.dumps(trade) + "\n", encoding="utf-8")
        (self.var / "live_state.json").write_text(json.dumps({
            "equity": 1009.918, "peak_equity": 1012.0,
            "start_of_day_equity": 1000.0, "day": "2026-12-18",
            "trades_today": 1, "closed": [trade], "open": None,
            "updated": time.time(), "halted": False,
        }), encoding="utf-8")
        (self.var / "broker_paper.json").write_text(json.dumps({
            "cash": 1009.918, "qty": 0.0, "entry": 0.0, "opened": 0.0,
            "fees": 0.082, "realized_pnl": 9.978, "trades": 1, "wins": 1,
            "initial_balance": 1000.0,
        }), encoding="utf-8")
        (self.var / "engine_status.json").write_text(json.dumps({
            "at": "test", "seconds": 0.1, "executed": False, "error": "",
            "snapshot": {
                "ts": time.time(), "price": 110.0, "symbol": "BTCUSDT",
                "stale_seconds": 180, "mode": "paper", "kill_switch": False,
                "feed_stale": False,
            },
        }), encoding="utf-8")

    def test_auth_accounting_endpoints_and_reconcile_mismatch(self):
        self.seed_engine()
        for path in ("/api/accounting", "/api/accounting/reconcile"):
            status, _, _ = self.request("GET", path)
            self.assertEqual(status, 401)
        status, headers, _ = self.request("GET", "/accounting")
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("Location"), "/")

        status, _, body = self.request("GET", "/api/accounting", headers=self.cookie())
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["paper_only"])
        self.assertEqual(body["ledger_path"], "var/ledger.jsonl")
        self.assertTrue((self.var / "ledger.jsonl").exists())
        self.assertEqual(body["source_a"]["equity"], 1009.918)
        self.assertAlmostEqual(body["source_b"]["equity"], 1009.896, places=6)
        self.assertAlmostEqual(body["equity"]["difference"], 0.022, places=6)
        self.assertEqual(body["equity"]["status"], "mismatch")
        self.assertEqual(body["equity"]["tag"], "اختلاف")
        self.assertEqual(body["tag"], "اختلاف")
        self.assertAlmostEqual(body["diagnostics"]["reproduced"]["equity"], 1009.918, places=6)
        self.assertGreaterEqual(len(body["ledger"]), 4)

        status, _, rec = self.request("GET", "/api/accounting/reconcile", headers=self.cookie())
        self.assertEqual(status, 200)
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["equity"]["status"], "mismatch")
        self.assertEqual(rec["pnl"]["status"], "mismatch")
        self.assertIn("source_a", rec)
        self.assertIn("source_b", rec)
        self.assertIn("explanation", rec["diagnostics"])
        self.assertNotIn("ledger", rec)

    def test_pages_have_cross_panel_nav_and_live_assets(self):
        self.seed_engine()
        hdr = self.cookie()
        status, _, page = self.request("GET", "/accounting", headers=hdr)
        self.assertEqual(status, 200)
        html = page.get("_raw", "")
        self.assertIn('dir="rtl"', html)
        self.assertIn("حسابداری", html)
        self.assertIn("/static/accounting.js", html)
        self.assertIn("/static/accounting.css", html)
        for link in ("/dashboard", "/openmind", "/mobile", "/performance", "/accounting"):
            self.assertIn(f'href="{link}"', html)

        for path, asset in (("/dashboard", "/static/dashboard_live.js"),
                            ("/performance", "/static/performance.js"),
                            ("/openmind", "/static/openmind.js")):
            status, _, page = self.request("GET", path, headers=hdr)
            self.assertEqual(status, 200, path)
            html = page.get("_raw", "")
            self.assertIn(asset, html)
            for link in ("/dashboard", "/openmind", "/mobile", "/performance", "/accounting"):
                self.assertIn(f'href="{link}"', html, f"{path} missing {link}")

        status, _, mobile = self.request("GET", "/mobile", headers=hdr)
        self.assertEqual(status, 200)
        mhtml = mobile.get("_raw", "")
        self.assertIn("/static/mobile_live.js", mhtml)
        self.assertIn("مدل کشیک", mhtml)
        self.assertIn("/static/model_onduty.js", mhtml)
        self.assertIn("location.assign('/performance')", mhtml)
        for link in ("/dashboard", "/openmind", "/mobile", "/performance", "/accounting"):
            self.assertIn(f'href="{link}"', mhtml)

    def test_overview_risk_aliases_are_filled(self):
        self.seed_engine()
        status, _, body = self.request("GET", "/api/overview", headers=self.cookie())
        self.assertEqual(status, 200)
        risk = body["risk"]
        self.assertAlmostEqual(risk["limits"]["risk_per_trade"], 0.005)
        self.assertEqual(risk["limits"]["max_trades_per_day"], 12)
        self.assertAlmostEqual(risk["limits"]["drawdown_pct"], 0.08)
        self.assertAlmostEqual(risk["usage"]["drawdown_pct"], (1012.0 - 1009.918) / 1012.0, places=5)
        self.assertAlmostEqual(risk["usage"]["daily_loss_pct"], 0.0)
        self.assertEqual(risk["usage"]["trades_today"], 1)
        self.assertIsNotNone(risk["usage"]["headroom_drawdown_pct"])
        self.assertIsNotNone(risk["limits"]["max_position_fraction"])

    def test_mobile_html_has_no_demo_strings(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / "dashboard/mobile.html").read_text(encoding="utf-8")
        for demo in ("$12,480", "EUR/USD", "$186"):
            self.assertNotIn(demo, html)
        js = (root / "dashboard/static/mobile_live.js").read_text(encoding="utf-8")
        for endpoint in ("/api/overview", "/api/positions", "/api/techniques",
                         "/api/news", "/api/accounting", "/api/accounting/reconcile"):
            self.assertIn(endpoint, js)
        self.assertNotIn("EUR/USD", js)
        self.assertIn("نامشخص", js)


if __name__ == "__main__":
    unittest.main()
