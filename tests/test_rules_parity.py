"""آزمون هم‌ارزی: موتور اعلانی قانون اساسی باید عیناً همان پیشنهادهای RuleBook را بدهد."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from blackbird.live.config import LiveConfig
from blackbird.live.feeds import Candle
from blackbird.live.rulebook import RuleBook
from blackbird.rules.engine import ConstitutionEngine

FIXTURE = Path(__file__).parent / "fixtures" / "candles_openmind.json"
WINDOW = 120


def _candles() -> list[Candle]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return [Candle(ts=float(d["ts"]), open=d["open"], high=d["high"],
                   low=d["low"], close=d["close"],
                   volume=d.get("volume", 0.0)) for d in data]


class TestRuleBookParity(unittest.TestCase):
    def test_parameters_match_rule_config(self) -> None:
        eng = ConstitutionEngine.from_constitution()
        ref = RuleBook(LiveConfig()).rules
        for k, v in eng.rule_config_kwargs().items():
            self.assertEqual(getattr(ref, k), v, k)

    def test_proposals_are_identical_on_recorded_candles(self) -> None:
        candles = _candles()
        self.assertGreater(len(candles), WINDOW + 500)
        cfg = LiveConfig()
        ref = RuleBook(cfg)
        eng = ConstitutionEngine.from_constitution()

        evaluated = matched = proposals = 0
        mismatches = []
        equity = 10_000.0
        for i in range(WINDOW, len(candles)):
            window = candles[i - WINDOW + 1:i + 1]
            price = window[-1].close
            now = window[-1].ts
            # چرخهٔ کامل A7 هم پوشش داده می‌شود: هر ۴۰۰ کندل یک معاملهٔ قبلی.
            trades_today = 0 if i % 400 else 29
            last_ts = 0.0 if i % 400 else now - 300.0
            a = ref.evaluate(window, price, "BTCUSDT", equity, trades_today, last_ts, now)
            b = eng.evaluate(window, price, "BTCUSDT", equity, trades_today, last_ts, now)
            evaluated += 1
            if (a is None) != (b is None):
                mismatches.append((i, a, b))
                continue
            if a is not None:
                proposals += 1
                same = (a.side == b.side and a.entry == b.entry
                        and a.stop == b.stop and a.target == b.target
                        and a.confidence == b.confidence)
                if not same:
                    mismatches.append((i, (a.side, a.entry, a.stop, a.target),
                                       (b.side, b.entry, b.stop, b.target)))
                else:
                    matched += 1
                self.assertEqual(ref.size(a, equity), eng.size(b, equity))

        self.assertGreater(proposals, 100, "fixture must produce enough signals")
        self.assertEqual(mismatches, [])
        self.assertEqual(matched, proposals)
        print(f"parity: {matched}/{evaluated} bars, {proposals} proposals, 100.0% match")

    def test_dryrun_replays_without_enabling(self) -> None:
        from blackbird.rules import ops
        before = ops.state().get("enabled")
        res = ops.dryrun({})
        self.assertTrue(res["ok"], res)
        self.assertGreater(res["trades"], 0)
        self.assertEqual(res["cost_pct"], 0.22)
        # dry-run نباید وضعیت فعال‌سازی را تغییر دهد (مستقل از وضعیت فعلی)
        self.assertEqual(ops.state().get("enabled"), before)


if __name__ == "__main__":
    unittest.main()
