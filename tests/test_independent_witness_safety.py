"""Safety regression tests for independent market-price witness handling."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from blackbird.cores.core_gamma import CoreGamma
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import AutoFeed
from blackbird.live.http import LiveError


class _Provider:
    def __init__(self, name: str, price: float):
        self.name = name
        self.price = price

    def ticker(self, _symbol: str) -> float:
        return self.price


class TestIndependentWitness(unittest.TestCase):
    def test_dual_rejects_single_provider_instead_of_duplicating_price(self):
        feed = object.__new__(AutoFeed)
        feed.mode = "auto"
        feed._feeds_for = lambda _symbol: [_Provider("provider-a", 100.0)]
        with self.assertRaisesRegex(LiveError, "fewer than two distinct providers"):
            feed.dual("BTCUSDT", 100.0)

    def test_dual_returns_two_distinct_provider_quotes(self):
        feed = object.__new__(AutoFeed)
        feed.mode = "auto"
        feed._feeds_for = lambda _symbol: [
            _Provider("provider-a", 100.0),
            _Provider("provider-b", 100.2),
        ]
        self.assertEqual(feed.dual("BTCUSDT", 100.0), (100.0, 100.2, "provider-a"))

    def test_gamma_vetoes_when_independent_witness_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = LiveConfig(
                mode="paper",
                symbol="BTCUSDT",
                balance=10_000.0,
                var_dir=Path(tmp),
                broker="paper",
                feed="auto",
                plugins_enabled=False,
            )
            gamma = CoreGamma(cfg)
            gamma.dolphin.review = lambda _proposal: (True, "ok")
            gamma.feed.dual = lambda *_args: (_ for _ in ()).throw(
                LiveError("only one source available")
            )
            passed = SimpleNamespace(ok=True, detail="ok")
            gamma.lawyer.check = lambda *_args: passed
            gamma.auditor.audit = lambda *_args: passed

            result = gamma.review({
                "scout": "test",
                "side": "BUY",
                "symbol": "BTCUSDT",
                "entry": 100.0,
                "stop": 99.0,
                "target": 102.0,
                "rationale": "safety regression",
                "confidence": 0.5,
            })

            self.assertFalse(result["allow"])
            self.assertFalse(result["checks"]["witness"]["ok"])
            self.assertIn("veto", result["checks"]["witness"]["detail"])


if __name__ == "__main__":
    unittest.main()
