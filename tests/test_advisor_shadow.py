"""Tests for the log-only shadow advisor."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from blackbird.live import advisor_shadow as shadow
from blackbird.live.feeds import Candle


NOW = 1_700_000_000.0


def _candles(count: int = 60, start: float = 100.0) -> list[Candle]:
    out = []
    for i in range(count):
        base = start + i * 0.5
        out.append(Candle(ts=NOW - 3600 * (count - i), open=base,
                          high=base + 1.0, low=base - 1.0,
                          close=base + 0.5, volume=10.0))
    return out


def _transport(side: str = "BUY"):
    def call(name, payload):
        return {"success": True,
                "result": {"response": json.dumps({"side": side,
                                                   "reason": "trend up"})},
                "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                          "total_tokens": 15}}
    return call


class TestShadowAdvisor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.var = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_shadow_answer_is_never_accepted(self):
        rec = shadow.shadow_answer("BTCUSDT", "60", _candles(),
                                   transport=_transport("BUY"), now=NOW)
        self.assertFalse(rec["accepted"])
        self.assertEqual(rec["decision"], "SHADOW_ONLY")
        self.assertEqual(rec["source"], "shadow")
        self.assertEqual(rec["proposal"]["side"], "BUY")
        self.assertEqual(rec["symbol"], "BTCUSDT")
        self.assertEqual(rec["trend"], "up")
        self.assertGreater(rec["price"], 0)

    def test_model_error_is_logged_not_raised(self):
        def broken(name, payload):
            raise RuntimeError("boom")
        rec = shadow.shadow_answer("ETHUSDT", "60", _candles(),
                                   transport=broken, now=NOW)
        self.assertEqual(rec["proposal"]["side"], "HOLD")
        self.assertFalse(rec["accepted"])

    def test_record_shadow_writes_both_logs(self):
        cfg = type("Cfg", (), {"interval": "60", "var_dir": self.var})()
        calls = self.var / "live_calls.jsonl"
        with patch.object(shadow.ea, "live_log_path", return_value=calls):
            rec = shadow.record_shadow(cfg, "SOLUSDT", _candles(),
                                       transport=_transport("SELL"), now=NOW)
        self.assertEqual(rec["proposal"]["side"], "SELL")
        written = [json.loads(l) for l in calls.read_text().splitlines()]
        self.assertEqual(len(written), 1)
        self.assertFalse(written[0]["accepted"])
        lines = (self.var / "advisor_shadow.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(lines[0])["symbol"], "SOLUSDT")

    def test_disabled_flag(self):
        with patch.dict(os.environ, {"BLACKBIRD_MODEL_ADVISOR": "1",
                                     "BLACKBIRD_ADVISOR_SHADOW": "0"}):
            self.assertFalse(shadow.shadow_enabled())
        with patch.dict(os.environ, {"BLACKBIRD_MODEL_ADVISOR": "1",
                                     "BLACKBIRD_ADVISOR_SHADOW": "1"}):
            self.assertTrue(shadow.shadow_enabled())
        with patch.dict(os.environ, {"BLACKBIRD_MODEL_ADVISOR": "0",
                                     "BLACKBIRD_ADVISOR_SHADOW": "1"}):
            self.assertFalse(shadow.shadow_enabled())

    def test_maybe_shadow_call_skips_checked_bar(self):
        cfg = type("Cfg", (), {"interval": "60", "var_dir": self.var,
                               "symbol": "BTCUSDT", "feed": "auto"})()
        candles = _candles()
        calls = []

        class FakeFeed:
            def candles(self, symbol, interval, limit):
                calls.append(symbol)
                return candles

        with patch.dict(os.environ, {"BLACKBIRD_MODEL_ADVISOR": "1",
                                     "BLACKBIRD_ADVISOR_SHADOW": "1"}), \
                patch.object(shadow, "record_shadow",
                             side_effect=lambda *a, **k: {"ok": True}) as rec:
            shadow.maybe_shadow_call(cfg, FakeFeed())
            shadow._RUN_LOCK.acquire()  # wait for the background thread
            shadow._RUN_LOCK.release()
            shadow.maybe_shadow_call(cfg, FakeFeed())
            shadow._RUN_LOCK.acquire()
            shadow._RUN_LOCK.release()
        self.assertEqual(rec.call_count, 1)
        self.assertGreaterEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
