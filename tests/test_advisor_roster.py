"""Tests for the rotating Gemini + Workers AI advisor roster (paper only)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from blackbird import advisor_roster as ar
from blackbird.live.feeds import Candle

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_700_000_000.0


def _candles(count: int = 30) -> list[Candle]:
    out = []
    for i in range(count):
        base = 100.0 + i * 0.5
        out.append(Candle(ts=NOW - 60 * (count - i), open=base,
                          high=base + 1.0, low=base - 1.0,
                          close=base + 0.25, volume=10.0 + i))
    return out


def _gemini_ok(signal="BUY", reason="trend up", confidence=0.8):
    def call(model, payload):
        assert payload["generationConfig"]["maxOutputTokens"] > 0
        text = json.dumps({"signal": signal, "confidence": confidence,
                           "reason": reason})
        return {"candidates": [{"content": {"parts": [{"text": text}]}}]}
    return call


def _workers_ok(signal="BUY", reason="breakout", confidence=0.7):
    def call(model, payload):
        assert payload["max_tokens"] > 0
        assert payload.get("messages")
        text = json.dumps({"signal": signal, "confidence": confidence,
                           "reason": reason})
        return {"success": True, "result": {"response": text}}
    return call


class TestAdvisorRoster(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.var = Path(self.tmp.name)
        self.env = {
            "GEMINI_MODEL": "gemini-2.5-flash",
            "GEMINI_API_KEY": "gemini-secret-key-XYZ",
            "CF_ACCOUNT_ID": "acct-123",
            "CF_API_TOKEN": "cf-secret-token-ABC",
            "CF_WORKERS_AI_MODELS": "@cf/meta/llama-3.1-8b-instruct,@cf/mistral/mistral-7b-instruct",
        }
        self.log = self.var / "advisor_decisions.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def _roster(self, **kwargs):
        return ar.AdvisorRoster(var_dir=self.var, env=self.env, **kwargs)

    def test_rotation_advances_and_log_fields_present(self):
        seen_models = []

        def workers(model, payload):
            seen_models.append(model)
            return _workers_ok()(model, payload)

        r = self._roster(gemini_transport=_gemini_ok(),
                         workers_transport=workers)
        rec1 = r.decide("BTCUSDT", _candles(), cycle_id="c1", now=NOW)
        rec2 = r.decide("BTCUSDT", _candles(), cycle_id="c2", now=NOW + 60)
        rec3 = r.decide("BTCUSDT", _candles(), cycle_id="c3", now=NOW + 120)

        self.assertEqual(seen_models[0], "@cf/meta/llama-3.1-8b-instruct")
        self.assertEqual(seen_models[1], "@cf/mistral/mistral-7b-instruct")
        self.assertEqual(seen_models[2], "@cf/meta/llama-3.1-8b-instruct")
        self.assertEqual(rec1["roster"], "gemini+llama")
        self.assertEqual(rec2["roster"], "gemini+mistral")
        self.assertEqual(rec1["final_decision"], "BUY")

        lines = [json.loads(x) for x in self.log.read_text().splitlines()]
        self.assertEqual(len(lines), 3)
        for item in lines:
            for key in ("timestamp", "symbol", "cycle_id", "roster",
                        "members", "final_decision", "combine_rule"):
                self.assertIn(key, item)
            self.assertEqual(len(item["members"]), 2)
            for member in item["members"]:
                for key in ("model", "raw", "signal", "confidence",
                            "reason", "latency_ms", "error"):
                    self.assertIn(key, member)
        self.assertEqual(lines[0]["cycle_id"], "c1")
        self.assertEqual(lines[0]["combine_rule"], "unanimous")

    def test_gemini_failure_skips_cycle_by_default(self):
        workers_called = []

        def workers(model, payload):
            workers_called.append(model)
            return _workers_ok()(model, payload)

        def broken(model, payload):
            raise RuntimeError("gemini down while using gemini-secret-key-XYZ")

        rec = self._roster(gemini_transport=broken,
                           workers_transport=workers).decide(
            "ETHUSDT", _candles(), cycle_id="cx", now=NOW)
        self.assertEqual(rec["final_decision"], "skip")
        self.assertEqual(rec["combine_rule"], "gemini_required_skip")
        self.assertEqual(workers_called, [])
        self.assertIn("gemini down", rec["members"][0]["error"])

    def test_allow_solo_env_path(self):
        self.env["BLACKBIRD_ALLOW_SOLO_ADVISOR"] = "1"

        def broken(model, payload):
            raise RuntimeError("gemini unavailable")

        rec = self._roster(gemini_transport=broken,
                           workers_transport=_workers_ok("SELL")).decide(
            "SOLUSDT", _candles(), cycle_id="solo-1", now=NOW)
        self.assertEqual(rec["final_decision"], "SELL")
        self.assertEqual(rec["combine_rule"], "allow_solo_workers")
        self.assertEqual(rec["roster"], "llama")
        self.assertEqual(rec["members"][1]["signal"], "SELL")

    def test_keys_never_appear_in_logs(self):
        def leaking_workers(model, payload):
            text = json.dumps({"signal": "HOLD", "confidence": 0.2,
                               "reason": "token is cf-secret-token-ABC"})
            return {"success": True, "result": {"response": text}}

        def leaking_gemini(model, payload):
            raise RuntimeError("bad key gemini-secret-key-XYZ")

        self._roster(gemini_transport=leaking_gemini,
                     workers_transport=leaking_workers).decide(
            "BTCUSDT", _candles(), cycle_id="k1", now=NOW)
        # Also exercise a successful call whose raw answer echoes secrets.
        self.env["BLACKBIRD_ALLOW_SOLO_ADVISOR"] = "0"
        self._roster(gemini_transport=_gemini_ok(),
                     workers_transport=leaking_workers).decide(
            "BTCUSDT", _candles(), cycle_id="k2", now=NOW + 60)
        text = self.log.read_text()
        self.assertNotIn("gemini-secret-key-XYZ", text)
        self.assertNotIn("cf-secret-token-ABC", text)
        self.assertIn("[redacted]", text)

    def test_compare_script_on_fixture(self):
        records = [
            {"timestamp": "2026-01-01T00:00:00Z", "symbol": "BTCUSDT",
             "cycle_id": "c1", "roster": "gemini+llama",
             "members": [
                 {"model": "gemini-2.5-flash", "signal": "BUY", "error": ""},
                 {"model": "llama", "signal": "BUY", "error": ""}],
             "final_decision": "BUY", "combine_rule": "unanimous"},
            {"timestamp": "2026-01-01T00:01:00Z", "symbol": "BTCUSDT",
             "cycle_id": "c2", "roster": "gemini+llama",
             "members": [
                 {"model": "gemini-2.5-flash", "signal": "BUY", "error": ""},
                 {"model": "llama", "signal": "SELL", "error": ""}],
             "final_decision": "skip", "combine_rule": "disagreement_skip"},
        ]
        with self.log.open("w", encoding="utf-8") as fh:
            for rec in records:
                fh.write(json.dumps(rec) + "\n")
        (self.var / "live_state.json").write_text(json.dumps({
            "closed": [
                {"id": "c1", "pnl": 10.0, "fee": 0.5},
                {"id": "c2", "pnl": -4.0, "fee": 0.4},
            ]
        }), encoding="utf-8")
        rows = ar.summarize_decisions(self.log)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["roster"], "gemini+llama")
        self.assertEqual(row["decisions"], 2)
        self.assertAlmostEqual(row["agreement_rate"], 0.5)
        self.assertEqual(row["wins"], 1)
        self.assertEqual(row["losses"], 1)
        self.assertAlmostEqual(row["avg_fee"], 0.45)
        self.assertAlmostEqual(row["net_pnl"], 6.0)

        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "compare_models.py"),
             str(self.log)],
            cwd=str(ROOT), capture_output=True, text=True, check=True)
        self.assertIn("gemini+llama", proc.stdout)
        self.assertIn("agreement", proc.stdout)
        self.assertIn("net_pnl", proc.stdout)

    def test_dashboard_template_contains_models_section(self):
        html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
        self.assertIn("سود مدل‌ها", html)
        self.assertIn("modelsBody", html)


if __name__ == "__main__":
    unittest.main()
