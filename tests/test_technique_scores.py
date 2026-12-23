"""Tests for the technique-bank scoring registry (blackbird.live.technique_scores)."""

import json
import tempfile
import unittest
from pathlib import Path

from blackbird.live import technique_scores as ts


class TechniqueScoresTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.reg = Path(self.tmp.name) / "scores.json"
        self.md = Path(self.tmp.name) / "bank.md"
        self.md.write_text(
            "## ۱) فهرست تکنیک‌ها (نمای کلی)\n\n"
            "| کد | تکنیک | بازار | تایم‌فریم | سطح ایجنت | وضعیت پیشنهادی شروع |\n"
            "|---|---|---|---|---|---|\n"
            "| T01 | ترند | فارکس | روزانه | مبتدی | ✅ |\n"
            "| T02 | بریک‌اوت | کریپتو | ۴ساعته | مبتدی | ✅ |\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_sync_adds_all_bank_ids(self):
        reg = ts.update_scores([], path=self.reg, md_path=self.md)
        ids = {e["id"] for e in reg["techniques"]}
        self.assertEqual(ids, {"T01", "T02"})
        self.assertTrue(self.reg.exists())

    def test_never_deletes_unknown_or_rejected_techniques(self):
        reg = ts.update_scores([], path=self.reg, md_path=self.md)
        # A technique removed from the markdown (or rejected) must stay in the registry.
        reg["techniques"].append(ts._blank_entry("T99", "قدیمی"))
        reg["techniques"][0]["score"] = -30
        reg["techniques"][0]["status"] = "rejected"
        ts.save_registry(reg, self.reg)
        reg2 = ts.update_scores([], path=self.reg, md_path=self.md)
        by_id = {e["id"]: e for e in reg2["techniques"]}
        self.assertIn("T99", by_id)
        self.assertIn("T01", by_id)
        self.assertEqual(by_id["T01"]["status"], "rejected")

    def test_positive_paper_results_raise_score(self):
        trades = [{"technique": "T01", "r_multiple": r, "pnl": r * 10}
                  for r in (2.0, -1.0, 2.0, 2.0, -1.0, 2.0)]
        reg = ts.update_scores(trades, path=self.reg, md_path=self.md)
        e = {x["id"]: x for x in reg["techniques"]}["T01"]
        # avg R = (2-1+2+2-1+2)/6 = 1.0 -> paper points = round(20*1.0) = 20
        self.assertEqual(e["paper"]["n"], 6)
        self.assertEqual(e["score"], 20)
        self.assertGreater(e["score"], 0)
        self.assertEqual(e["breakdown"]["paper"], 20)

    def test_negative_paper_results_lower_score_and_reject(self):
        trades = [{"technique": "T02", "r_multiple": -1.0, "pnl": -5.0}
                  for _ in range(10)]
        reg = ts.update_scores(trades, path=self.reg, md_path=self.md)
        e = {x["id"]: x for x in reg["techniques"]}["T02"]
        self.assertEqual(e["score"], -20)
        self.assertEqual(e["status"], "rejected")
        self.assertTrue(e["history"])

    def test_update_is_idempotent(self):
        trades = [{"technique": "T01", "r_multiple": 1.5, "pnl": 5.0}
                  for _ in range(6)]
        ts.update_scores(trades, path=self.reg, md_path=self.md)
        first = json.loads(self.reg.read_text(encoding="utf-8"))
        ts.update_scores(trades, path=self.reg, md_path=self.md)
        second = json.loads(self.reg.read_text(encoding="utf-8"))
        h1 = {e["id"]: len(e["history"]) for e in first["techniques"]}
        h2 = {e["id"]: len(e["history"]) for e in second["techniques"]}
        self.assertEqual(h1, h2)

    def test_history_grows_when_score_changes(self):
        trades = [{"technique": "T01", "r_multiple": 1.0, "pnl": 4.0}
                  for _ in range(5)]
        ts.update_scores(trades, path=self.reg, md_path=self.md)
        reg = ts.update_scores(trades + [{"technique": "T01", "r_multiple": 0.5, "pnl": 2.0}],
                               path=self.reg, md_path=self.md)
        e = {x["id"]: x for x in reg["techniques"]}["T01"]
        self.assertGreaterEqual(len(e["history"]), 2)
        last = e["history"][-1]
        self.assertEqual(last["score"], e["score"])
        self.assertEqual(sum(h["delta"] for h in e["history"]), e["score"])

    def test_backtest_thresholds_and_drawdown_penalty(self):
        entry = ts._blank_entry("T01")
        entry["backtest"] = {"n": 10, "avg_r": 1.0, "max_dd": None}
        ts.recompute_entry(entry, [])
        self.assertEqual(entry["breakdown"]["backtest"], 0)  # below 30 trades
        self.assertEqual(entry["status"], "collecting")
        entry["backtest"] = {"n": 67, "avg_r": 0.4, "max_dd": 0.25}
        ts.recompute_entry(entry, [])
        self.assertEqual(entry["breakdown"]["backtest"], 10)
        self.assertEqual(entry["breakdown"]["dd_penalty"], -10)
        self.assertEqual(entry["score"], 0)

    def test_manual_adjust_and_status(self):
        entry = ts._blank_entry("T07")
        entry["manual_adjust"] = 15
        entry["manual_note"] = "یادداشت اپراتور"
        entry["manual_status"] = "paused"
        ts.recompute_entry(entry, [])
        self.assertEqual(entry["score"], 15)
        self.assertEqual(entry["status"], "paused")

    def test_scout_mapping(self):
        self.assertEqual(ts.technique_for_scout("simple-trend"), "T03")
        self.assertEqual(ts.technique_for_scout(None), "")
        grouped = ts.collect_paper_trades([{"scout": "simple-trend", "r_multiple": 1.0}])
        self.assertEqual(len(grouped["T03"]), 1)

    def test_markdown_table_refresh(self):
        self.md.write_text(
            self.md.read_text(encoding="utf-8")
            + "\n<!-- TECHNIQUE_SCORES:START -->\n<!-- TECHNIQUE_SCORES:END -->\n",
            encoding="utf-8",
        )
        reg = ts.update_scores([], path=self.reg, md_path=self.md)
        self.assertTrue(ts.update_markdown_table(reg, self.md))
        text = self.md.read_text(encoding="utf-8")
        self.assertIn("`T01`", text)
        self.assertFalse(ts.update_markdown_table(reg, self.md))  # unchanged

    def test_repo_bank_has_registry_entry_for_every_technique(self):
        bank_ids = {row["id"] for row in ts.parse_bank_ids()}
        self.assertIn("T01", bank_ids)
        self.assertGreaterEqual(len(bank_ids), 14)
        reg = ts.load_registry()
        reg_ids = {e["id"] for e in reg["techniques"]}
        self.assertTrue(bank_ids.issubset(reg_ids))
        for e in reg["techniques"]:
            self.assertIsInstance(e["score"], int)
            self.assertIn("history", e)


if __name__ == "__main__":
    unittest.main()
