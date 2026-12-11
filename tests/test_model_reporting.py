"""تست ثبت فعالیت مدل‌ها — پیش‌فرض روشن، append فوری، خلاصهٔ سهم ۴۸ساعته."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


class TestModelReporting(unittest.TestCase):
    def _store(self, tmp: str):
        from blackbird.model_report import ModelReportStore
        return ModelReportStore(persist_path=Path(tmp) / "model_reports.jsonl")

    def test_store_appends_immediately_and_reloads(self):
        from blackbird.model_report import ModelReport, ModelReportStore
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model_reports.jsonl"
            store = ModelReportStore(persist_path=path)
            now = time.time()
            old = ModelReport(model_id="old-model", model_name="Old", provider="ollama",
                              task_type="general", timestamp=now - 49 * 3600,
                              success=True, latency_ms=10, tokens_in=1, tokens_out=1,
                              cost_usd=0.0, within_free_tier=True)
            store.add(old)
            store.record("local-rule", "قاعده‌محور", "local", "general", True, 1.5, 4, 0, 0.0, True)
            store.record("local-rule", "قاعده‌محور", "local", "general", True, 2.5, 4, 0, 0.0, True)
            # append فوری: هر ۳ رکورد همین حالا روی دیسک است (نه فقط هر ۵۰ رکورد)
            self.assertEqual(len(path.read_text(encoding="utf-8").strip().splitlines()), 3)
            summary = store.get_provider_summary(since_hours=48)
            self.assertEqual(summary["total"], 2)  # رکورد ۴۹ساعته حذف شد
            by = summary["by_model"]["local/local-rule"]
            self.assertEqual(by["count"], 2)
            self.assertEqual(by["share_pct"], 100.0)
            reloaded = ModelReportStore(persist_path=path)
            self.assertEqual(reloaded.snapshot(since_hours=48)["total_reports"], 3)

    def test_ai_manager_records_rule_and_ai_calls(self):
        from blackbird.resources import AIManager
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            ai = AIManager(reports=store)
            rule = ai.handle("سلام، حالتون چطوره؟")
            self.assertFalse(rule.used_ai)
            deep = ai.handle("بازسازی عمیق کد و استدلال برای استراتژی جدید")
            self.assertTrue(deep.used_ai)
            lines = (Path(tmp) / "model_reports.jsonl").read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 2)
            recs = [json.loads(x) for x in lines]
            self.assertEqual(recs[0]["model_id"], "local-rule")
            self.assertEqual(recs[1]["model_id"], deep.model_id)
            snap = ai.snapshot()["model_reports"]["all_providers"]
            self.assertEqual(snap["total"], 2)
            shares = sorted(m["share_pct"] for m in snap["by_model"].values())
            self.assertEqual(shares, [50.0, 50.0])

    def test_reporting_off_only_via_explicit_env(self):
        from blackbird import model_report
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            old = model_report.MODEL_REPORTS
            try:
                model_report.MODEL_REPORTS = store
                with patch.dict(os.environ, {"BLACKBIRD_MODEL_REPORTING": "1"}):
                    self.assertIs(model_report.get_model_reports(), store)
                with patch.dict(os.environ, {"BLACKBIRD_MODEL_REPORTING": "0"}):
                    self.assertIsNone(model_report.get_model_reports())
                    self.assertIsNone(model_report.MODEL_REPORTS)
            finally:
                model_report.MODEL_REPORTS = old


if __name__ == "__main__":
    unittest.main()
