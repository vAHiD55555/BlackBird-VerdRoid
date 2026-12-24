"""Unit tests for the Gemini on-duty watcher (paper only, opt-in)."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from blackbird.cores import core_alpha
from blackbird.live import gemini_onduty as go
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import Candle
from blackbird.models import MarketData, Side


def _ok_body(obj) -> dict:
    text = obj if isinstance(obj, str) else json.dumps(obj)
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


def _candles(n: int = 130, start: float = 100.0, step: float = 0.5) -> list[Candle]:
    rows: list[Candle] = []
    ts = 1_700_000_000.0
    price = start
    for i in range(n):
        open_ = price
        close = open_ + step
        rows.append(Candle(ts=ts + i * 300, open=open_, high=close + 0.1,
                           low=open_ - 0.1, close=close, volume=100.0 + i))
        price = close
    return rows


class FakeFeed:
    active = "mock"

    def __init__(self, candles: list[Candle], trend: str = "up") -> None:
        self._candles = list(candles)
        self._price = self._candles[-1].close
        self._trend = trend

    def market(self, symbol: str) -> MarketData:
        return MarketData(symbol=symbol, price=self._price, vwap=self._price,
                          trend=self._trend, timestamp=time.time())

    def candles(self, symbol: str, interval: str, limit: int) -> list[Candle]:
        return list(self._candles[-limit:])

    def ticker(self, symbol: str) -> float:
        return self._price


class GeminiOndutyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.journal = self.tmp / "journal" / "gemini_onduty.jsonl"
        self.state_file = self.tmp / "journal" / "gemini_onduty_state.json"
        self.base_env = {
            "BLACKBIRD_GEMINI_ONDUTY": "1",
            "GEMINI_API_KEY": "test-key-not-real",
            "BLACKBIRD_GEMINI_ONDUTY_MIN_INTERVAL": "0",
            "BLACKBIRD_GEMINI_ONDUTY_DAILY_CAP": "100",
            "BLACKBIRD_GEMINI_ONDUTY_BACKOFF": "0",
            "BLACKBIRD_GEMINI_ONDUTY_JOURNAL": str(self.journal),
            "BLACKBIRD_GEMINI_ONDUTY_STATE": str(self.state_file),
        }
        self.cfg = type("Cfg", (), {"var_dir": self.tmp, "mode": "paper",
                                    "symbol": "BTCUSDT"})()
        self.summary = {
            "mode": "paper", "active_symbol": "BTCUSDT", "equity": 1000.0,
            "halted": False, "trades_today": 1, "open_position": None,
            "symbols": [{"symbol": "BTCUSDT", "price": 100.0, "atr_bp": 50.0,
                         "trend_up": True}],
        }
        self.proposal = {"scout": "constitution", "side": "BUY",
                         "symbol": "BTCUSDT", "entry": 100.0, "stop": 98.0,
                         "target": 104.0, "confidence": 0.6}

    def _env(self, **overrides):
        env = dict(self.base_env)
        env.update(overrides)
        return mock.patch.dict(os.environ, env, clear=True)

    # ---- client: retry, fallback, invalid JSON ----
    def test_503_retries_once_then_falls_back_and_extracts_json(self):
        calls: list[str] = []

        def transport(model, payload):
            calls.append(model)
            if model == "gemma-4-31b-it":
                return 503, {"error": {"message": "high demand"}}
            return 200, _ok_body(
                "Reasoning sentence before JSON. "
                '{"watch":"NOTE","note":"volatility rising","confidence":0.7}')

        with self._env():
            data, meta = go.call_gemini_meta("hello", transport=transport)
        self.assertEqual(data, {"watch": "NOTE", "note": "volatility rising",
                                "confidence": 0.7})
        self.assertEqual(meta["model"], "gemini-3.1-flash-lite")
        self.assertEqual(calls, ["gemma-4-31b-it", "gemma-4-31b-it",
                                 "gemini-3.1-flash-lite"])
        self.assertNotIn("test-key-not-real", json.dumps(meta))

    def test_429_retries_once_then_falls_back(self):
        calls: list[str] = []

        def transport(model, payload):
            calls.append(model)
            if model == "gemma-4-31b-it":
                return 429, {"error": {"message": "quota"}}
            return 200, _ok_body({"verdict": "ALLOW", "reason": "ok",
                                  "confidence": 0.5})

        with self._env():
            data, meta = go.call_gemini_meta("hello", transport=transport)
        self.assertEqual(data["verdict"], "ALLOW")
        self.assertEqual(meta["model"], "gemini-3.1-flash-lite")
        self.assertEqual(calls.count("gemma-4-31b-it"), 2)
        self.assertEqual(len(calls), 3)

    def test_invalid_json_returns_none(self):
        calls: list[str] = []

        def transport(model, payload):
            calls.append(model)
            return 200, _ok_body("I think the market looks calm today.")

        with self._env():
            data, meta = go.call_gemini_meta("hello", transport=transport)
        self.assertIsNone(data)
        self.assertEqual(meta["error"], "invalid_json")
        self.assertEqual(len(calls), 3)

    def test_proxy_base_url_and_token_header_not_leaked(self):
        captured = {}

        class FakeResp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, *args):
                return json.dumps(_ok_body({"watch": "QUIET"})).encode()

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["auth"] = req.get_header("Authorization")
            captured["goog"] = req.get_header("X-goog-api-key")
            return FakeResp()

        with self._env(GEMINI_BASE_URL="https://proxy.example/v1beta/",
                       GEMINI_PROXY_TOKEN="proxy-token-not-real"):
            self.assertEqual(go.base_url(), "https://proxy.example/v1beta")
            self.assertEqual(
                go.endpoint_url("gemma-4-31b-it"),
                "https://proxy.example/v1beta/models/gemma-4-31b-it:generateContent")
            with mock.patch.object(go.urllib.request, "urlopen", side_effect=fake_urlopen):
                data, meta = go.call_gemini_meta("hello")
        self.assertEqual(data, {"watch": "QUIET"})
        self.assertEqual(captured["url"],
                         "https://proxy.example/v1beta/models/gemma-4-31b-it:generateContent")
        self.assertEqual(captured["auth"], "Bearer proxy-token-not-real")
        self.assertEqual(captured["goog"], "test-key-not-real")
        self.assertNotIn("proxy-token-not-real", json.dumps(meta))
        self.assertNotIn("test-key-not-real", json.dumps(meta))

    def test_missing_key_returns_none_without_call(self):
        calls: list[str] = []

        def transport(model, payload):
            calls.append(model)
            return 200, _ok_body({"watch": "QUIET"})

        with self._env(GEMINI_API_KEY=""):
            data, meta = go.call_gemini_meta("hello", transport=transport)
        self.assertIsNone(data)
        self.assertEqual(meta["error"], "missing_api_key")
        self.assertEqual(calls, [])

    # ---- veto layer ----
    def test_veto_blocks_entry(self):
        candles = _candles()
        cfg = LiveConfig(mode="paper", symbol="BTCUSDT", balance=10_000.0,
                         var_dir=self.tmp / "var", broker="paper",
                         feed="synthetic", klines=140, poll=0.01,
                         respect_market_session=False, plugins_enabled=False)
        cfg.ensure_dirs()
        alpha = core_alpha.CoreAlpha(cfg)
        alpha.feed = FakeFeed(candles)
        alpha.bank.select = lambda regime: None

        def fake_post(model, payload, key, timeout):
            return 200, _ok_body({"verdict": "VETO", "reason": "bad market",
                                  "confidence": 0.8})

        with self._env(), mock.patch.object(go, "_http_post", side_effect=fake_post):
            prep = alpha.prepare()
            status = go.status_payload(cfg)
        self.assertIsNone(prep)
        self.assertEqual(alpha._last_rejection, "gemini_onduty")
        self.assertEqual(alpha.spool.pending("proposals", 0), [])
        kinds = [e["kind"] for e in alpha.journal.tail(200)]
        self.assertIn("gemini_onduty", kinds)
        lines = [json.loads(l) for l in self.journal.read_text().splitlines()]
        self.assertEqual(len(lines), 1)
        rec = lines[0]
        self.assertEqual(rec["kind"], "veto")
        self.assertEqual(rec["verdict"], "VETO")
        self.assertEqual(rec["reason"], "bad market")
        self.assertEqual(rec["symbol"], "BTCUSDT")
        self.assertEqual(rec["model"], "gemma-4-31b-it")
        self.assertIn("latency_ms", rec)
        self.assertEqual(status["veto_veto"], 1)
        self.assertEqual(status["calls_today"], 1)
        self.assertEqual(status["last_veto"]["verdict"], "VETO")

    def test_allow_passes(self):
        candles = _candles()
        cfg = LiveConfig(mode="paper", symbol="BTCUSDT", balance=10_000.0,
                         var_dir=self.tmp / "var", broker="paper",
                         feed="synthetic", klines=140, poll=0.01,
                         respect_market_session=False, plugins_enabled=False)
        cfg.ensure_dirs()
        alpha = core_alpha.CoreAlpha(cfg)
        alpha.feed = FakeFeed(candles)
        alpha.bank.select = lambda regime: None

        def fake_post(model, payload, key, timeout):
            return 200, _ok_body({"verdict": "ALLOW", "reason": "looks fine",
                                  "confidence": 0.6})

        with self._env(), mock.patch.object(go, "_http_post", side_effect=fake_post):
            prep = alpha.prepare()
            status = go.status_payload(cfg)
        self.assertIsNotNone(prep)
        self.assertEqual(prep["proposal"].side, Side.BUY)
        self.assertEqual(len(alpha.spool.pending("proposals", 0)), 1)
        lines = [json.loads(l) for l in self.journal.read_text().splitlines()]
        self.assertEqual(lines[0]["verdict"], "ALLOW")
        self.assertEqual(status["veto_allow"], 1)

    def test_fail_open_on_error_is_allow_and_logged(self):
        def broken(model, payload):
            raise RuntimeError("network down")

        with self._env():
            decision = go.veto_check(self.cfg, self.proposal, self.summary,
                                     transport=broken)
        self.assertEqual(decision["verdict"], "ALLOW")
        self.assertTrue(decision.get("fail_open"))
        self.assertIn("network", decision["reason"])
        lines = [json.loads(l) for l in self.journal.read_text().splitlines()]
        self.assertEqual(lines[0]["verdict"], "ALLOW")
        self.assertTrue(lines[0]["fail_open"])

    def test_build_gate_state_includes_market_and_recent(self):
        state = go.build_gate_state(
            symbol="BTCUSDT", mark=100.0, equity=1000.0, trades_today=0,
            halted=False,
            market={"trend_1h": "up", "rsi_14": 55.0, "atr_pct": 0.012},
            recent={"last10_wins": 6, "last10_losses": 4,
                    "last10_avg_r": 0.25, "today_pnl": -1.5,
                    "consecutive_losses": 1})
        self.assertEqual(state["market"]["trend_1h"], "up")
        self.assertEqual(state["market"]["rsi_14"], 55.0)
        self.assertEqual(state["recent"]["last10_wins"], 6)
        self.assertEqual(state["recent"]["consecutive_losses"], 1)
        empty = go.build_gate_state(symbol="BTCUSDT", mark=100.0, equity=1000.0)
        self.assertEqual(empty["market"], {})
        self.assertEqual(empty["recent"], {})

    def test_prompts_require_market_features_and_concrete_danger(self):
        for prompt in (go.AGREEMENT, go.VETO_PROMPT):
            self.assertIn("trend_1h", prompt)
            self.assertIn("rsi_14", prompt)
            self.assertIn("atr_pct", prompt)
            self.assertIn("vol_ratio", prompt)
            self.assertIn("dist_stop_atr", prompt)
            self.assertIn("consecutive losses", prompt)
        self.assertIn("cite a concrete danger from the data", go.AGREEMENT)
        self.assertIn("concrete danger", go.VETO_PROMPT)
        self.assertIn("Trade count alone is NOT danger", go.AGREEMENT)

    # ---- watch layer ----
    def test_watch_only_note_is_journaled_quiet_only_counted(self):
        answers = iter([
            {"watch": "NOTE", "note": "spread wide", "confidence": 0.9},
            {"watch": "QUIET", "note": "calm", "confidence": 0.8},
        ])

        def transport(model, payload):
            return 200, _ok_body(next(answers))

        with self._env():
            note = go.watch_check(self.cfg, self.summary, transport=transport)
            quiet = go.watch_check(self.cfg, self.summary, transport=transport)
        self.assertIsNotNone(note)
        self.assertEqual(note["watch"], "NOTE")
        self.assertIsNone(quiet)
        lines = [json.loads(l) for l in self.journal.read_text().splitlines()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["kind"], "watch")
        self.assertEqual(lines[0]["watch"], "NOTE")
        self.assertEqual(lines[0]["reason"], "spread wide")
        status = go.status_payload(self.cfg)
        self.assertEqual(status["watch_note"], 1)
        self.assertEqual(status["watch_quiet"], 1)
        self.assertEqual(status["last_note"]["watch"], "NOTE")
        self.assertIsNone(status["watch_last_error"])
        self.assertEqual(status["last_watch"]["watch"], "QUIET")
        self.assertIn("model", status["last_watch"])
        self.assertIn("latency_ms", status["last_watch"])

    # ---- guard rails ----
    def test_cap_reached_skips_call(self):
        calls: list[str] = []

        def transport(model, payload):
            calls.append(model)
            return 200, _ok_body({"verdict": "ALLOW", "reason": "ok",
                                  "confidence": 0.5})

        with self._env(BLACKBIRD_GEMINI_ONDUTY_DAILY_CAP="1"):
            first = go.veto_check(self.cfg, self.proposal, self.summary,
                                  transport=transport)
            second = go.veto_check(self.cfg, self.proposal, self.summary,
                                   transport=transport)
            status = go.status_payload(self.cfg)
        self.assertEqual(first["verdict"], "ALLOW")
        self.assertFalse(first.get("fail_open"))
        self.assertEqual(second["verdict"], "ALLOW")
        self.assertTrue(second.get("fail_open"))
        self.assertIn("daily_cap", second["reason"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(status["calls_today"], 1)
        self.assertEqual(status["daily_cap"], 1)

    def test_flag_off_makes_no_calls(self):
        calls: list[str] = []

        def transport(model, payload):
            calls.append(model)
            return 200, _ok_body({"verdict": "VETO"})

        with self._env(BLACKBIRD_GEMINI_ONDUTY="0"):
            self.assertFalse(go.enabled())
            decision = go.veto_check(self.cfg, self.proposal, self.summary,
                                     transport=transport)
            watch = go.watch_check(self.cfg, self.summary, transport=transport)
        self.assertEqual(decision["verdict"], "ALLOW")
        self.assertTrue(decision.get("skipped"))
        self.assertEqual(decision["reason"], "disabled")
        self.assertIsNone(watch)
        self.assertEqual(calls, [])
        self.assertFalse(self.journal.exists())
        self.assertEqual(go.status_payload(self.cfg)["calls_today"], 0)

    def test_halted_skips_watch_and_veto(self):
        calls: list[str] = []

        def transport(model, payload):
            calls.append(model)
            return 200, _ok_body({"verdict": "VETO", "watch": "NOTE"})

        halted_summary = dict(self.summary, halted=True)
        with self._env():
            self.assertIsNone(go.watch_check(self.cfg, halted_summary,
                                             transport=transport))
            decision = go.veto_check(self.cfg, self.proposal, halted_summary,
                                     transport=transport)
        self.assertEqual(calls, [])
        self.assertEqual(decision["verdict"], "ALLOW")
        self.assertTrue(decision.get("fail_open"))
        self.assertIn("halted", decision["reason"])
        status = go.status_payload(self.cfg)
        self.assertEqual(status["calls_today"], 0)
        self.assertEqual(status["watch_quiet"], 0)
        self.assertEqual(status["watch_note"], 0)

    def test_min_interval_skips_second_call(self):
        calls: list[str] = []

        def transport(model, payload):
            calls.append(model)
            return 200, _ok_body({"verdict": "ALLOW", "reason": "ok",
                                  "confidence": 0.5})

        with self._env(BLACKBIRD_GEMINI_ONDUTY_MIN_INTERVAL="60"):
            first = go.veto_check(self.cfg, self.proposal, self.summary,
                                  transport=transport, now=1_700_000_000.0)
            second = go.veto_check(self.cfg, self.proposal, self.summary,
                                   transport=transport, now=1_700_000_010.0)
        self.assertFalse(first.get("fail_open"))
        self.assertTrue(second.get("fail_open"))
        self.assertIn("min_interval", second["reason"])
        self.assertEqual(len(calls), 1)


class OndutyStatePerMarketTests(unittest.TestCase):
    """Crypto and Forex lines must not share the on-duty state file."""

    def test_state_paths_differ_and_state_is_not_shared(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            crypto = type("Cfg", (), {"var_dir": base, "broker": "paper"})()
            forex = type("Cfg", (), {"var_dir": base, "broker": "forex_paper"})()
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("BLACKBIRD_GEMINI_ONDUTY_STATE", None)
                os.environ.pop("BLACKBIRD_GEMINI_ONDUTY_JOURNAL", None)
                crypto_state = go.state_path(crypto)
                forex_state = go.state_path(forex)
                self.assertEqual(crypto_state.name, "gemini_onduty_state.json")
                self.assertEqual(forex_state.name, "gemini_onduty_forex_state.json")
                self.assertNotEqual(crypto_state, forex_state)
                self.assertEqual(go.journal_path(forex).name,
                                 "gemini_onduty_forex.jsonl")
                # A busy crypto state must not raise the Forex daily call count.
                busy = go._default_state()
                busy["calls_today"] = 77
                go._save_state(busy, crypto)
                self.assertEqual(go._load_state(forex)["calls_today"], 0)
                self.assertEqual(go._load_state(crypto)["calls_today"], 77)


if __name__ == "__main__":
    unittest.main()
