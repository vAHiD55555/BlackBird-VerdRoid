"""Signal diagnostics aggregation tests."""

import tempfile
import time
import unittest
from pathlib import Path

from blackbird.live.config import LiveConfig
from blackbird.live.journal import DiskJournal
from blackbird.live.signal_diagnostics import SignalDiagnostics


class SignalDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = LiveConfig(
            mode="paper", broker="paper", symbol="BTCUSDT",
            balance=10_000.0, var_dir=Path(self.tmp.name) / "var",
            plugins_enabled=False,
        )
        self.cfg.ensure_dirs()

    def tearDown(self):
        self.tmp.cleanup()

    def test_aggregates_rejection_reasons_and_hit_rate(self):
        journal = DiskJournal(self.cfg, "alpha")
        now = time.time()
        journal.append("signal_evaluation", {
            "ts": now - 60, "symbol": "BTCUSDT", "strategy": "trend",
            "proposal_generated": False, "dominant_rejection": "atr_too_small",
        })
        journal.append("signal_evaluation", {
            "ts": now - 30, "symbol": "ETHUSDT", "strategy": "trend",
            "proposal_generated": True, "dominant_rejection": None,
        })
        result = SignalDiagnostics(self.cfg).inspect(hours=1, now=now)
        self.assertEqual(result["evaluations"], 2)
        self.assertEqual(result["proposals"], 1)
        self.assertEqual(result["rejections"], 1)
        self.assertEqual(result["hit_rate_pct"], 50.0)
        self.assertEqual(result["dominant_rejection"], "atr_too_small")
        self.assertEqual(result["rejection_counts"]["atr_too_small"], 1)

    def test_no_data_is_explicit(self):
        result = SignalDiagnostics(self.cfg).inspect(hours=48)
        self.assertEqual(result["status"], "NO_DATA")
        self.assertIsNone(result["hit_rate_pct"])

    def test_corrupt_alpha_journal_fails_closed(self):
        path = self.cfg.var_dir / "journal" / "alpha.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{bad", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            SignalDiagnostics(self.cfg).inspect(hours=48)


if __name__ == "__main__":
    unittest.main()
