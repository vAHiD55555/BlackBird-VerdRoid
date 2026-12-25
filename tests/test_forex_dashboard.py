# -*- coding: utf-8 -*-
"""Tests for the read-only Forex dashboard tab, endpoint and isolation."""
from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from blackbird.live.config import LiveConfig
from blackbird.live.forex_dashboard import build_forex_overview

ROOT = Path(__file__).resolve().parent.parent


def _write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _write_jsonl(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
        encoding="utf-8",
    )


def _seed_main_files(tmp: Path) -> None:
    """Crypto/main account files with distinctive values that must not leak."""
    _write_json(tmp / "live_state.json", {
        "equity": 7777.0, "day": time.strftime("%Y-%m-%d", time.gmtime()),
        "start_of_day_equity": 7777.0, "peak_equity": 8000.0,
        "trades_today": 9, "halted": True, "halt_reason": "main_drawdown",
        "closed": [{
            "id": "main-1", "symbol": "BTCUSDT", "side": "BUY", "qty": 1.0,
            "entry": 50000.0, "exit": 51000.0, "stop": 0.0, "target": 0.0,
            "opened": time.time() - 100, "closed": time.time(),
            "r_multiple": 1.0, "pnl": 999.0, "fee": 12.34, "reason": "target",
        }],
    })
    _write_json(tmp / "broker_paper.json", {
        "cash": 7777.0, "qty": 5.0, "entry": 50000.0, "fees": 123.45,
        "swaps": 7.0, "symbol": "BTCUSDT",
    })
    _write_jsonl(tmp / "trades.jsonl", [{
        "id": "main-2", "symbol": "BTCUSDT", "side": "BUY", "qty": 1.0,
        "entry": 1.0, "exit": 2.0, "stop": 0.0, "target": 0.0,
        "opened": 0.0, "closed": time.time(), "r_multiple": 1.0,
        "pnl": 888.0, "fee": 10.0, "reason": "target",
    }])
    (tmp / "spool").mkdir(parents=True, exist_ok=True)
    (tmp / "spool" / "HALT").write_text("main_drawdown", encoding="utf-8")
    _write_jsonl(tmp / "journal" / "alpha.jsonl", [{
        "index": 0, "kind": "fx_quote", "prev_hash": "0", "hash": "h",
        "payload": json.dumps({
            "symbol": "BTCUSDT", "bid": 9.99, "ask": 10.01, "mid": 10.0,
            "source": "main-feed",
        }),
    }])


def _seed_forex_files(tmp: Path, now: float) -> None:
    today = time.strftime("%Y-%m-%d", time.gmtime(now))
    # Keep "today" trades inside the current UTC day even when the test runs
    # just after 00:00 UTC (a relative now-1800 would fall on yesterday).
    day_start = (int(now) // 86400) * 86400.0
    span = max(0.0, now - day_start)
    t1_opened, t1_closed = day_start + span * 0.10, day_start + span * 0.40
    t2_opened, t2_closed = day_start + span * 0.20, day_start + span * 0.70
    old_closed = day_start - 3600.0
    _write_json(tmp / "live_state_forex.json", {
        "equity": 92.5, "day": today, "start_of_day_equity": 100.0,
        "peak_equity": 100.0, "trades_today": 2, "halted": False,
        "halt_reason": "", "cycles": 4, "updated": now,
        "closed": [
            {"id": "fx-1", "symbol": "EURUSD", "side": "BUY", "qty": 10000.0,
             "entry": 1.0850, "exit": 1.0860, "stop": 1.0840, "target": 1.0860,
             "opened": t1_opened, "closed": t1_closed, "r_multiple": 1.0,
             "pnl": 5.0, "fee": 0.5, "reason": "target"},
            {"id": "fx-2", "symbol": "EURUSD", "side": "SELL", "qty": 10000.0,
             "entry": 1.0870, "exit": 1.0871, "stop": 1.0900, "target": 1.0800,
             "opened": t2_opened, "closed": t2_closed, "r_multiple": -0.2,
             "pnl": -1.0, "fee": 0.2, "reason": "time"},
            {"id": "fx-old", "symbol": "GBPUSD", "side": "BUY", "qty": 10000.0,
             "entry": 1.2600, "exit": 1.2580, "stop": 1.2580, "target": 1.2650,
             "opened": old_closed - 3600.0, "closed": old_closed, "r_multiple": -1.0,
             "pnl": -20.0, "fee": 1.0, "reason": "stop"},
        ],
    })
    _write_json(tmp / "broker_forex_paper.json", {
        "cash": 93.0, "qty": -10000.0, "entry": 1.087, "opened": now - 300,
        "fees": 0.75, "swaps": 0.1, "symbol": "EURUSD", "ts": now,
    })
    _write_json(tmp / "spool_forex" / "proposals" / "fx-order-1.json", {
        "id": "fx-order-1", "ts": now - 300, "symbol": "EURUSD",
        "side": "SELL", "entry": 1.087, "stop": 1.090, "target": 1.080,
        "scout": "rulebook",
    })
    _write_jsonl(tmp / "journal" / "alpha_forex.jsonl", [{
        "index": 0, "kind": "fx_quote", "prev_hash": "0", "hash": "h",
        "payload": json.dumps({
            "symbol": "EURUSD", "bid": 1.0868, "ask": 1.0869,
            "mid": 1.08685, "spread_bps": 0.9, "source": "ScoreCM.com",
            "timestamp": "2026-12-22T10:00:00Z", "age_seconds": 1.0,
            "commission_model": "spread_only_unverified",
        }),
    }])


def _call_endpoint(method: str, path: str, auth: str | None = "admin") -> dict:
    from blackbird import server

    body = json.dumps({}).encode("utf-8")
    headers = {
        "User-Agent": "blackbird-test", "Origin": "http://testserver",
        "Host": "testserver", "Content-Length": str(len(body)),
    }
    if auth:
        role = "admin" if auth == "admin" else "user"
        sess = server.ACCESS.create_session(
            f"{role}-forex@org.local", "FX", "", f"sub-{role}", role)
        headers["Cookie"] = f"bb_session={sess.token}"
    handler = server.Handler.__new__(server.Handler)
    handler.command = method
    handler.path = path
    handler.rfile = io.BytesIO(body)
    handler.headers = headers
    handler.wfile = io.BytesIO()
    handler.client_address = ("127.0.0.1", 0)
    captured = {}

    def _json(obj, code=200, extra=None):
        captured["code"] = code
        captured["body"] = obj

    def _html(*args, **kwargs):
        captured["code"] = kwargs.get("code", 200)
        captured["body"] = args[0] if args else None

    handler._json = _json
    handler._html = _html
    handler.do_GET()
    return captured


class ForexDashboardOverviewTests(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.tmp = Path(tempfile.mkdtemp())
        _seed_main_files(self.tmp)
        _seed_forex_files(self.tmp, self.now)
        self.cfg = LiveConfig(symbol="BTCUSDT", balance=1000.0,
                              forex_balance=100.0, forex_enabled=True,
                              var_dir=self.tmp)
        self.env = {
            "BLACKBIRD_FOREX_ENABLED": "1",
            "BLACKBIRD_FOREX_BALANCE": "100",
        }

    def test_forex_overview_reads_only_forex_files(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            fx = build_forex_overview(cfg=self.cfg, now=self.now)
        self.assertEqual(fx["source"], "forex-paper")
        self.assertTrue(fx["paper_only"])
        self.assertTrue(fx["enabled"])
        self.assertEqual(fx["budget"], 100.0)
        self.assertEqual(fx["equity"], 92.5)
        self.assertEqual(fx["cash"], 93.0)
        self.assertEqual(fx["fees_total"], 0.75)
        self.assertEqual(fx["swaps_total"], 0.1)
        self.assertAlmostEqual(fx["daily_loss"], 0.075, places=6)
        self.assertAlmostEqual(fx["drawdown"], 0.075, places=6)
        self.assertEqual(fx["limits"]["daily_loss_limit"], 0.04)
        self.assertEqual(fx["limits"]["total_loss_limit"], 0.12)
        self.assertAlmostEqual(fx["realized_pnl_today"], 4.0, places=6)
        self.assertAlmostEqual(fx["fees_today"], 0.7, places=6)
        self.assertEqual(fx["trades_today"], 2)
        self.assertIsNone(fx["waiting_reason"])
        self.assertEqual(fx["symbols"], ["EURUSD"])
        self.assertEqual(fx["configured_symbols"], [])
        self.assertEqual(fx["observed_symbols"], ["EURUSD"])
        # Main crypto values never leak into the Forex payload.
        self.assertNotIn(7777.0, [fx["equity"], fx["cash"], fx["budget"]])
        self.assertNotEqual(fx["halt_reason"], "main_drawdown")
        self.assertFalse(fx["halted"])

    def test_open_position_uses_forex_broker_and_proposal_levels(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            fx = build_forex_overview(cfg=self.cfg, now=self.now)
        pos = fx["open_position"]
        self.assertIsNotNone(pos)
        self.assertEqual(pos["symbol"], "EURUSD")
        self.assertEqual(pos["side"], "SELL")
        self.assertEqual(pos["qty"], 10000.0)
        self.assertEqual(pos["entry"], 1.087)
        self.assertEqual(pos["stop"], 1.09)
        self.assertEqual(pos["target"], 1.08)

    def test_last_quote_and_recent_trade_reasons(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            fx = build_forex_overview(cfg=self.cfg, now=self.now)
        quote = fx["last_quote"]
        self.assertIsNotNone(quote)
        self.assertEqual(quote["symbol"], "EURUSD")
        self.assertAlmostEqual(quote["mid"], 1.08685)
        self.assertEqual(quote["source"], "ScoreCM.com")
        self.assertEqual(quote["bid"], 1.0868)
        reasons = [t["reason"] for t in fx["recent_trades"]]
        self.assertIn("target", reasons)
        self.assertIn("time", reasons)
        self.assertIn("stop", reasons)

    def test_forex_halt_uses_separate_spool_and_ledger(self):
        (self.tmp / "spool_forex" / "HALT").write_text(
            "forex_budget_exhausted", encoding="utf-8")
        with mock.patch.dict(os.environ, self.env, clear=False):
            fx = build_forex_overview(cfg=self.cfg, now=self.now)
        self.assertTrue(fx["halted"])
        self.assertEqual(fx["halt_reason"], "forex_budget_exhausted")
        self.assertTrue(fx["halt_sources"]["spool_halted"])
        # Main halt is separate and does not override the Forex reason.
        self.assertFalse(fx["halt_sources"]["ledger_halted"])
        self.assertEqual((self.tmp / "spool" / "HALT").read_text(encoding="utf-8"),
                         "main_drawdown")

    def test_main_files_are_not_modified(self):
        watched = [
            self.tmp / "live_state.json", self.tmp / "broker_paper.json",
            self.tmp / "trades.jsonl", self.tmp / "spool" / "HALT",
            self.tmp / "journal" / "alpha.jsonl",
        ]
        before = {p: p.read_bytes() for p in watched}
        with mock.patch.dict(os.environ, self.env, clear=False):
            build_forex_overview(cfg=self.cfg, now=self.now)
        after = {p: p.read_bytes() for p in watched}
        self.assertEqual(before, after)


class ForexDashboardWaitingTests(unittest.TestCase):
    def test_no_forex_symbol_renders_enabled_with_waiting_state(self):
        tmp = Path(tempfile.mkdtemp())
        _seed_main_files(tmp)
        cfg = LiveConfig(symbol="BTCUSDT", balance=1000.0,
                         forex_balance=100.0, forex_enabled=True,
                         var_dir=tmp)
        with mock.patch.dict(os.environ, {
                "BLACKBIRD_FOREX_ENABLED": "1",
                "BLACKBIRD_FOREX_BALANCE": "100"}, clear=False):
            fx = build_forex_overview(cfg=cfg)
        self.assertTrue(fx["enabled"])
        self.assertEqual(fx["budget"], 100.0)
        self.assertEqual(fx["symbols"], [])
        self.assertEqual(fx["configured_symbols"], [])
        self.assertEqual(fx["waiting_reason"], "waiting_for_forex_symbol")
        self.assertIsNone(fx["equity"])
        self.assertIsNone(fx["cash"])
        self.assertIsNone(fx["open_position"])
        self.assertIsNone(fx["last_quote"])
        self.assertEqual(fx["recent_trades"], [])
        self.assertFalse(fx["halted"])
        self.assertFalse(fx["data_available"])

    def test_symbol_without_live_quote_waits_and_invents_nothing(self):
        tmp = Path(tempfile.mkdtemp())
        cfg = LiveConfig(symbol="EURUSD", forex_enabled=True,
                         forex_balance=100.0, var_dir=tmp)
        with mock.patch.dict(os.environ, {
                "BLACKBIRD_FOREX_ENABLED": "1",
                "BLACKBIRD_FOREX_BALANCE": "100"}, clear=False):
            fx = build_forex_overview(cfg=cfg)
        self.assertEqual(fx["symbols"], ["EURUSD"])
        self.assertEqual(fx["configured_symbols"], ["EURUSD"])
        self.assertEqual(fx["waiting_reason"], "waiting_for_live_quote")
        self.assertIsNone(fx["last_quote"])
        self.assertIsNone(fx["equity"])
        self.assertIsNone(fx["open_position"])

    def test_disabled_flag_reports_off(self):
        tmp = Path(tempfile.mkdtemp())
        cfg = LiveConfig(symbol="EURUSD", forex_enabled=False,
                         forex_balance=100.0, var_dir=tmp)
        with mock.patch.dict(os.environ, {
                "BLACKBIRD_FOREX_ENABLED": "0",
                "BLACKBIRD_FOREX_BALANCE": "100"}, clear=False):
            fx = build_forex_overview(cfg=cfg)
        self.assertFalse(fx["enabled"])
        self.assertEqual(fx["budget"], 100.0)
        self.assertEqual(fx["waiting_reason"], "forex_disabled")


class ForexDashboardEndpointTests(unittest.TestCase):
    def test_forex_endpoint_requires_session(self):
        captured = _call_endpoint("GET", "/api/forex/overview", auth=None)
        self.assertEqual(captured["code"], 401)

    def test_forex_endpoints_return_forex_only_payload(self):
        from blackbird import server

        now = time.time()
        tmp = Path(tempfile.mkdtemp())
        _seed_main_files(tmp)
        _seed_forex_files(tmp, now)
        cfg = LiveConfig(symbol="BTCUSDT", balance=1000.0,
                         forex_balance=100.0, forex_enabled=True,
                         var_dir=tmp)
        with mock.patch.object(server, "CFG", cfg), mock.patch.dict(
                os.environ, {"BLACKBIRD_FOREX_ENABLED": "1",
                             "BLACKBIRD_FOREX_BALANCE": "100"}, clear=False):
            for path in ("/api/forex/overview", "/api/forex"):
                captured = _call_endpoint("GET", path)
                self.assertEqual(captured["code"], 200)
                body = captured["body"]
                self.assertEqual(body["source"], "forex-paper")
                self.assertTrue(body["enabled"])
                self.assertEqual(body["budget"], 100.0)
                self.assertEqual(body["equity"], 92.5)
                self.assertEqual(body["cash"], 93.0)
                self.assertEqual(body["paths"]["spool"], "spool_forex")
                self.assertEqual(body["paths"]["ledger"], "live_state_forex.json")


class ForexDashboardSectionTests(unittest.TestCase):
    def test_dashboard_has_dedicated_persian_forex_tab(self):
        js = (ROOT / "dashboard" / "static" / "forex.js").read_text(encoding="utf-8")
        for text in (
            'href = "#forex"', 'link.dataset.nav = "forex"',
            'section.id = "forex"', "فارکس", "خط فارکس",
            'id="forexTitle"', 'id="forexEnabledPill"',
            'id="forexBudget"', 'id="forexEquity"', 'id="forexCash"',
            'id="forexPositionBody"', 'id="forexQuoteBody"',
            'id="forexDayFill"', 'id="forexDdFill"',
            'id="forexHaltBody"', 'id="forexTradesBody"',
            'id="forexWaitingCard"',
        ):
            self.assertIn(text, js)

    def test_dashboard_script_renders_forex_from_forex_endpoint(self):
        js = (ROOT / "dashboard" / "static" / "forex.js").read_text(encoding="utf-8")
        self.assertIn("renderForex", js)
        self.assertIn("/api/forex/overview", js)
        self.assertIn("waiting_for_forex_symbol", js)
        self.assertIn("waiting_for_live_quote", js)
        self.assertIn("خط فارکس", js)
        self.assertIn("خط فارکس: ", js)
        self.assertIn("کیفیت داده", js)
        self.assertIn("reference_real", js)
        self.assertIn("live_quote", js)
        self.assertIn("fx.quotes", js)
        theme = (ROOT / "dashboard" / "static" / "theme.js").read_text(encoding="utf-8")
        self.assertIn("/static/forex.js", theme)
        self.assertIn("data-forex-tab", theme)


if __name__ == "__main__":
    unittest.main()
