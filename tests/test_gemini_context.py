"""CoreAlpha must send Gemini on-duty a rich market/recent feature pack."""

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
from blackbird.live.state import ClosedTrade
from blackbird.models import MarketData


def _candles(n: int = 450, start: float = 100.0, step: float = 0.5) -> list[Candle]:
    rows: list[Candle] = []
    ts = 1_700_000_000.0
    price = start
    for i in range(n):
        open_ = price
        close = open_ + step
        rows.append(Candle(ts=ts + i * 3600, open=open_, high=close + 1.5,
                           low=open_ - 1.5, close=close,
                           volume=100.0 + i))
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


def _closed(pnl: float, r_multiple: float, ts: float, idx: int) -> ClosedTrade:
    return ClosedTrade(
        id=f"t{idx}", symbol="BTCUSDT", side="BUY", qty=0.1,
        entry=100.0, exit=101.0, stop=98.0, target=104.0,
        opened=ts - 3600, closed=ts, r_multiple=r_multiple, pnl=pnl,
        fee=0.1, reason="target")


class GeminiContextTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.cfg = LiveConfig(
            mode="paper", symbol="BTCUSDT", balance=10_000.0,
            var_dir=self.tmp / "var", broker="paper", feed="synthetic",
            klines=450, poll=0.01, respect_market_session=False,
            plugins_enabled=False)
        self.cfg.ensure_dirs()
        self.journal = self.tmp / "journal" / "gemini_onduty.jsonl"
        self.state = self.tmp / "journal" / "gemini_onduty_state.json"
        self.env = {
            "BLACKBIRD_GEMINI_ONDUTY": "1",
            "GEMINI_API_KEY": "test-key-not-real",
            "BLACKBIRD_GEMINI_ONDUTY_MIN_INTERVAL": "0",
            "BLACKBIRD_GEMINI_ONDUTY_DAILY_CAP": "100",
            "BLACKBIRD_GEMINI_ONDUTY_BACKOFF": "0",
            "BLACKBIRD_GEMINI_ONDUTY_JOURNAL": str(self.journal),
            "BLACKBIRD_GEMINI_ONDUTY_STATE": str(self.state),
        }

    def test_core_alpha_passes_market_and_recent_features(self):
        alpha = core_alpha.CoreAlpha(self.cfg)
        alpha.feed = FakeFeed(_candles())
        alpha.bank.select = lambda regime: None
        now = time.time()
        old = now - 2 * 86400
        for idx, (pnl, r, ts) in enumerate([
                (10.0, 1.0, old), (-5.0, -1.0, now), (-3.0, -0.6, now),
                (8.0, 1.6, now), (-1.0, -0.5, now)]):
            alpha.store.state.closed.append(_closed(pnl, r, ts, idx))

        captured: list[str] = []

        def fake_post(model, payload, key, timeout):
            text = payload["contents"][0]["parts"][0]["text"]
            captured.append(text)
            body = {"candidates": [{"content": {"parts": [
                {"text": json.dumps({"verdict": "ALLOW", "reason": "ok",
                                     "confidence": 0.5})}]}}]}
            return 200, body

        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(go, "_http_post", side_effect=fake_post):
            prep = alpha.prepare()

        self.assertIsNotNone(prep)
        self.assertEqual(len(captured), 1)
        state = json.loads(captured[0].split("\nSTATE:\n", 1)[1])
        market = state["market"]
        for key in ("atr_pct", "vol_ratio", "change_24h_pct",
                    "dist_stop_atr", "dist_target_atr"):
            self.assertIsInstance(market[key], (int, float), key)
        self.assertEqual(market["trend_1h"], "up")
        self.assertEqual(market["trend_4h"], "up")
        self.assertIsInstance(market["rsi_14"], (int, float))
        self.assertGreater(market["atr_pct"], 0)
        self.assertGreater(market["vol_ratio"], 0)
        self.assertGreater(market["dist_stop_atr"], 0)
        self.assertGreater(market["dist_target_atr"], 0)
        recent = state["recent"]
        self.assertEqual(recent["last10_wins"], 2)
        self.assertEqual(recent["last10_losses"], 3)
        self.assertAlmostEqual(recent["last10_avg_r"], 0.1, places=3)
        self.assertAlmostEqual(recent["today_pnl"], -1.0, places=2)
        self.assertEqual(recent["consecutive_losses"], 1)

    def test_uncomputable_features_are_skipped_not_guessed(self):
        alpha = core_alpha.CoreAlpha(self.cfg)
        alpha.feed = FakeFeed(_candles(n=20))
        alpha.bank.select = lambda regime: None
        market = core_alpha._gemini_market_features(
            _candles(n=20), type("P", (), {"entry": 100.0, "stop": 98.0,
                                           "target": 104.0})(), 100.0)
        self.assertNotIn("trend_1h", market)
        self.assertNotIn("trend_4h", market)
        self.assertNotIn("change_24h_pct", market)
        self.assertNotIn("vol_ratio", market)
        self.assertIn("atr_pct", market)
        alpha.store.state.closed.clear()
        recent = core_alpha._gemini_recent_features(alpha.store)
        self.assertEqual(recent["last10_wins"], 0)
        self.assertEqual(recent["consecutive_losses"], 0)


if __name__ == "__main__":
    unittest.main()
