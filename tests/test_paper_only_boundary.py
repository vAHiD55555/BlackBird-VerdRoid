"""Regression tests for the repository-wide Paper-only execution boundary."""

from __future__ import annotations

import unittest

from blackbird.live.brokers import make_broker
from blackbird.live.brokers.rest import BybitBroker, BinanceBroker
from blackbird.live.config import LiveConfig
from blackbird.live.http import LiveError


class TestPaperOnlyBoundary(unittest.TestCase):
    def test_live_mode_is_invalid(self):
        cfg = LiveConfig(mode="live", broker="paper")
        errors = cfg.validate()
        self.assertTrue(any("LIVE_TRADING_DISABLED" in item for item in errors))
        with self.assertRaisesRegex(LiveError, "LIVE_TRADING_DISABLED"):
            make_broker(cfg)

    def test_live_broker_is_rejected_even_when_mode_says_paper(self):
        cfg = LiveConfig(mode="paper", broker="bybit", api_key="x", api_secret="y")
        errors = cfg.validate()
        self.assertTrue(any("LIVE_BROKER_DISABLED" in item for item in errors))
        with self.assertRaisesRegex(LiveError, "LIVE_BROKER_DISABLED"):
            make_broker(cfg)

    def test_direct_live_broker_constructors_are_blocked(self):
        cfg = LiveConfig(mode="paper", broker="paper", api_key="x", api_secret="y")
        for broker_type in (BybitBroker, BinanceBroker):
            with self.assertRaisesRegex(LiveError, "LIVE_BROKER_DISABLED"):
                broker_type(cfg)

    def test_auto_and_paper_configurations_remain_paper(self):
        for broker in ("auto", "paper"):
            cfg = LiveConfig(mode="paper", broker=broker)
            instance = make_broker(cfg)
            self.assertFalse(getattr(instance, "live", True))


if __name__ == "__main__":
    unittest.main()
