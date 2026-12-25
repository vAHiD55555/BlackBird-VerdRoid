"""Provider-selection regression tests for the paper dashboard."""

import unittest
from unittest import mock

from blackbird import server
from blackbird.market import SyntheticProvider
from blackbird.vercel_feed import VercelFeedProvider


class TestDashboardMarketProviderSelection(unittest.TestCase):
    def test_auto_mode_uses_public_feed_outside_vercel(self):
        # Provider construction is offline; this does not make an exchange request.
        with mock.patch.object(server.CFG, "feed", "auto"):
            provider = server._initial_market_provider()
        self.assertIsInstance(provider, VercelFeedProvider)
        self.assertEqual(provider.config.mode, "auto")

    def test_engine_feed_without_live_flag_is_not_claimed_live_or_synthetic(self):
        report = server._analysis({
            "available": True,
            "feed": "bybit",
            "_live_public": False,
        })
        opinion = report["opinions"][0]
        self.assertEqual(report["data_source"], "engine:bybit")
        self.assertIn("قابل اثبات نیست", opinion["detail"])
        self.assertNotIn("SyntheticProvider", opinion["detail"])
        self.assertTrue(any("live/stale" in item for item in opinion["supplementary"]))

    def test_explicit_synthetic_mode_is_test_demo_only(self):
        with mock.patch.object(server.CFG, "feed", "synthetic"):
            provider = server._initial_market_provider()
        self.assertIsInstance(provider, SyntheticProvider)


if __name__ == "__main__":
    unittest.main()
