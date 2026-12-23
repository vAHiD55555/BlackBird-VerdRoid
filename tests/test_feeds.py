"""Tests for the live feed layer: adapters, retries, staleness and strict modes."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from blackbird.live.engine_state import read_engine_state
from blackbird.live.feeds import (
    AutoFeed, BitgetFeed, BybitFeed, MexcFeed, OkxFeed,
)
from blackbird.live.http import LiveError

NOW = 1_700_000_000.0
MS = 1000


def _series(count: int = 3, end: float = NOW - 60) -> list[float]:
    """Ascending 5m open times (seconds), oldest first."""
    return [end - 300 * i for i in range(count - 1, -1, -1)]


def _bybit_kline(times, price=48_000.0):
    # Bybit returns newest first.
    return {"result": {"list": [
        [int(t * MS), str(price), str(price + 10), str(price - 10),
         str(price + 5), "12.5"] for t in reversed(times)
    ]}}


def _okx_candles(times, price=48_000.0):
    # OKX returns newest first.
    return {"code": "0", "data": [
        [str(int(t * MS)), str(price), str(price + 10), str(price - 10),
         str(price + 5), "12.5", "0", "0", "1"] for t in reversed(times)
    ]}


def _bitget_candles(times, price=48_000.0):
    return {"code": "00000", "data": [
        [str(int(t * MS)), str(price), str(price + 10), str(price - 10),
         str(price + 5), "12.5", "600000"] for t in reversed(times)
    ]}


def _mexc_klines(times, price=48_000.0):
    # MEXC returns oldest first.
    return [[int(t * MS), str(price), str(price + 10), str(price - 10),
             str(price + 5), "12.5", int(t * MS) + 299_000, "0"]
            for t in times]


class TestAdapters(unittest.TestCase):
    def test_bybit_candles_sorted_and_seconds(self):
        times = _series()
        with patch("blackbird.live.feeds.get_json",
                   return_value=_bybit_kline(times)):
            rows = BybitFeed(clock=lambda: NOW, retry_delay=0).candles(
                "BTCUSDT", "5", 120)
        self.assertEqual([r.ts for r in rows], times)  # ascending, seconds
        self.assertEqual(rows[-1].close, 48_005.0)

    def test_bybit_ticker(self):
        payload = {"result": {"list": [{"lastPrice": "48123.4"}]}}
        with patch("blackbird.live.feeds.get_json", return_value=payload):
            self.assertEqual(BybitFeed(retry_delay=0).ticker("BTCUSDT"), 48123.4)

    def test_bybit_pagination_fills_short_pages(self):
        """Short or empty pages keep paging back until the request is filled."""
        times = _series(4, end=NOW - 60)
        calls = []

        def fake(url, **kwargs):
            calls.append(url)
            if "end=" not in url:
                return _bybit_kline(times[-1:])  # short first page
            end_ms = int(url.split("end=")[1].split("&")[0])
            older = [t for t in times if int(t * MS) < end_ms]
            if not older:
                return {"result": {"list": []}}
            if len(calls) == 2:
                return {"result": {"list": []}}  # one transient empty page
            return _bybit_kline([older[-1]])

        with patch("blackbird.live.feeds.get_json", side_effect=fake):
            rows = BybitFeed(clock=lambda: NOW, retry_delay=0).candles(
                "BTCUSDT", "5", 4)
        self.assertEqual([r.ts for r in rows], times)
        self.assertGreaterEqual(len(calls), 5)

    def test_bybit_rate_limit_code_is_retried(self):
        """retCode 10006 (rate limit) is a retryable error, not empty history."""
        times = _series(3)
        answers = [
            {"retCode": 10006, "retMsg": "Too many visits", "result": {"list": []}},
            _bybit_kline(times),
        ]

        def fake(url, **kwargs):
            return answers.pop(0)

        with patch("blackbird.live.feeds.get_json", side_effect=fake):
            rows = BybitFeed(clock=lambda: NOW, retry_delay=0,
                             retry_attempts=2).candles("BTCUSDT", "5", 3)
        self.assertEqual([r.ts for r in rows], times)

    def test_okx_candles_sorted_and_seconds(self):
        times = _series()
        with patch("blackbird.live.feeds.get_json",
                   return_value=_okx_candles(times)):
            rows = OkxFeed(clock=lambda: NOW, retry_delay=0).candles(
                "BTCUSDT", "5", 120)
        self.assertEqual([r.ts for r in rows], times)
        self.assertEqual(rows[0].open, 48_000.0)

    def test_okx_ticker_uses_dash_symbol(self):
        seen = {}

        def fake(url, **kwargs):
            seen["url"] = url
            return {"code": "0", "data": [{"last": "48001.7"}]}

        with patch("blackbird.live.feeds.get_json", side_effect=fake):
            self.assertEqual(OkxFeed(retry_delay=0).ticker("BTCUSDT"), 48001.7)
        self.assertIn("instId=BTC-USDT", seen["url"])

    def test_okx_error_code_is_an_error(self):
        with patch("blackbird.live.feeds.get_json",
                   return_value={"code": "51001", "msg": "no data"}):
            with self.assertRaises(LiveError):
                OkxFeed(retry_attempts=1).ticker("BTCUSDT")

    def test_bitget_ticker_and_candles(self):
        times = _series()

        def fake(url, **kwargs):
            if "tickers" in url:
                return {"code": "00000", "data": [{"lastPr": "47999.5"}]}
            return _bitget_candles(times)

        with patch("blackbird.live.feeds.get_json", side_effect=fake):
            feed = BitgetFeed(clock=lambda: NOW, retry_delay=0)
            self.assertEqual(feed.ticker("BTCUSDT"), 47999.5)
            rows = feed.candles("BTCUSDT", "5", 120)
        self.assertEqual([r.ts for r in rows], times)
        self.assertEqual(rows[-1].volume, 12.5)

    def test_mexc_ticker_and_candles(self):
        times = _series()

        def fake(url, **kwargs):
            if "ticker/price" in url:
                return {"symbol": "BTCUSDT", "price": "48010.2"}
            return _mexc_klines(times)

        with patch("blackbird.live.feeds.get_json", side_effect=fake):
            feed = MexcFeed(clock=lambda: NOW, retry_delay=0)
            self.assertEqual(feed.ticker("BTCUSDT"), 48010.2)
            rows = feed.candles("BTCUSDT", "5", 120)
        self.assertEqual([r.ts for r in rows], times)


class TestRetries(unittest.TestCase):
    def test_5xx_retries_with_exponential_backoff_then_succeeds(self):
        calls, sleeps = [], []

        def fake(url, **kwargs):
            calls.append(url)
            if len(calls) < 3:
                raise LiveError("HTTP 503 unavailable", status=503)
            return {"price": "42.5"}

        with patch("blackbird.live.feeds.get_json", side_effect=fake):
            feed = MexcFeed(retry_attempts=3, retry_delay=0.4,
                            sleep=sleeps.append)
            self.assertEqual(feed.ticker("BTCUSDT"), 42.5)
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [0.4, 0.8])

    def test_429_retries_then_raises(self):
        calls = []

        def fake(url, **kwargs):
            calls.append(url)
            raise LiveError("HTTP 429 rate limited", status=429)

        with patch("blackbird.live.feeds.get_json", side_effect=fake):
            feed = OkxFeed(retry_attempts=3, retry_delay=0, sleep=lambda _s: None)
            with self.assertRaises(LiveError) as ctx:
                feed.ticker("BTCUSDT")
        self.assertEqual(len(calls), 3)
        self.assertEqual(ctx.exception.status, 429)

    def test_network_error_retries(self):
        calls = []

        def fake(url, **kwargs):
            calls.append(url)
            raise LiveError(f"network {url}: connection reset")

        with patch("blackbird.live.feeds.get_json", side_effect=fake):
            with self.assertRaises(LiveError):
                MexcFeed(retry_attempts=2, retry_delay=0,
                         sleep=lambda _s: None).ticker("BTCUSDT")
        self.assertEqual(len(calls), 2)

    def test_403_is_not_retried(self):
        calls = []

        def fake(url, **kwargs):
            calls.append(url)
            raise LiveError("HTTP 403 blocked", status=403)

        with patch("blackbird.live.feeds.get_json", side_effect=fake):
            with self.assertRaises(LiveError):
                BybitFeed(retry_attempts=3, retry_delay=0,
                          sleep=lambda _s: None).ticker("BTCUSDT")
        self.assertEqual(len(calls), 1)


class TestStaleCandles(unittest.TestCase):
    def test_stale_candles_are_rejected(self):
        old = [NOW - 2400, NOW - 2100, NOW - 1800]  # newest 30m old
        with patch("blackbird.live.feeds.get_json",
                   return_value=_mexc_klines(old)):
            with self.assertRaises(LiveError) as ctx:
                MexcFeed(clock=lambda: NOW, retry_attempts=1).candles(
                    "BTCUSDT", "5", 120)
        self.assertIn("stale candles", str(ctx.exception))

    def test_fresh_candles_are_accepted(self):
        with patch("blackbird.live.feeds.get_json",
                   return_value=_mexc_klines(_series())):
            rows = MexcFeed(clock=lambda: NOW, retry_attempts=1).candles(
                "BTCUSDT", "5", 120)
        self.assertEqual(len(rows), 3)


class TestStrictModes(unittest.TestCase):
    def test_bybit_mode_never_falls_back_to_synthetic(self):
        def fake(url, **kwargs):
            raise LiveError("HTTP 403 blocked", status=403)

        with patch("blackbird.live.feeds.get_json", side_effect=fake):
            feed = AutoFeed("bybit", retry_attempts=2, retry_delay=0,
                            clock=lambda: NOW)
            with self.assertRaises(LiveError):
                feed.market("BTCUSDT")
        status = feed.status_snapshot()
        self.assertEqual(status["sources"], ["bybit"])
        self.assertNotEqual(status["source"], "synthetic")
        self.assertFalse(status["live"])
        self.assertTrue(status["stale"])
        self.assertIn("bybit", status["last_error"])

    def test_candles_also_raise_instead_of_synthetic(self):
        def fake(url, **kwargs):
            raise LiveError("HTTP 500", status=500)

        with patch("blackbird.live.feeds.get_json", side_effect=fake):
            feed = AutoFeed("okx", retry_attempts=1, retry_delay=0,
                            clock=lambda: NOW)
            with self.assertRaises(LiveError):
                feed.candles("BTCUSDT", "5", 20)
        self.assertNotEqual(feed.active, "synthetic")

    def test_auto_chain_fails_over_to_okx(self):
        times = _series()
        seen = []

        def fake(url, **kwargs):
            seen.append(url)
            if "api.bybit.com" in url:
                raise LiveError("HTTP 403 blocked", status=403)
            if "www.okx.com" in url and "ticker" in url:
                return {"code": "0", "data": [{"last": "48123.4"}]}
            if "www.okx.com" in url and "candles" in url:
                return _okx_candles(times)
            raise AssertionError(f"unexpected url {url}")

        with patch("blackbird.live.feeds.get_json", side_effect=fake):
            feed = AutoFeed("auto", retry_attempts=1, retry_delay=0,
                            clock=lambda: NOW)
            data = feed.market("BTCUSDT")
        self.assertEqual(feed.active, "okx")
        self.assertEqual(data.price, 48123.4)
        status = feed.status_snapshot()
        self.assertTrue(status["live"])
        self.assertFalse(status["stale"])
        self.assertIsNone(status["last_error"])
        self.assertEqual(status["sources"], ["bybit", "okx", "bitget", "mexc"])
        self.assertTrue(any("api.bybit.com" in u for u in seen))

    def test_synthetic_only_when_explicitly_configured(self):
        feed = AutoFeed("synthetic", clock=lambda: NOW)
        data = feed.market("BTCUSDT")
        self.assertEqual(feed.active, "synthetic")
        self.assertEqual(data.symbol, "BTCUSDT")
        self.assertFalse(feed.status_snapshot()["live"])

        auto = AutoFeed("auto")
        self.assertNotIn("synthetic", auto.status_snapshot()["sources"])

    def test_unknown_mode_errors_without_synthetic(self):
        feed = AutoFeed("carrier-pigeon")
        self.assertEqual(feed.sources, [])
        with self.assertRaises(LiveError):
            feed.ticker("BTCUSDT")
        self.assertFalse(feed.status_snapshot()["live"])

    def test_stale_flag_after_silence(self):
        now = [NOW]
        feed = AutoFeed("synthetic", clock=lambda: now[0], stale_after_sec=60)
        feed.market("BTCUSDT")
        self.assertFalse(feed.status_snapshot()["stale"])
        now[0] += 120
        status = feed.status_snapshot()
        self.assertTrue(status["stale"])
        self.assertGreater(status["last_tick_age_sec"], 60)

    def test_frankfurter_mode_only_works_for_forex(self):
        feed = AutoFeed("frankfurter", clock=lambda: NOW)
        with self.assertRaises(LiveError):
            feed.ticker("BTCUSDT")
        # But EURUSD works
        with patch("blackbird.live.feeds.get_json",
                   return_value={"rates": {"USD": 1.087}}):
            price = feed.ticker("EURUSD")
        self.assertAlmostEqual(price, 1.087)
        self.assertEqual(feed.active, "frankfurter")
        self.assertEqual(feed.active_quality, "reference_real")


class TestEngineStateExposure(unittest.TestCase):
    def test_feed_status_fields_are_exposed(self):
        tmp = Path(tempfile.mkdtemp())
        snapshot = {
            "ts": NOW,
            "symbol": "BTCUSDT",
            "price": 48100.0,
            "feed": "okx",
            "feed_live": True,
            "feed_last_tick_at": NOW - 5,
            "feed_last_error": None,
            "feed_stale": False,
            "feed_sources": ["bybit", "okx", "bitget", "mexc"],
            "mode": "paper",
            "stale_seconds": 180,
        }
        (tmp / "engine_status.json").write_text(
            json.dumps({"at": "2026-12-07 00:00:00", "snapshot": snapshot}),
            encoding="utf-8")
        state = read_engine_state(var_dir=tmp)
        self.assertEqual(state["feed"], "okx")
        self.assertTrue(state["feed_live"])
        self.assertEqual(state["feed_last_tick_at"], NOW - 5)
        self.assertFalse(state["feed_stale"])
        self.assertEqual(state["feed_sources"], snapshot["feed_sources"])

    def test_large_journal_is_read_from_tail_only(self):
        tmp = Path(tempfile.mkdtemp())
        journal = tmp / "journal"
        journal.mkdir()
        big = journal / "alpha.jsonl"
        with big.open("w", encoding="utf-8") as fh:
            for i in range(5000):
                fh.write(json.dumps({"index": i, "kind": "observe"}) + "\n")
        state = read_engine_state(var_dir=tmp)
        self.assertEqual(state["journal_count"], 5000)
        self.assertTrue(state["journal_ok"])
        self.assertLessEqual(len(state["journal_entries"]), 400)
        recent = state["journal_recent"]
        self.assertEqual(len(recent), 40)
        self.assertEqual([r["index"] for r in recent], list(range(4960, 5000)))
        self.assertEqual(recent[0]["core"], "alpha")


if __name__ == "__main__":
    unittest.main()