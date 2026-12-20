import os
import tempfile
import unittest
from unittest.mock import patch

from blackbird.comprehensive_reports import (
    build_report_text,
    read_report,
    save_report,
    worker_review,
)


class ComprehensiveReportTests(unittest.TestCase):
    def test_report_contains_core_sections_and_marks_unknowns(self):
        text = build_report_text(
            {
                "account": {"equity": 999.18, "halted": False},
                "market": {"symbol": "BTCUSDT", "price": 65000.0,
                           "feed": "bybit", "stale": False},
                "risk": {"daily_loss": 0.01, "limits": {"daily": 0.04}},
                "journal": {"entries": 6, "ok": True},
                "errors": [],
                "sections": {"alpha": {"events": 10}},
            },
            config=type("Cfg", (), {"mode": "paper", "broker": "paper",
                                    "symbol": "BTCUSDT"})(),
            engine={"feed": "bybit", "feed_live": True},
            security={"overall": "yellow", "failed_count": 1,
                      "checks": [{"title": "test", "ok": False,
                                  "detail": "needs review"}]},
        )
        self.assertIn("گزارش جامع عملیاتی", text)
        self.assertIn("BTCUSDT", text)
        self.assertIn("۶) ارزیابی امنیت محلی", text)
        self.assertIn("نامشخص", text)
        self.assertIn("هیچ مجوزی برای معامله زنده", text)

    def test_saved_report_can_be_read_by_generated_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"BLACKBIRD_REPORTS_DIR": tmp}):
                report_id, filename = save_report("گزارش آزمایشی\n")
                self.assertTrue(filename.endswith(".txt"))
                self.assertEqual(read_report(report_id), "گزارش آزمایشی\n".encode("utf-8"))
                self.assertIsNone(read_report("../bad"))

    def test_worker_is_disabled_by_default(self):
        with patch.dict(os.environ, {
            "BLACKBIRD_REPORT_AI_ENABLED": "0",
            "BLACKBIRD_REPORT_WORKER_URL": "",
        }, clear=False):
            result = worker_review("report")
        self.assertFalse(result["available"])
        self.assertEqual(result["status"], "not_configured")


if __name__ == "__main__":
    unittest.main()
