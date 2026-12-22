"""Fail-closed guard for operational Forex paper cycles."""

import unittest

from run_paper import _forex_feed_block_reason


class ForexPaperGuardTests(unittest.TestCase):
    def test_reference_rates_are_blocked(self):
        self.assertEqual(
            _forex_feed_block_reason("forex", "reference_real"),
            "forex_requires_fresh_tradable_quote_feed",
        )

    def test_synthetic_and_unavailable_fx_are_blocked(self):
        for quality in ("synthetic_fallback", "unavailable", "none", "", "real"):
            with self.subTest(quality=quality):
                self.assertIsNotNone(_forex_feed_block_reason("forex", quality))

    def test_validated_tradable_fx_feed_is_allowed(self):
        self.assertIsNone(_forex_feed_block_reason("forex", "live_quote"))

    def test_crypto_path_is_not_changed_by_forex_guard(self):
        for quality in ("reference_real", "synthetic_fallback", "real"):
            with self.subTest(quality=quality):
                self.assertIsNone(_forex_feed_block_reason("crypto", quality))


if __name__ == "__main__":
    unittest.main()
