"""Tests for the paper-only trader API (GET /api/positions, POST /api/trader/intent)."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import uuid
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock


class FakeFeed:
    """Offline stand-in for AutoFeed with explicit per-symbol freshness status."""

    def __init__(self, prices, *, stale=False, source="bybit", quality="real",
                 age=0.0, stale_after=180.0, error=None):
        self.prices = dict(prices)
        self.stale = stale
        self.source = source
        self.quality = quality
        self.age = age
        self.stale_after = stale_after
        self.error = error
        self.requested = []
        self.last_tick_at = time.time() - age

    def ticker(self, symbol):
        self.requested.append(symbol)
        if self.error is not None:
            raise self.error
        if symbol not in self.prices:
            raise RuntimeError(f"no price for {symbol}")
        if self.age <= 0:
            self.last_tick_at = time.time()
        return float(self.prices[symbol])

    def status_snapshot(self):
        return {
            "source": self.source,
            "quality": self.quality,
            "stale": self.stale,
            "stale_after_sec": self.stale_after,
            "last_tick_age_sec": self.age,
            "last_tick_at": self.last_tick_at,
        }


class TestTraderApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from blackbird import server
        from blackbird.live import trader_api
        cls.server = server
        cls.trader_api = trader_api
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
        self._saved = {k: getattr(cfg, k) for k in (
            "mode", "symbol", "symbols", "balance", "var_dir", "broker",
            "risk_per_trade", "max_position_fraction", "max_trades_day",
            "daily_loss_limit", "total_loss_limit", "cooldown_sec",
            "maker_fee", "taker_fee",
        )}
        cfg.mode = "paper"
        cfg.symbol = "BTCUSDT"
        cfg.symbols = ["BTCUSDT"]
        cfg.balance = 10_000.0
        cfg.var_dir = self.var
        cfg.broker = "paper"
        cfg.risk_per_trade = 0.005
        cfg.max_position_fraction = 0.20
        cfg.max_trades_day = 30
        cfg.daily_loss_limit = 0.04
        cfg.total_loss_limit = 0.12
        cfg.cooldown_sec = 600.0
        cfg.maker_fee = 0.0002
        cfg.taker_fee = 0.0006
        self.server.STATE["bird"].account.halted = False
        self.write_engine_status(price=100_000.0, ts=time.time())

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(self.server.CFG, k, v)
        self.tmp.cleanup()

    # ---------- helpers ----------
    def write_engine_status(self, *, price=100_000.0, ts=None, kill_switch=False,
                            feed_stale=False, mode="paper"):
        ts = time.time() if ts is None else ts
        path = self.var / "engine_status.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "at": "test",
            "seconds": 0,
            "executed": False,
            "error": "",
            "snapshot": {
                "ts": ts, "price": price, "symbol": "BTCUSDT",
                "stale_seconds": 180, "mode": mode,
                "kill_switch": kill_switch, "feed_stale": feed_stale,
            },
        }), encoding="utf-8")

    def write_live_state(self, **overrides):
        data = {
            "equity": 10_000.0, "day": time.strftime("%Y-%m-%d", time.gmtime()),
            "start_of_day_equity": 10_000.0, "peak_equity": 10_000.0,
            "trades_today": 0, "last_trade_ts": 0.0, "halted": False,
            "halt_reason": "", "cycles": 0, "updated": time.time(),
            "closed": [], "open": None,
        }
        data.update(overrides)
        (self.var / "live_state.json").write_text(json.dumps(data), encoding="utf-8")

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
            f"{role}-trader@blackbird.ir", "Trader", "", f"sub-{role}-trader", role
        )
        return {"Cookie": f"bb_session={sess.token}"}

    def intent(self, **overrides):
        body = {
            "idempotency_key": uuid.uuid4().hex,
            "paper_only": True,
            "action": "open",
            "side": "buy",
            "symbol": "BTCUSDT",
            "size": 0.01,
            "entry": 100_000.0,
            "stop": 99_000.0,
            "target": 103_000.0,
            "technique_id": "T01",
            "strategy_id": "",
            "reason": "unit test",
        }
        body.update(overrides)
        return body

    def seed_core_approval(self, body, *, approved=True, allow=True):
        """Create a fresh, test-only Core proposal and matching Beta/Gamma records."""
        from blackbird.live.spool import Spool
        from blackbird.cores.core_alpha import load_constitution_engine, constitution_fingerprint
        rules = load_constitution_engine()
        symbol = body.get("symbol", "BTCUSDT")
        entry = body.get("entry")
        if entry is None:
            entry = 3000.0 if symbol == "ETHUSDT" else 100_000.0
        spool = Spool(self.server.CFG)
        proposal_id = spool.put("proposals", {
            "scout": "constitution",
            "side": body.get("side", "buy"),
            "symbol": symbol,
            "entry": entry,
            "stop": body.get("stop"),
            "target": body.get("target"),
            "rationale": "test Constitution proposal",
            "confidence": 0.8,
            "strategy": body.get("strategy_id") or None,
            "constitution_version": rules.constitution_version,
            "constitution_fingerprint": constitution_fingerprint(rules),
            "risk_overlay": 1.0,
        })
        spool.put("decisions", {
            "id": proposal_id, "approved": approved,
            "risk_multiplier": 1.0, "reason": "test approval",
        })
        spool.put("verdicts", {
            "id": proposal_id, "allow": allow, "reason": "test verdict",
            "checks": {
                "dolphin": {"ok": allow},
                "witness": {"ok": allow},
                "lawyer": {"ok": allow},
                "auditor": {"ok": allow},
            },
        })
        body["proposal_id"] = proposal_id
        return proposal_id

    def post_intent(self, body, role="user", *, seed_core=True):
        if body.get("action", "open") == "open" and seed_core and not body.get("proposal_id"):
            self.seed_core_approval(body)
        return self.request("POST", "/api/trader/intent", body, self.cookie(role))

    # ---------- tests ----------
    def test_auth_required(self):
        status, _, _ = self.request("GET", "/api/positions")
        self.assertEqual(status, 401)
        status, _, _ = self.request("POST", "/api/trader/intent",
                                    self.intent(), {"Content-Type": "application/json"})
        self.assertEqual(status, 401)
        status, _, body = self.request("GET", "/api/positions", headers=self.cookie("user"))
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["positions"], [])

    def test_open_requires_fresh_core_proposal_and_approvals(self):
        body = self.intent()
        _, _, missing = self.post_intent(body, seed_core=False)
        self.assertFalse(missing["accepted"])
        self.assertEqual(missing["code"], "CORE_APPROVAL_REQUIRED")

        rejected = self.intent()
        self.seed_core_approval(rejected, approved=False)
        _, _, beta_rejected = self.post_intent(rejected, seed_core=False)
        self.assertEqual(beta_rejected["code"], "CORE_REJECTED")

        vetoed = self.intent()
        self.seed_core_approval(vetoed, allow=False)
        _, _, gamma_veto = self.post_intent(vetoed, seed_core=False)
        self.assertEqual(gamma_veto["code"], "CORE_VETO")

    def test_constitution_change_invalidates_pending_proposal(self):
        from blackbird.live.spool import Spool
        body = self.intent()
        proposal_id = self.seed_core_approval(body)
        spool = Spool(self.server.CFG)
        proposal = spool.get("proposals", proposal_id)
        proposal["constitution_fingerprint"] = "stale-fingerprint"
        spool.put("proposals", proposal)
        _, _, result = self.post_intent(body, seed_core=False)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["code"], "CONSTITUTION_CHANGED")

    def test_intent_cannot_modify_core_proposal(self):
        body = self.intent()
        self.seed_core_approval(body)
        body["stop"] = 99_500.0
        _, _, result = self.post_intent(body, seed_core=False)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["code"], "PROPOSAL_MISMATCH")

    def test_broker_tracker_mismatch_blocks_intent(self):
        from blackbird.live.brokers.paper import PaperBroker
        from blackbird.models import Order, Side
        broker = PaperBroker(
            self.server.CFG.balance,
            path=self.server.CFG.var_dir / "broker_paper.json")
        broker.submit(Order(symbol="BTCUSDT", side=Side.BUY, quantity=0.01,
                            price=100_000.0, maker=True))
        body = self.intent()
        _, _, result = self.post_intent(body)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["code"], "STATE_RECONCILIATION_REQUIRED")

    def test_proposal_already_executed_is_rejected(self):
        from blackbird.live.spool import Spool
        body = self.intent()
        proposal_id = self.seed_core_approval(body)
        Spool(self.server.CFG).put("orders", {"id": proposal_id, "qty": 0.01})
        _, _, result = self.post_intent(body, seed_core=False)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["code"], "PROPOSAL_ALREADY_EXECUTED")

    def test_corrupt_idempotency_ledger_rejects_before_order(self):
        body = self.intent()
        self.seed_core_approval(body)
        path = self.server.CFG.var_dir / "trader_intents.json"
        path.write_text("{broken", encoding="utf-8")
        _, _, result = self.post_intent(body, seed_core=False)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["code"], "IDEMPOTENCY_STATE_CORRUPT")

    def test_paper_only_and_live_flags_rejected(self):
        bad = self.intent()
        bad.pop("paper_only")
        _, _, body = self.post_intent(bad)
        self.assertFalse(body["accepted"])
        self.assertEqual(body["code"], "LIVE_FORBIDDEN")

        _, _, body = self.post_intent(self.intent(paper_only=False))
        self.assertEqual(body["code"], "LIVE_FORBIDDEN")

        _, _, body = self.post_intent(self.intent(live=True))
        self.assertEqual(body["code"], "LIVE_FORBIDDEN")

        _, _, body = self.post_intent(self.intent(mode="live"))
        self.assertEqual(body["code"], "LIVE_FORBIDDEN")

        cfg_mode = self.server.CFG.mode
        self.server.CFG.mode = "live"
        try:
            _, _, body = self.post_intent(self.intent())
            self.assertEqual(body["code"], "LIVE_FORBIDDEN")
        finally:
            self.server.CFG.mode = cfg_mode

        _, _, pos = self.request("GET", "/api/positions", headers=self.cookie("user"))
        self.assertEqual(pos["positions"], [])

    def test_kill_switch_rejected(self):
        self.write_live_state(halted=True)
        _, _, body = self.post_intent(self.intent())
        self.assertFalse(body["accepted"])
        self.assertEqual(body["code"], "KILL_SWITCH")

        self.write_live_state(halted=False)
        self.write_engine_status(kill_switch=True)
        _, _, body = self.post_intent(self.intent())
        self.assertEqual(body["code"], "KILL_SWITCH")

    def test_stale_data_rejected(self):
        with mock.patch.object(self.trader_api, "_build_feed",
                               side_effect=RuntimeError("offline")):
            self.write_engine_status(ts=time.time() - 600)
            _, _, body = self.post_intent(self.intent())
            self.assertEqual(body["code"], "STALE_DATA")

            self.write_engine_status(feed_stale=True)
            _, _, body = self.post_intent(self.intent())
            self.assertEqual(body["code"], "STALE_DATA")

            (self.var / "engine_status.json").unlink()
            _, _, body = self.post_intent(self.intent())
            self.assertEqual(body["code"], "STALE_DATA")

    def test_invalid_fields_rejected(self):
        cases = [
            ({"action": "hold"}, "INVALID_INTENT"),
            ({"side": "long"}, "INVALID_INTENT"),
            ({"size": 0}, "INVALID_INTENT"),
            ({"size": "abc"}, "INVALID_INTENT"),
            ({"stop": None}, "INVALID_INTENT"),
            ({"stop": 100_500.0}, "INVALID_INTENT"),
            ({"target": 99_000.0}, "INVALID_INTENT"),
            ({"technique_id": "T99"}, "TECHNIQUE_UNKNOWN"),
            ({"technique_id": "CLOSE"}, "TECHNIQUE_UNKNOWN"),
            ({"strategy_id": "missing-strategy"}, "STRATEGY_UNKNOWN"),
            ({"idempotency_key": ""}, "INVALID_INTENT"),
        ]
        for overrides, code in cases:
            _, _, body = self.post_intent(self.intent(**overrides))
            self.assertFalse(body["accepted"], overrides)
            self.assertEqual(body["code"], code, overrides)

    def test_symbol_not_allowed(self):
        _, _, body = self.post_intent(self.intent(symbol="DOGEUSDT"))
        self.assertFalse(body["accepted"])
        self.assertEqual(body["code"], "SYMBOL_NOT_ALLOWED")

    def test_risk_limit_rejected(self):
        _, _, body = self.post_intent(self.intent(size=0.05, stop=99_500.0))
        self.assertFalse(body["accepted"])
        self.assertEqual(body["code"], "CONSTITUTION_SIZE_EXCEEDED")
        _, _, body = self.post_intent(self.intent(size=0.01, stop=94_000.0))
        self.assertEqual(body["code"], "CONSTITUTION_SIZE_EXCEEDED")
        _, _, pos = self.request("GET", "/api/positions", headers=self.cookie("user"))
        self.assertEqual(pos["positions"], [])

    def test_open_positions_close_and_overview(self):
        body = self.intent()
        _, _, opened = self.post_intent(body)
        self.assertTrue(opened["accepted"], opened)
        self.assertTrue(opened["ok"])
        self.assertTrue(opened["order_id"])

        _, _, pos = self.request("GET", "/api/positions", headers=self.cookie("user"))
        self.assertTrue(pos["ok"])
        self.assertEqual(pos["mode"], "paper")
        self.assertEqual(len(pos["positions"]), 1)
        p = pos["positions"][0]
        self.assertEqual(p["side"], "buy")
        self.assertAlmostEqual(p["size"], 0.01)
        self.assertAlmostEqual(p["qty"], 0.01)
        self.assertAlmostEqual(p["entry"], 100_000.0)
        self.assertAlmostEqual(p["stop"], 99_000.0)
        self.assertAlmostEqual(p["target"], 103_000.0)
        self.assertAlmostEqual(p["mark"], 100_000.0)
        self.assertTrue(p["opened_at"])
        self.assertAlmostEqual(pos["account"]["qty"], 0.01)
        self.assertAlmostEqual(pos["account"]["entry"], 100_000.0)
        self.assertLess(pos["account"]["cash"], 10_000.0)

        _, _, overview = self.request("GET", "/api/overview", headers=self.cookie("user"))
        self.assertAlmostEqual(overview["account"]["qty"], 0.01)
        self.assertAlmostEqual(overview["account"]["entry"], 100_000.0)
        self.assertGreaterEqual(overview["journal"]["entries"], 1)

        close_body = self.intent(
            action="close", side="sell", size=0.01, stop=None,
            target=None, technique_id="CLOSE", reason="close test",
        )
        _, _, closed = self.post_intent(close_body)
        self.assertTrue(closed["accepted"], closed)
        self.assertTrue(closed["order_id"])
        _, _, pos2 = self.request("GET", "/api/positions", headers=self.cookie("user"))
        self.assertEqual(pos2["positions"], [])
        self.assertEqual(pos2["account"]["qty"], 0.0)
        self.assertEqual(pos2["account"]["trades"], 1)

    def test_duplicate_idempotency_single_execution(self):
        body = self.intent()
        _, _, first = self.post_intent(body)
        _, _, second = self.post_intent(body)
        self.assertTrue(first["accepted"], first)
        self.assertTrue(second["accepted"], second)
        self.assertEqual(second["order_id"], first["order_id"])
        self.assertTrue(second.get("duplicate"))

        state = json.loads((self.var / "live_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["trades_today"], 1)
        journal_lines = (self.var / "journal" / "alpha.jsonl").read_text(
            encoding="utf-8").splitlines()
        self.assertEqual(len(journal_lines), 1)
        _, _, pos = self.request("GET", "/api/positions", headers=self.cookie("user"))
        self.assertEqual(len(pos["positions"]), 1)
        self.assertAlmostEqual(pos["account"]["qty"], 0.01)

    def test_close_without_position_rejected(self):
        body = self.intent(action="close", side="sell", size=0.01,
                           stop=None, target=None, technique_id="CLOSE")
        _, _, result = self.post_intent(body)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["code"], "NO_POSITION")

    def test_oversized_and_wrong_close_rejected(self):
        _, _, opened = self.post_intent(self.intent())
        self.assertTrue(opened["accepted"], opened)
        oversized = self.intent(action="close", side="sell", size=0.02,
                                stop=None, target=None, technique_id="CLOSE")
        _, _, result = self.post_intent(oversized)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["code"], "INVALID_INTENT")
        wrong_side = self.intent(action="close", side="buy", size=0.01,
                                 stop=None, target=None, technique_id="CLOSE")
        _, _, result2 = self.post_intent(wrong_side)
        self.assertFalse(result2["accepted"])
        self.assertEqual(result2["code"], "INVALID_INTENT")
        _, _, pos = self.request("GET", "/api/positions", headers=self.cookie("user"))
        self.assertEqual(len(pos["positions"]), 1)

    def test_admin_session_also_allowed(self):
        _, _, body = self.post_intent(self.intent(), role="admin")
        self.assertTrue(body["accepted"], body)

    # ---------- multi-symbol paper pricing ----------
    def _open_eth(self, feed, *, size=0.4):
        self.server.CFG.symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT"]
        body = self.intent(symbol="ETHUSDT", size=size, entry=3000.0,
                           stop=2900.0, target=3200.0)
        _, _, opened = self.post_intent(body)
        return opened

    def test_multi_symbol_open_uses_non_btc_mark(self):
        feed = FakeFeed({"ETHUSDT": 3000.0, "BTCUSDT": 100_000.0})
        with mock.patch.object(self.trader_api, "_build_feed", return_value=feed):
            opened = self._open_eth(feed)
        self.assertTrue(opened["accepted"], opened)
        self.assertEqual(opened["symbol"], "ETHUSDT")
        self.assertAlmostEqual(opened["entry"], 3000.0)
        self.assertIn("ETHUSDT", feed.requested)
        state = json.loads((self.var / "live_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["open"]["symbol"], "ETHUSDT")
        self.assertAlmostEqual(state["open"]["entry"], 3000.0)
        broker = json.loads((self.var / "broker_paper.json").read_text(encoding="utf-8"))
        self.assertAlmostEqual(broker["entry"], 3000.0)
        self.assertAlmostEqual(broker["qty"], 0.4)

    def test_positions_returns_open_symbol_mark(self):
        feed = FakeFeed({"ETHUSDT": 3000.0, "BTCUSDT": 100_000.0})
        with mock.patch.object(self.trader_api, "_build_feed", return_value=feed):
            opened = self._open_eth(feed)
            self.assertTrue(opened["accepted"], opened)
            feed.prices["ETHUSDT"] = 3100.0
            _, _, pos = self.request("GET", "/api/positions", headers=self.cookie("user"))
        self.assertTrue(pos["ok"])
        self.assertEqual(pos["symbol"], "ETHUSDT")
        self.assertAlmostEqual(pos["mark"], 3100.0)
        self.assertEqual(len(pos["positions"]), 1)
        p = pos["positions"][0]
        self.assertEqual(p["symbol"], "ETHUSDT")
        self.assertAlmostEqual(p["mark"], 3100.0)
        self.assertAlmostEqual(p["unrealized"], 40.0)
        self.assertAlmostEqual(pos["account"]["entry"], 3000.0)
        self.assertAlmostEqual(pos["account"]["qty"], 0.4)
        self.assertAlmostEqual(pos["account"]["equity"], 10_039.76, places=4)
        self.assertEqual(feed.requested, ["ETHUSDT", "ETHUSDT"])

    def test_close_non_btc_position_uses_its_mark(self):
        feed = FakeFeed({"ETHUSDT": 3000.0, "BTCUSDT": 100_000.0})
        with mock.patch.object(self.trader_api, "_build_feed", return_value=feed):
            opened = self._open_eth(feed)
            self.assertTrue(opened["accepted"], opened)
            feed.prices["ETHUSDT"] = 3100.0
            mismatch = self.intent(action="close", side="sell", symbol="BTCUSDT",
                                   size=0.4, stop=None, target=None,
                                   technique_id="CLOSE")
            _, _, bad = self.post_intent(mismatch)
            self.assertFalse(bad["accepted"])
            self.assertEqual(bad["code"], "INVALID_INTENT")
            close_body = self.intent(action="close", side="sell", symbol="ETHUSDT",
                                     size=0.4, entry=None, stop=None, target=None,
                                     technique_id="CLOSE")
            _, _, closed = self.post_intent(close_body)
            self.assertTrue(closed["accepted"], closed)
            self.assertEqual(closed["symbol"], "ETHUSDT")
            self.assertAlmostEqual(closed["exit"], 3100.0)
            self.assertAlmostEqual(closed["pnl"], 39.016, places=3)
            _, _, pos = self.request("GET", "/api/positions", headers=self.cookie("user"))
        self.assertEqual(pos["positions"], [])
        self.assertAlmostEqual(pos["account"]["qty"], 0.0)
        self.assertAlmostEqual(pos["account"]["realized_pnl"], 39.016, places=3)
        self.assertEqual(pos["account"]["trades"], 1)
        self.assertEqual(pos["symbol"], "BTCUSDT")
        self.assertAlmostEqual(pos["mark"], 100_000.0)

    def test_unknown_symbol_rejected_with_multi_symbol_list(self):
        self.server.CFG.symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT"]
        _, _, body = self.post_intent(self.intent(symbol="ADAUSDT"))
        self.assertFalse(body["accepted"])
        self.assertEqual(body["code"], "SYMBOL_NOT_ALLOWED")

    def test_non_btc_stale_or_unavailable_feed_rejected(self):
        self.server.CFG.symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT"]
        bad_feeds = [
            FakeFeed({"ETHUSDT": 3000.0}, stale=True),
            FakeFeed({"ETHUSDT": 3000.0}, age=600.0),
            FakeFeed({"ETHUSDT": 3000.0}, quality="synthetic_fallback", source="synthetic"),
            FakeFeed({}, stale=False),
            FakeFeed({"ETHUSDT": 3000.0}, error=RuntimeError("feed down")),
        ]
        for feed in bad_feeds:
            with mock.patch.object(self.trader_api, "_build_feed", return_value=feed):
                _, _, body = self.post_intent(self.intent(
                    symbol="ETHUSDT", size=0.4, entry=None, stop=2900.0, target=3200.0))
            self.assertFalse(body["accepted"], body)
            self.assertEqual(body["code"], "STALE_DATA", body)
        _, _, pos = self.request("GET", "/api/positions", headers=self.cookie("user"))
        self.assertEqual(pos["positions"], [])

    def test_env_symbols_accept_comma_list(self):
        raw = "BTCUSDT,ETHUSDT,SOLUSDT,DOGEUSDT,LINKUSDT,SUIUSDT,XRPUSDT"
        expected = raw.split(",")
        with mock.patch.dict(os.environ, {"BLACKBIRD_SYMBOLS": raw}, clear=False):
            self.assertEqual(self.trader_api.normalize_symbols(), expected)
            self.assertTrue(set(expected).issubset(self.trader_api._allowed_symbols(self.server.CFG)))

    def test_short_open_and_close(self):
        body = self.intent(side="sell", stop=101_000.0, target=97_000.0,
                           technique_id="T01")
        _, _, opened = self.post_intent(body)
        self.assertTrue(opened["accepted"], opened)
        _, _, pos = self.request("GET", "/api/positions", headers=self.cookie("user"))
        self.assertEqual(pos["positions"][0]["side"], "sell")
        self.assertLess(pos["account"]["qty"], 0)
        close_body = self.intent(action="close", side="buy", size=0.01,
                                 stop=None, target=None, technique_id="CLOSE")
        _, _, closed = self.post_intent(close_body)
        self.assertTrue(closed["accepted"], closed)
        _, _, pos2 = self.request("GET", "/api/positions", headers=self.cookie("user"))
        self.assertEqual(pos2["positions"], [])


if __name__ == "__main__":
    unittest.main()
