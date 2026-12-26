"""Tests: Core live paper path must use the constitution engine, fail closed."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from blackbird.cores import core_alpha
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import Candle
from blackbird.live.strategy import Strategy
from blackbird.models import MarketData, Side
from blackbird.rules.engine import ConstitutionEngine

ROOT = Path(__file__).resolve().parent.parent
CONSTITUTION = ROOT / "constitution" / "constitution.yaml"


def _cfg(tmp_path: Path) -> LiveConfig:
    cfg = LiveConfig(
        mode="paper",
        symbol="BTCUSDT",
        balance=10_000.0,
        var_dir=tmp_path,
        broker="paper",
        feed="synthetic",
        klines=140,
        poll=0.01,
        respect_market_session=False,
        plugins_enabled=False,
    )
    cfg.ensure_dirs()
    return cfg


def _candles(n: int = 130, start: float = 100.0, step: float = 0.5) -> list[Candle]:
    rows: list[Candle] = []
    ts = 1_700_000_000.0
    price = start
    for i in range(n):
        open_ = price
        close = open_ + step
        rows.append(Candle(
            ts=ts + i * 300,
            open=open_,
            high=close + 0.1,
            low=open_ - 0.1,
            close=close,
            volume=100.0 + i,
        ))
        price = close
    return rows


class FakeFeed:
    active = "mock"

    def __init__(self, candles: list[Candle], trend: str = "up") -> None:
        self._candles = list(candles)
        self._price = self._candles[-1].close
        self._trend = trend

    def market(self, symbol: str) -> MarketData:
        return MarketData(symbol=symbol, price=self._price, vwap=self._price,
                          trend=self._trend, timestamp=time.time())

    def candles(self, symbol: str, interval: str, limit: int) -> list[Candle]:
        return list(self._candles[-limit:])

    def ticker(self, symbol: str) -> float:
        return self._price


class LiveConstitutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.candles = _candles()

    def _alpha(self, cfg_dir: Path | None = None):
        cfg = _cfg(cfg_dir or (self.tmp / "var"))
        alpha = core_alpha.CoreAlpha(cfg)
        alpha.feed = FakeFeed(self.candles)
        return alpha

    def _temp_constitution(self) -> Path:
        const_dir = self.tmp / "constitution"
        const_dir.mkdir(parents=True, exist_ok=True)
        target = const_dir / "constitution.yaml"
        shutil.copyfile(CONSTITUTION, target)
        return target

    def _patch_constitution_path(self, target: Path):
        patcher = mock.patch.object(core_alpha, "CONSTITUTION_PATH", target)
        patcher.start()
        self.addCleanup(patcher.stop)
        env_patcher = mock.patch.dict(os.environ, {}, clear=False)
        env_patcher.start()
        self.addCleanup(env_patcher.stop)
        os.environ.pop("BLACKBIRD_CONSTITUTION_PATH", None)

    def test_live_default_path_uses_constitution_engine(self):
        alpha = self._alpha()
        self.assertIsInstance(alpha.rules, ConstitutionEngine)
        self.assertEqual(alpha.rules_error, "")
        expected = ConstitutionEngine.from_constitution(str(CONSTITUTION))
        self.assertEqual(alpha.rules.params, expected.params)
        alpha.bank.select = lambda regime: None  # no strategy -> default path
        prep = alpha.prepare()
        self.assertIsNotNone(prep)
        self.assertIsNone(prep["strategy"])
        self.assertIsInstance(prep["rules"], ConstitutionEngine)
        self.assertEqual(prep["proposal"].scout, "constitution")
        self.assertEqual(prep["proposal"].side, Side.BUY)
        self.assertEqual(alpha.snapshot()["rules_engine"], "constitution")
        self.assertEqual(alpha.snapshot()["rules_error"], "")

    def test_execute_reloads_external_position_and_does_not_double_open(self):
        from blackbird.live.brokers.paper import PaperBroker
        from blackbird.live.state import Store
        from blackbird.live.tracker import Tracker
        from blackbird.models import Order
        alpha = self._alpha()
        prepared = alpha.prepare()
        self.assertIsNotNone(prepared)
        pid = prepared["id"]
        proposal = prepared["proposal"]
        external_broker = PaperBroker(
            alpha.cfg.balance, path=alpha.cfg.var_dir / "broker_paper.json")
        external_store = Store(alpha.cfg)
        order = Order(symbol=proposal.symbol, side=proposal.side,
                      quantity=0.01, price=proposal.entry, maker=True)
        fees_before = external_broker.fees
        external_broker.submit(order)
        entry_fee = external_broker.fees - fees_before
        external_tracker = Tracker(alpha.cfg, external_store, external_broker)
        external_tracker.register(proposal, order, "external-order",
                                  entry_fee=entry_fee, proposal_id=pid)
        external_store.note_trade_opened(time.time())
        external_store.save()
        alpha.spool.put("decisions", {
            "id": pid, "approved": True, "risk_multiplier": 1.0,
        })
        alpha.spool.put("verdicts", {
            "id": pid, "allow": True, "checks": {"paper": {"ok": True}},
        })

        result = alpha.execute(pid)
        self.assertIsNone(result)
        self.assertAlmostEqual(alpha.broker.qty, 0.01, places=8)
        self.assertEqual(alpha.store._open["proposal_id"], pid)

    def test_proposal_binds_constitution_and_risk_overlay(self):
        from blackbird.cores.core_alpha import constitution_fingerprint
        alpha = self._alpha()
        alpha.bank.select = lambda regime: None
        prep = alpha.prepare()
        self.assertIsNotNone(prep)
        payload = alpha.spool.get("proposals", prep["id"])
        self.assertEqual(payload["constitution_version"], prep["rules"].constitution_version)
        self.assertEqual(payload["constitution_fingerprint"], constitution_fingerprint(prep["rules"]))
        self.assertAlmostEqual(payload["risk_overlay"], prep["risk_overlay"])
        self.assertGreater(payload["risk_overlay"], 0.0)
        self.assertLessEqual(payload["risk_overlay"], 1.0)

    def test_changing_constitution_parameter_changes_live_decision(self):
        target = self._temp_constitution()
        self._patch_constitution_path(target)
        alpha = self._alpha()
        alpha.bank.select = lambda regime: None
        first = alpha.prepare()
        self.assertIsNotNone(first)
        self.assertEqual(first["proposal"].side, Side.BUY)

        text = target.read_text(encoding="utf-8")
        old = "default: 1.2\n        min: 0.5\n        max: 5.0"
        new = "default: 5.0\n        min: 0.5\n        max: 5.0"
        self.assertIn(old, text)
        target.write_text(text.replace(old, new, 1), encoding="utf-8")

        # Same CoreAlpha instance reloads the constitution and now refuses entry.
        second = alpha.prepare()
        self.assertIsNone(second)
        self.assertEqual(alpha.rules.params["min_atr_mult"], 5.0)
        kinds = [e["kind"] for e in alpha.journal.tail(200)]
        self.assertIn("no_trade", kinds)

    def test_state_override_changes_live_decision(self):
        target = self._temp_constitution()
        (target.parent / "state.json").write_text(
            json.dumps({"overrides": {"rr": 4.0}}), encoding="utf-8")
        self._patch_constitution_path(target)
        alpha = self._alpha()
        alpha.bank.select = lambda regime: None
        prep = alpha.prepare()
        self.assertIsNotNone(prep)
        self.assertEqual(prep["rules"].params["rr"], 4.0)
        proposal = prep["proposal"]
        stop_dist = abs(proposal.entry - proposal.stop)
        target_dist = abs(proposal.target - proposal.entry)
        self.assertAlmostEqual(target_dist, 4.0 * stop_dist, places=5)

    def test_strategy_path_uses_constitution_engine(self):
        alpha = self._alpha()
        for strategy in alpha.bank.active():
            alpha.bank.retire(strategy.id)
        custom = Strategy.new(
            name="constitution strategy", kind="trend", regime="any",
            params={
                "ema_fast": 10, "ema_slow": 50, "atr_period": 14,
                "atr_mult": 2.0, "rr": 3.0, "min_edge_mult": 1.5,
                "min_atr_mult": 1.2, "max_hold_bars": 12, "slope_lookback": 3,
            },
            source="manual", status="active",
        )
        alpha.bank.add(custom)
        prep = alpha.prepare()
        self.assertIsNotNone(prep)
        self.assertEqual(prep["strategy"].id, custom.id)
        self.assertIsInstance(prep["rules"], ConstitutionEngine)
        self.assertEqual(prep["rules"].params["ema_fast"], 10)
        self.assertEqual(prep["rules"].params["ema_slow"], 50)
        self.assertEqual(prep["rules"].params["rr"], 3.0)
        proposal = prep["proposal"]
        stop_dist = abs(proposal.entry - proposal.stop)
        self.assertAlmostEqual(abs(proposal.target - proposal.entry),
                               3.0 * stop_dist, places=5)

    def test_invalid_strategy_override_fails_closed(self):
        alpha = self._alpha()
        for strategy in alpha.bank.active():
            alpha.bank.retire(strategy.id)
        bad = Strategy.new(
            name="bad bounds", kind="trend", regime="any",
            params={"min_atr_mult": 99.0}, source="manual", status="active",
        )
        alpha.bank.add(bad)
        prep = alpha.prepare()
        self.assertIsNone(prep)
        self.assertIn("min_atr_mult", alpha.snapshot()["rules_error"])
        self.assertIn("constitution_error",
                      [e["kind"] for e in alpha.journal.tail(200)])

    def test_missing_constitution_fails_closed_and_reports_error(self):
        missing = self.tmp / "no-such-constitution.yaml"
        self._patch_constitution_path(missing)
        alpha = self._alpha()
        self.assertIsNone(alpha.rules)
        self.assertIn("قانون اساسی پیدا نشد", alpha.rules_error)
        self.assertIsNone(alpha.prepare())
        snap = alpha.snapshot()
        self.assertEqual(snap["rules_engine"], "constitution")
        self.assertIn("قانون اساسی پیدا نشد", snap["rules_error"])
        self.assertIn("constitution_error",
                      [e["kind"] for e in alpha.journal.tail(200)])
        self.assertEqual(alpha.spool.pending("proposals", 0), [])

    def test_invalid_constitution_fails_closed_and_reports_error(self):
        target = self.tmp / "constitution" / "constitution.yaml"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("version: 1\nmode: live\narticles: [\n", encoding="utf-8")
        self._patch_constitution_path(target)
        alpha = self._alpha()
        self.assertIsNone(alpha.rules)
        self.assertTrue(alpha.rules_error)
        self.assertIsNone(alpha.prepare())
        snap = alpha.snapshot()
        self.assertEqual(snap["rules_engine"], "constitution")
        self.assertTrue(snap["rules_error"])
        self.assertIn("constitution_error",
                      [e["kind"] for e in alpha.journal.tail(200)])
        self.assertEqual(alpha.spool.pending("proposals", 0), [])

    def test_invalid_state_override_fails_closed(self):
        target = self._temp_constitution()
        (target.parent / "state.json").write_text(
            json.dumps({"overrides": {"rr": 99.0}}), encoding="utf-8")
        self._patch_constitution_path(target)
        alpha = self._alpha()
        alpha.bank.select = lambda regime: None
        self.assertIsNone(alpha.prepare())
        self.assertTrue(alpha.snapshot()["rules_error"])
        self.assertIn("constitution_error",
                      [e["kind"] for e in alpha.journal.tail(200)])


if __name__ == "__main__":
    unittest.main()
