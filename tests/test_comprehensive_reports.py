import os
import tempfile
import unittest
from unittest.mock import patch

from blackbird.comprehensive_reports import (
    build_report_text,
    read_report,
    save_report,
    worker_review,
    load_trade_records,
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

    def test_trade_history_is_read_without_mutating_source_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            trade_path = os.path.join(tmp, "trades.jsonl")
            with open(trade_path, "w", encoding="utf-8") as handle:
                handle.write('{"id":"t1","symbol":"BTCUSDT","side":"SELL","entry":100,"exit":99,"pnl":1.0,"fee":0.1,"accounting_complete":true}\\n')
            with patch.dict(os.environ, {"BLACKBIRD_VAR_DIR": tmp}):
                trades = load_trade_records()
            self.assertEqual(len(trades), 1)
            self.assertEqual(trades[0]["symbol"], "BTCUSDT")
            self.assertEqual(trades[0]["pnl"], 1.0)
            with open(trade_path, "r", encoding="utf-8") as handle:
                self.assertEqual(len(handle.readlines()), 1)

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
