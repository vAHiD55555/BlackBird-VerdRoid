# -*- coding: utf-8 -*-
"""Tests for the separate Forex paper engine, state/journal and isolation."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from blackbird.live.brokers.rest import make_broker
from blackbird.live.config import LiveConfig
from blackbird.live.forex_dashboard import build_forex_overview
from blackbird.live.instruments import infer_market
from blackbird.live.journal import DiskJournal
from blackbird.live.spool import Spool
from blackbird.live.state import ClosedTrade, Store
from blackbird.models import Order, Side

import bb_forex_engine as engine

ROOT = Path(__file__).resolve().parent.parent


def _write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _seed_main_files(tmp: Path) -> None:
    _write_json(tmp / "live_state.json", {
        "equity": 1000.0, "day": time.strftime("%Y-%m-%d", time.gmtime()),
        "start_of_day_equity": 1000.0, "peak_equity": 1000.0,
        "trades_today": 4, "halted": False, "halt_reason": "", "cycles": 9,
        "closed": [],
    })
    _write_json(tmp / "broker_paper.json", {
        "cash": 1000.0, "qty": 0.0, "entry": 0.0, "opened": 0.0,
        "fees": 0.0, "swaps": 0.0, "symbol": "BTCUSDT", "ts": 123.0,
    })
    (tmp / "trades.jsonl").write_text(
        json.dumps({"id": "main-1", "symbol": "BTCUSDT", "pnl": 5.0}) + "\n",
        encoding="utf-8")
    (tmp / "spool").mkdir(parents=True, exist_ok=True)
    (tmp / "spool" / "HALT").write_text("main_halt", encoding="utf-8")
    (tmp / "journal").mkdir(parents=True, exist_ok=True)
    (tmp / "journal" / "alpha.jsonl").write_text(
        json.dumps({"index": 0, "kind": "proposal", "payload": "{}",
                    "prev_hash": "0", "hash": "h"}) + "\n",
        encoding="utf-8")


class FakeFeed:
    active = "frankfurter"
    mode = "frankfurter"

    def __init__(self, prices):
        self.prices = prices
        self.calls = []

    def ticker(self, symbol):
        self.calls.append(symbol)
        return self.prices[symbol]


class ForexStateSeparationTests(unittest.TestCase):
    def test_store_forex_paths_and_start_equity_are_separate(self):
        tmp = Path(tempfile.mkdtemp())
        _seed_main_files(tmp)
        main_before = {
            p: p.read_bytes() for p in (
                tmp / "live_state.json", tmp / "broker_paper.json",
                tmp / "trades.jsonl", tmp / "journal" / "alpha.jsonl")
        }
        crypto = LiveConfig(symbol="BTCUSDT", balance=1000.0,
                            forex_balance=100.0, var_dir=tmp)
        crypto_store = Store(crypto)
        self.assertEqual(crypto_store.path, tmp / "live_state.json")
        self.assertEqual(crypto_store.trades_path, tmp / "trades.jsonl")
        self.assertEqual(crypto_store.state.equity, 1000.0)

        fx = engine.forex_cfg(LiveConfig(
            symbol="BTCUSDT", balance=1000.0, forex_balance=100.0,
            forex_enabled=True, var_dir=tmp))
        fx_store = Store(fx)
        self.assertEqual(fx_store.path, tmp / "live_state_forex.json")
        self.assertEqual(fx_store.trades_path, tmp / "trades_forex.jsonl")
        self.assertEqual(fx_store.state.equity, 100.0)
        fx_store.mark(99.0)
        fx_store.add_closed(ClosedTrade(
            id="fx-1", symbol="EURUSD", side="BUY", qty=1000.0,
            entry=1.08, exit=1.081, stop=1.07, target=1.09,
            opened=1.0, closed=2.0, r_multiple=0.1, pnl=0.9,
            fee=0.1, reason="target"))
        fx_store.save()

        self.assertTrue((tmp / "live_state_forex.json").exists())
        self.assertTrue((tmp / "trades_forex.jsonl").exists())
        self.assertFalse((tmp / "equity_snapshots.jsonl").exists())
        after = {p: p.read_bytes() for p in main_before}
        self.assertEqual(main_before, after)


class ForexJournalTests(unittest.TestCase):
    def test_journal_is_forex_named_and_fx_quote_payload_matches_tab(self):
        tmp = Path(tempfile.mkdtemp())
        _seed_main_files(tmp)
        main_before = {
            p: p.read_bytes() for p in (
                tmp / "live_state.json", tmp / "spool" / "HALT",
                tmp / "journal" / "alpha.jsonl")
        }
        fx = engine.forex_cfg(LiveConfig(
            symbol="BTCUSDT", balance=1000.0, forex_balance=100.0,
            forex_enabled=True, var_dir=tmp))
        journal = DiskJournal(fx, "alpha")
        self.assertEqual(journal.path, tmp / "journal" / "alpha_forex.jsonl")

        now = time.time()
        prices = {"EURUSD": 1.0871, "GBPUSD": 1.2634, "USDJPY": 157.25,
                  "XAUUSD": 3590.7}
        feed = FakeFeed(prices)
        out = engine.append_fx_quotes(fx, feed, journal, fx.symbols, now=now)
        self.assertEqual([q["symbol"] for q in out["quotes"]], fx.symbols)
        self.assertEqual(out["errors"], [])
        self.assertEqual(feed.calls, fx.symbols)

        lines = [json.loads(x) for x in journal.path.read_text(
            encoding="utf-8").splitlines() if x.strip()]
        self.assertEqual(len(lines), 4)
        for line in lines:
            self.assertEqual(line["kind"], "fx_quote")
            payload = json.loads(line["payload"])
            self.assertEqual(payload["source"], "frankfurter")
            self.assertEqual(payload["quality"], "reference_real")
            self.assertIsNone(payload["bid"])
            self.assertIsNone(payload["ask"])
            self.assertIsNone(payload["spread_bps"])
            self.assertAlmostEqual(payload["mid"], prices[payload["symbol"]])
            self.assertEqual(payload["commission_model"],
                             fx.forex_commission_model)
            self.assertTrue(payload["timestamp"])
            self.assertTrue(payload["paper_only"])

        # Dashboard with crypto-only server config still discovers Forex symbols
        # from the Forex journal and clears the waiting state.
        server_cfg = LiveConfig(symbol="BTCUSDT", balance=1000.0,
                                forex_balance=100.0, forex_enabled=True,
                                var_dir=tmp)
        with mock.patch.dict(os.environ, {
                "BLACKBIRD_FOREX_ENABLED": "1",
                "BLACKBIRD_FOREX_BALANCE": "100"}, clear=False):
            overview = build_forex_overview(cfg=server_cfg, now=now)
        self.assertEqual(overview["configured_symbols"], [])
        self.assertEqual(overview["symbols"],
                         ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"])
        self.assertIsNone(overview["waiting_reason"])
        quote = overview["last_quote"]
        self.assertEqual(quote["symbol"], "XAUUSD")
        self.assertAlmostEqual(quote["mid"], 3590.7)
        self.assertEqual(quote["source"], "frankfurter")
        self.assertEqual(quote["quality"], "reference_real")
        self.assertEqual(len(overview["quotes"]), 4)

        self.assertEqual(main_before, {p: p.read_bytes() for p in main_before})


class ForexCycleIsolationTests(unittest.TestCase):
    def test_forex_cycle_never_touches_main_files(self):
        tmp = Path(tempfile.mkdtemp())
        _seed_main_files(tmp)
        watched = [
            tmp / "live_state.json", tmp / "broker_paper.json",
            tmp / "trades.jsonl", tmp / "spool" / "HALT",
            tmp / "journal" / "alpha.jsonl",
        ]
        before = {p: p.read_bytes() for p in watched}
        spool_before = sorted(p.name for p in (tmp / "spool").iterdir())

        fx = engine.forex_cfg(LiveConfig(
            symbol="BTCUSDT", balance=1000.0, forex_balance=100.0,
            forex_enabled=True, var_dir=tmp))
        feed = FakeFeed({"EURUSD": 1.0871, "GBPUSD": 1.2634, "USDJPY": 157.25,
                         "XAUUSD": 3590.7})
        journal = DiskJournal(fx, "alpha")

        def fake_runner(cfg):
            store = Store(cfg)
            store.state.cycles = int(store.state.cycles) + 1
            store.mark(float(cfg.forex_balance))
            store.save()
            spool = Spool(cfg)
            spool.put("proposals", {
                "id": f"p-{cfg.symbol}", "symbol": cfg.symbol, "side": "BUY",
                "entry": 1.0, "stop": 0.9, "target": 1.1,
            })
            DiskJournal(cfg, "alpha").append(
                "proposal", {"symbol": cfg.symbol})
            broker = make_broker(cfg, cfg.var_dir / "broker_paper.json")
            if broker.position() is None:
                qty = 1000.0 if cfg.symbol != "XAUUSD" else 0.01
                broker.submit(Order(symbol=cfg.symbol, side=Side.BUY,
                                    quantity=qty, price=feed.prices[cfg.symbol],
                                    maker=True))
            return {"executed": True}

        out = engine.run_forex_cycle(fx, feed, journal, fx.symbols,
                                     cycle_runner=fake_runner)
        self.assertEqual(len(out["quotes"]), 4)
        self.assertEqual(len(out["results"]), 4)
        self.assertEqual(out["errors"], [])

        self.assertEqual(before, {p: p.read_bytes() for p in watched})
        self.assertEqual(spool_before,
                         sorted(p.name for p in (tmp / "spool").iterdir()))
        self.assertFalse((tmp / "equity_snapshots.jsonl").exists())

        self.assertTrue((tmp / "live_state_forex.json").exists())
        self.assertTrue((tmp / "broker_forex_paper.json").exists())
        self.assertTrue((tmp / "journal" / "alpha_forex.jsonl").exists())
        proposals = list((tmp / "spool_forex" / "proposals").glob("*.json"))
        self.assertEqual(len(proposals), 4)
        broker_data = json.loads((tmp / "broker_forex_paper.json").read_text(
            encoding="utf-8"))
        self.assertEqual(broker_data["symbol"], "EURUSD")
        self.assertLess(broker_data["cash"], 100.0)
        state_data = json.loads((tmp / "live_state_forex.json").read_text(
            encoding="utf-8"))
        self.assertEqual(state_data["equity"], 100.0)


class ForexEngineConfigTests(unittest.TestCase):
    def test_engine_defaults_are_paper_forex_pairs_and_gold(self):
        self.assertEqual(engine.forex_symbols(),
                         ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"])
        with mock.patch.dict(os.environ, {
                "BLACKBIRD_SYMBOLS": "BTCUSDT,ETHUSDT,SOLUSDT"}, clear=False):
            self.assertEqual(engine.forex_symbols(),
                             ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"])
        cfg = engine.forex_cfg(LiveConfig(
            symbol="BTCUSDT", balance=1000.0, forex_balance=100.0,
            forex_enabled=True))
        self.assertEqual(cfg.mode, "paper")
        self.assertEqual(cfg.broker, "forex_paper")
        self.assertEqual(cfg.feed, "frankfurter")
        self.assertEqual(cfg.interval, "60")
        self.assertEqual(cfg.symbols,
                         ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"])
        self.assertTrue(all(infer_market(s) == "forex" for s in cfg.symbols))

    def test_launcher_spawns_separate_forex_engine(self):
        launcher = (ROOT / "run_dashboard.py").read_text(encoding="utf-8")
        self.assertIn("def start_forex_engine", launcher)
        self.assertIn("bb_forex_engine.py", launcher)
        self.assertIn("forex_engine = start_forex_engine()", launcher)
        # Main crypto engine symbol list is untouched.
        self.assertNotIn("BLACKBIRD_SYMBOLS", launcher)
        source = (ROOT / "bb_forex_engine.py").read_text(encoding="utf-8")
        self.assertIn("engine_status_forex.json", source)
        self.assertIn("EURUSD", source)
        self.assertIn("fx_quote", source)


if __name__ == "__main__":
    unittest.main()
