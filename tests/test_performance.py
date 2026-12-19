"""Tests for the live performance ledger, persistence, APIs and AI-vs-system comparison."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock


class TestPerformance(unittest.TestCase):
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

    # ---------- helpers ----------
    def request(self, method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = dict(headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
            hdrs["Content-Length"] = str(len(raw))
        conn.request(method, path, body=raw, headers=hdrs)
        response = conn.getresponse()
        data = response.read()
        try:
            payload = json.loads(data.decode("utf-8")) if data else {}
        except json.JSONDecodeError:
            payload = {"_raw": data.decode("utf-8", "replace")}
        result = (response.status, dict(response.getheaders()), payload)
        conn.close()
        return result

    def cookie(self, role="user"):
        sess = self.server.ACCESS.create_session(
            f"{role}-perf@blackbird.ir", "Perf", "", f"sub-{role}-perf", role
        )
        return {"Cookie": f"bb_session={sess.token}"}

    @staticmethod
    def trade(tid, symbol="BTCUSDT", side="BUY", opened=1000.0, closed=4600.0,
              entry=100.0, exit=110.0, qty=1.0, pnl=10.0, reason="target",
              stop=95.0, target=110.0, fee=0.2):
        return {
            "id": tid, "symbol": symbol, "side": side, "qty": qty,
            "entry": entry, "exit": exit, "stop": stop, "target": target,
            "opened": opened, "closed": closed, "r_multiple": 1.0,
            "pnl": pnl, "fee": fee, "reason": reason,
            "accounting_complete": True, "funding": 0.0,
        }

    def write_live(self, *, equity=10_000.0, peak=10_000.0, closed=None,
                   open_pos=None, day=None, trades_today=0, updated=None):
        data = {
            "equity": equity, "day": day or time.strftime("%Y-%m-%d", time.gmtime()),
            "start_of_day_equity": 10_000.0, "peak_equity": peak,
            "trades_today": trades_today, "last_trade_ts": 0.0,
            "halted": False, "halt_reason": "", "cycles": 1,
            "updated": updated if updated is not None else 10_000.0,
            "closed": list(closed or []), "open": open_pos,
        }
        (self.var / "live_state.json").write_text(json.dumps(data), encoding="utf-8")

    def write_broker(self, *, cash=10_000.0, qty=0.0, entry=0.0, opened=0.0,
                     fees=0.0, realized=0.0, trades=0, wins=0):
        (self.var / "broker_paper.json").write_text(json.dumps({
            "cash": cash, "qty": qty, "entry": entry, "opened": opened,
            "fees": fees, "ts": 10_000.0, "realized_pnl": realized,
            "trades": trades, "wins": wins, "initial_balance": 10_000.0,
        }), encoding="utf-8")

    def write_engine(self, *, price=100.0, ts=None, symbol="BTCUSDT", stale=False):
        ts = time.time() if ts is None else ts
        (self.var / "engine_status.json").write_text(json.dumps({
            "at": "test", "seconds": 0.1, "executed": False, "error": "",
            "snapshot": {
                "ts": ts, "price": price, "symbol": symbol,
                "stale_seconds": 180, "mode": "paper",
                "kill_switch": False, "feed_stale": stale,
            },
        }), encoding="utf-8")

    def write_jsonl(self, name, rows):
        with (self.var / name).open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")

    def router(self, intervals=None, stats_seconds=None, ok=True, logs=True):
        payload = {"ok": ok, "errors": {}, "stats": None, "logs": None}
        if ok:
            if intervals is not None:
                logs_rows = []
                for a, b in intervals:
                    logs_rows.append({"event": "on_duty", "start": a, "end": b, "model": "free-cf"})
                payload["logs"] = {"logs": logs_rows} if logs else None
            else:
                payload["logs"] = {"logs": []} if logs else None
            if stats_seconds is not None:
                payload["stats"] = {"on_duty_seconds": stats_seconds}
            elif intervals is not None:
                payload["stats"] = {"on_duty_seconds": sum(b - a for a, b in intervals)}
            else:
                payload["stats"] = {}
        return payload

    def call_perf(self, router=None, now=None):
        return self.perf.build_performance(
            self.server.CFG, now=now,
            router=router if router is not None else self.router(ok=False),
        )

    # ---------- tests ----------
    def test_auth_and_page_and_links(self):
        for path in ("/api/performance", "/api/performance/trades"):
            status, _, _ = self.request("GET", path)
            self.assertEqual(status, 401)
        status, headers, _ = self.request("GET", "/performance")
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("Location"), "/")

        self.write_live(equity=10_000.0, peak=10_000.0)
        with mock.patch.object(self.perf, "fetch_ai_router", return_value=self.router(ok=False)):
            status, _, body = self.request("GET", "/api/performance", headers=self.cookie("user"))
            self.assertEqual(status, 200)
            self.assertTrue(body["ok"])
            status, _, trades = self.request("GET", "/api/performance/trades",
                                             headers=self.cookie("user"))
            self.assertEqual(status, 200)
            self.assertTrue(trades["ok"])
            status, _, _ = self.request("GET", "/performance", headers=self.cookie("user"))
            self.assertEqual(status, 200)
        # page HTML is RTL Persian and references only local assets
        status, headers, page = self.request("GET", "/performance", headers=self.cookie("user"))
        html = page.get("_raw", "")
        self.assertEqual(status, 200)
        self.assertIn('dir="rtl"', html)
        self.assertIn("کارنامه و عملکرد", html)
        self.assertIn("/static/performance.js", html)
        self.assertNotIn("blackbird-ai-router", html)
        # links are injected into the existing mobile and desktop dashboard pages
        status, _, mobile = self.request("GET", "/mobile", headers=self.cookie("user"))
        self.assertEqual(status, 200)
        self.assertIn("location.assign('/performance')", mobile.get("_raw", ""))
        status, _, dash = self.request("GET", "/dashboard", headers=self.cookie("user"))
        self.assertEqual(status, 200)
        self.assertIn('href="/performance"', dash.get("_raw", ""))

    def test_summary_seed_persistence_and_restart(self):
        t0 = 1_000_000.0
        trades = [
            self.trade("t1", "BTCUSDT", "BUY", t0, t0 + 3600, 100.0, 110.0, 1.0,
                       pnl=120.0, reason="target", stop=95.0, target=110.0),
            self.trade("t2", "ETHUSDT", "SELL", t0 + 4000, t0 + 7600, 2000.0, 2015.0, 1.0,
                       pnl=-30.0, reason="stop", stop=2015.0, target=1900.0),
        ]
        self.write_live(equity=10_090.0, peak=11_000.0, closed=trades,
                        updated=t0 + 9000.0, trades_today=2)
        self.write_broker(cash=10_090.0, fees=3.5, realized=90.0, trades=2, wins=1)
        self.write_jsonl("equity_snapshots.jsonl", [
            {"ts": t0, "equity": 10_000.0, "peak_equity": 10_000.0},
            {"ts": t0 + 1800, "equity": 11_000.0, "peak_equity": 11_000.0},
            {"ts": t0 + 3600, "equity": 10_500.0, "peak_equity": 11_000.0},
            {"ts": t0 + 5400, "equity": 10_090.0, "peak_equity": 11_000.0},
        ])
        perf = self.call_perf(now=t0 + 9000.0)
        s = perf["summary"]
        self.assertEqual(s["closed_trades"], 2)
        self.assertEqual(s["wins"], 1)
        self.assertEqual(s["losses"], 1)
        self.assertAlmostEqual(s["win_rate_pct"], 50.0)
        self.assertAlmostEqual(s["realized_pnl"], 90.0)
        self.assertAlmostEqual(s["fees_paid"], 3.5)
        self.assertEqual(s["floating_pnl"], 0.0)
        self.assertAlmostEqual(s["equity"], 10_090.0)
        self.assertAlmostEqual(s["peak_equity"], 11_000.0)
        expected_dd = (11_000.0 - 10_090.0) / 11_000.0 * 100.0
        self.assertAlmostEqual(s["drawdown_from_peak_pct"], expected_dd, places=2)
        self.assertAlmostEqual(s["max_drawdown_pct"], expected_dd, places=2)
        self.assertEqual(s["trades_today"], 2)
        self.assertEqual(s["max_trades_day"], 30)
        self.assertEqual(s["open_positions"], 0)

        # six symbols always present, plus stats are real
        symbols = {row["symbol"]: row for row in perf["symbols"]}
        for sym in self.perf.SIX_SYMBOLS:
            self.assertIn(sym, symbols)
            self.assertEqual(symbols[sym]["trades"], 0 if sym not in ("BTCUSDT", "ETHUSDT") else 1)
        self.assertEqual(symbols["BTCUSDT"]["wins"], 1)
        self.assertAlmostEqual(symbols["BTCUSDT"]["realized_pnl"], 120.0)
        self.assertEqual(symbols["ETHUSDT"]["losses"], 1)
        self.assertAlmostEqual(symbols["ETHUSDT"]["realized_pnl"], -30.0)

        # persisted on disk and seeded from live_state
        trade_lines = [json.loads(x) for x in (self.var / "trades.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertEqual({x["id"] for x in trade_lines}, {"t1", "t2"})
        snap_lines = [json.loads(x) for x in (self.var / "equity_snapshots.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertGreaterEqual(len(snap_lines), 5)
        self.assertEqual(snap_lines[-1]["equity"], 10_090.0)

        # drawdown series from peak to trough
        series = perf["series"]["equity"]
        self.assertGreaterEqual(len(series), 4)
        dd_values = [p["drawdown_pct"] for p in series]
        self.assertGreaterEqual(max(dd_values), expected_dd - 0.01)

        # simulate restart with no live_state: trades and equity history survive
        (self.var / "live_state.json").unlink()
        restarted = self.call_perf(now=t0 + 10_000.0)
        self.assertEqual(restarted["summary"]["closed_trades"], 2)
        self.assertAlmostEqual(restarted["summary"]["realized_pnl"], 90.0)
        self.assertAlmostEqual(restarted["summary"]["equity"], 10_090.0)
        self.assertGreaterEqual(len(restarted["series"]["equity"]), 4)
        # no duplicate seeding
        trade_lines2 = [json.loads(x) for x in (self.var / "trades.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertEqual(len(trade_lines2), 2)

    def test_trades_api_fields_filters_and_ai_classification(self):
        t0 = 1_000_000.0
        rows = [
            self.trade("t1", "BTCUSDT", "BUY", t0, t0 + 3600, 100.0, 110.0, 2.0,
                       pnl=20.0, reason="target", stop=95.0, target=110.0, fee=0.3),
            self.trade("t2", "ETHUSDT", "SELL", t0 + 4000, t0 + 7600, 2000.0, 2015.0, 1.0,
                       pnl=-15.0, reason="stop", stop=2015.0, target=1900.0, fee=0.4),
            self.trade("t3", "SOLUSDT", "BUY", t0 + 8000, t0 + 9000, 50.0, 50.0, 1.0,
                       pnl=0.0, reason="reversal", stop=49.0, target=55.0, fee=0.1),
        ]
        self.write_live(equity=10_005.0, peak=10_005.0, closed=rows, updated=t0 + 9500.0)
        router = self.router(intervals=[(t0, t0 + 3600)])
        with mock.patch.object(self.perf, "fetch_ai_router", return_value=router):
            status, _, body = self.request("GET", "/api/performance/trades",
                                           headers=self.cookie("user"))
            self.assertEqual(status, 200)
            self.assertEqual(body["total"], 3)
            self.assertTrue(body["ai_duty_available"])
            trades = body["trades"]
            self.assertEqual([t["id"] for t in trades], ["t3", "t2", "t1"])
            latest = trades[-1]
            self.assertEqual(latest["symbol"], "BTCUSDT")
            self.assertEqual(latest["side"], "LONG")
            self.assertEqual(latest["size"], 2.0)
            self.assertEqual(latest["stop"], 95.0)
            self.assertEqual(latest["target"], 110.0)
            self.assertEqual(latest["reason"], "target")
            self.assertAlmostEqual(latest["pnl_usd"], 20.0)
            self.assertAlmostEqual(latest["pnl_pct"], 10.0)
            self.assertIs(latest["ai_assisted"], True)
            self.assertIs(trades[1]["ai_assisted"], False)
            self.assertIs(trades[0]["ai_assisted"], False)

            status, _, body = self.request("GET", "/api/performance/trades?symbol=ETHUSDT&side=SHORT",
                                           headers=self.cookie("user"))
            self.assertEqual(status, 200)
            self.assertEqual([t["id"] for t in body["trades"]], ["t2"])
            self.assertEqual(body["trades"][0]["side"], "SHORT")
            status, _, body = self.request("GET", "/api/performance/trades?limit=1",
                                           headers=self.cookie("user"))
            self.assertEqual(status, 200)
            self.assertEqual(body["count"], 1)
            self.assertEqual(body["total"], 3)
            self.assertEqual(body["trades"][0]["id"], "t3")

        # missing router: trade classification is unknown, not guessed
        with mock.patch.object(self.perf, "fetch_ai_router", return_value=self.router(ok=False)):
            status, _, body = self.request("GET", "/api/performance/trades",
                                           headers=self.cookie("user"))
            self.assertEqual(status, 200)
            self.assertFalse(body["ai_duty_available"])
            self.assertIsNone(body["trades"][0]["ai_assisted"])

    def test_ai_vs_system_hours_verdict_and_idle_excluded(self):
        t0 = 1_000_000.0
        rows = [
            self.trade("t1", "BTCUSDT", "BUY", t0, t0 + 3600, 100.0, 101.0, 1.0,
                       pnl=100.0, reason="target"),
            self.trade("t2", "ETHUSDT", "BUY", t0 + 5000, t0 + 8600, 100.0, 99.9, 1.0,
                       pnl=-20.0, reason="stop"),
            self.trade("t3", "SOLUSDT", "BUY", t0 + 9000, t0 + 12600, 50.0, 50.1, 1.0,
                       pnl=50.0, reason="target"),
        ]
        self.write_live(equity=10_130.0, peak=10_130.0, closed=rows, updated=t0 + 12600.0)
        # Heartbeats every 300s for 900s -> 0.25 running hours.
        self.write_jsonl("equity_snapshots.jsonl", [
            {"ts": t0, "equity": 10_000.0, "peak_equity": 10_000.0},
            {"ts": t0 + 300, "equity": 10_010.0, "peak_equity": 10_010.0},
            {"ts": t0 + 600, "equity": 10_020.0, "peak_equity": 10_020.0},
            {"ts": t0 + 900, "equity": 10_030.0, "peak_equity": 10_030.0},
        ])
        # Model on duty for one idle hour before market activity + during trade t1.
        router = self.router(intervals=[(t0 - 3600, t0), (t0, t0 + 3600)])
        perf = self.call_perf(router=router, now=t0 + 12600.0)
        cmp = perf["ai_vs_system"]
        self.assertTrue(cmp["available"])
        self.assertAlmostEqual(cmp["model_answering_hours"], 2.0, places=3)
        self.assertEqual(cmp["active_trading_hours"], 3.0)
        # running hours counts heartbeat gaps only (900s), not idle/downtime
        self.assertLess(cmp["total_running_hours"], 0.3)
        self.assertAlmostEqual(cmp["total_running_hours"], 0.25, places=3)

        ai = cmp["ai_assisted"]
        system = cmp["system_only"]
        self.assertAlmostEqual(ai["active_hours"], 1.0, places=3)
        self.assertEqual(ai["trades"], 1)
        self.assertAlmostEqual(ai["realized_pnl"], 100.0)
        self.assertAlmostEqual(ai["pnl_per_active_hour"], 100.0, places=3)

        self.assertAlmostEqual(system["active_hours"], 2.0, places=3)
        self.assertEqual(system["trades"], 2)
        self.assertAlmostEqual(system["realized_pnl"], 30.0)
        self.assertAlmostEqual(system["pnl_per_active_hour"], 15.0, places=3)

        verdict = cmp["verdict"]
        self.assertEqual(verdict["winner"], "ai")
        self.assertIn("مدل", verdict["verdict_fa"])
        self.assertTrue(verdict["sample_small"])
        self.assertIn("نمونه کوچک", verdict["note_fa"])

    def test_ai_vs_system_large_sample_no_small_note(self):
        t0 = 1_000_000.0
        rows = []
        symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "LINKUSDT"]
        for i, sym in enumerate(symbols):
            rows.append(self.trade(
                f"t{i}", sym, "BUY", t0 + i * 7200, t0 + i * 7200 + 7200,
                100.0, 101.0, 1.0, pnl=10.0 if i else -20.0,
                reason="target",
            ))
        self.write_live(equity=10_090.0, peak=10_090.0, closed=rows, updated=t0 + 40000.0)
        router = self.router(intervals=[(t0, t0 + 7200)])  # only first trade has AI
        perf = self.call_perf(router=router, now=t0 + 40000.0)
        cmp = perf["ai_vs_system"]
        self.assertFalse(cmp["verdict"]["sample_small"])
        self.assertIsNone(cmp["verdict"]["note_fa"])
        self.assertEqual(cmp["ai_assisted"]["trades"], 1)
        self.assertEqual(cmp["system_only"]["trades"], 4)
        self.assertEqual(cmp["verdict"]["winner"], "system")

    def test_missing_duty_data_shows_unknown(self):
        t0 = 1_000_000.0
        self.write_live(equity=10_050.0, peak=10_050.0,
                        closed=[self.trade("t1", opened=t0, closed=t0 + 3600, pnl=50.0)],
                        updated=t0 + 4000.0)
        self.write_jsonl("equity_snapshots.jsonl", [
            {"ts": t0, "equity": 10_000.0, "peak_equity": 10_000.0},
            {"ts": t0 + 300, "equity": 10_050.0, "peak_equity": 10_050.0},
        ])
        # router unreachable
        perf = self.call_perf(router=self.router(ok=False), now=t0 + 4000.0)
        cmp = perf["ai_vs_system"]
        self.assertFalse(cmp["available"])
        self.assertIsNone(cmp["model_answering_hours"])
        for side in ("ai_assisted", "system_only"):
            for key in ("active_hours", "trades", "realized_pnl", "pnl_per_active_hour"):
                self.assertIsNone(cmp[side][key])
        self.assertIn("نامشخص", cmp["verdict"]["verdict_fa"])
        self.assertIn("ai_vs_system", perf["missing"])
        self.assertIsNotNone(cmp["total_running_hours"])

        # stats total only, no intervals: hours known, sides stay unknown
        router = {"ok": True, "errors": {}, "stats": {"on_duty_hours": 2.0}, "logs": {"logs": []}}
        perf = self.call_perf(router=router, now=t0 + 4000.0)
        cmp = perf["ai_vs_system"]
        self.assertFalse(cmp["available"])
        self.assertAlmostEqual(cmp["model_answering_hours"], 2.0, places=3)
        self.assertIsNone(cmp["ai_assisted"]["active_hours"])
        self.assertIsNone(cmp["ai_assisted"]["trades"])
        self.assertIsNone(cmp["system_only"]["active_hours"])

    def test_event_toggles_and_logs_parsing(self):
        intervals, sec = self.perf._duty_intervals_from_payload(
            {"logs": [
                {"event": "on_duty", "ts": 1000, "model": "m1"},
                {"event": "off_duty", "ts": 2000},
                {"event": "on_duty", "ts": 1500, "model": "m1"},
                {"event": "off_duty", "ts": 2500},
            ]},
            {"stats": {"on_duty_seconds": 999}},
        )
        self.assertEqual(intervals, [(1000.0, 2500.0)])
        self.assertEqual(sec, 999.0)

    def test_incomplete_legacy_trade_is_not_counted_as_realized_pnl(self):
        legacy = self.trade("legacy-incomplete", opened=1_000.0, closed=4_600.0)
        legacy["accounting_complete"] = False
        self.write_live(closed=[legacy])
        self.write_broker(cash=10_000.0, fees=0.2, realized=0.0, trades=1, wins=0)
        perf = self.call_perf(now=10_000.0)
        summary = perf["summary"]
        self.assertEqual(summary["closed_trades"], 1)
        self.assertEqual(summary["accounting_complete_trades"], 0)
        self.assertEqual(summary["accounting_incomplete_trades"], 1)
        self.assertIsNone(summary["realized_pnl"])
        self.assertIn("realized_pnl", perf["missing"])

    def test_floating_pnl_and_missing_mark(self):
        t0 = time.time() - 3600
        self.write_live(equity=10_005.0, peak=10_005.0, updated=t0,
                        open_pos={"symbol": "BTCUSDT", "side": "BUY", "opened": t0,
                                  "entry": 100.0, "qty": 0.5, "stop": 95.0, "target": 120.0})
        self.write_broker(cash=9_950.0, qty=0.5, entry=100.0, opened=t0, fees=0.6)
        self.write_engine(price=110.0, ts=t0 + 1800.0)
        perf = self.call_perf(now=t0 + 1800.0)
        self.assertAlmostEqual(perf["summary"]["floating_pnl"], 5.0)
        self.assertEqual(perf["summary"]["open_positions"], 1)
        self.assertEqual(perf["summary"]["open_symbol"], "BTCUSDT")
        btc = [r for r in perf["symbols"] if r["symbol"] == "BTCUSDT"][0]
        self.assertTrue(btc["open"])
        self.assertAlmostEqual(btc["floating_pnl"], 5.0)
        self.assertGreater(perf["ai_vs_system"]["active_trading_hours"], 0.0)

        # stale mark -> floating P/L unknown (never invented)
        self.write_engine(price=110.0, ts=t0 - 10_000.0)
        perf = self.call_perf(now=t0 + 1800.0)
        self.assertIsNone(perf["summary"]["floating_pnl"])
        self.assertIn("floating_pnl", perf["missing"])

    def test_store_save_persists_snapshot_and_add_closed_persists_trade(self):
        from blackbird.live.state import ClosedTrade, Store
        store = Store(self.server.CFG)
        store.mark(10_250.0)
        store.state.updated = 1_500_000.0
        store.save()
        snaps = [json.loads(x) for x in (self.var / "equity_snapshots.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertEqual(snaps[-1]["equity"], 10_250.0)
        self.assertEqual(snaps[-1]["peak_equity"], 10_250.0)

        trade = ClosedTrade(
            id="store-t1", symbol="BTCUSDT", side="BUY", qty=1.0,
            entry=100.0, exit=105.0, stop=95.0, target=105.0,
            opened=1_400_000.0, closed=1_500_000.0, r_multiple=1.0,
            pnl=5.0, fee=0.1, reason="target", funding=0.0,
            accounting_complete=True,
        )
        store.add_closed(trade)
        # fresh performance store sees the trade from JSONL even without state.closed
        lines = [json.loads(x) for x in (self.var / "trades.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertEqual(lines[-1]["id"], "store-t1")
        perf = self.call_perf(now=1_500_100.0)
        self.assertEqual(perf["summary"]["closed_trades"], 1)
        self.assertAlmostEqual(perf["summary"]["realized_pnl"], 5.0)


if __name__ == "__main__":
    unittest.main()
