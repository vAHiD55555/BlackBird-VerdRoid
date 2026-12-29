# -*- coding: utf-8 -*-
"""Tests for the offloaded feeds/dashboard split, webhook, and new feed sources."""

from __future__ import annotations

import json
import logging
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from blackbird.live import feeds as feeds_mod
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import (
    AutoFeed, Candle, GateFeed, GateGoldFeed, YahooFeed,
)
from blackbird.live.forex_dashboard import build_forex_overview
from blackbird.live.http import LiveError
from blackbird.live.news_feed import (
    NewsFeedReader, dedupe_items, parse_feed, read_jsonl,
)
from blackbird.live.price_webhook import (
    SIGNATURE_HEADER, build_price_payload, deliver_price_webhook,
    encode_payload, sign_body, verify_signature,
)
from blackbird.live.process_health import health_payload, start_health_server
from blackbird.live.process_status import process_statuses

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


class GateParserTests(unittest.TestCase):
    def test_gate_candles_parse_recorded_fixture(self):
        data = _fixture("gate_candles.json")
        seen = {}

        def fake(url, **kwargs):
            seen["url"] = url
            return data

        clocks = max(int(r["t"]) for r in data) + 60
        with mock.patch.object(feeds_mod, "get_json", side_effect=fake):
            rows = GateFeed(clock=lambda: clocks, retry_delay=0).candles(
                "BTCUSDT", "1m", 5)
        self.assertEqual(len(rows), 5)
        self.assertEqual([r.ts for r in rows], sorted(r.ts for r in rows))
        self.assertAlmostEqual(rows[-1].close, float(data[-1]["c"]))
        self.assertIn("futures/usdt/candlesticks", seen["url"])
        self.assertIn("contract=BTC_USDT", seen["url"])
        self.assertIn("interval=1m", seen["url"])

    def test_gate_is_first_auto_source_and_status_records_source(self):
        self.assertEqual(AutoFeed("auto").sources,
                         ["gate", "okx", "bitget", "mexc"])
        now = time.time()
        times = [int(now - 180), int(now - 120), int(now - 60)]

        def fake(url, **kwargs):
            if "api.gateio.ws" in url:
                raise LiveError("HTTP 403 blocked", status=403)
            if "www.okx.com" in url and "ticker" in url:
                return {"code": "0", "data": [{"last": "101.25"}]}
            if "www.okx.com" in url and "candles" in url:
                return {"code": "0", "data": [
                    [str(t * 1000), "100", "101", "99", "100.5", "1", "0", "0", "1"]
                    for t in reversed(times)]}
            raise AssertionError("unexpected " + url)

        with mock.patch.object(feeds_mod, "get_json", side_effect=fake):
            feed = AutoFeed("auto", retry_attempts=1, retry_delay=0,
                            clock=lambda: now)
            md = feed.market("BTCUSDT")
        st = feed.status_snapshot()
        self.assertEqual(feed.active, "okx")
        self.assertEqual(st["source"], "okx")
        self.assertTrue(st["last_update_time"])
        self.assertEqual(md.price, 101.25)


class YahooAndGoldParserTests(unittest.TestCase):
    def test_yahoo_eurusd_candles_parse_recorded_fixture(self):
        data = _fixture("yahoo_eurusd.json")
        res = data["chart"]["result"][0]
        last_ts = max(res["timestamp"])
        seen = {}

        def fake(url, **kwargs):
            seen["url"] = url
            return data

        with mock.patch.object(feeds_mod, "get_json", side_effect=fake):
            feed = YahooFeed(clock=lambda: last_ts + 60, retry_delay=0)
            rows = feed.candles("EURUSD", "60", 4)
        self.assertEqual(len(rows), 4)
        closes = [c for c in res["indicators"]["quote"][0]["close"] if c is not None]
        self.assertAlmostEqual(rows[-1].close, closes[-1], places=5)
        self.assertIn("query1.finance.yahoo.com", seen["url"])
        self.assertIn("EURUSD", seen["url"])
        self.assertEqual(feed.last_quote["source"], "yahoo")

    def test_gold_maps_to_comex_gc_futures_not_delisted_xauusd_x(self):
        self.assertEqual(YahooFeed.yahoo_symbol("XAUUSD"), "GC=F")
        self.assertNotIn("XAUUSD=X", YahooFeed.SYMBOL_MAP.values())
        data = _fixture("yahoo_gold.json")
        meta = data["chart"]["result"][0]["meta"]
        with mock.patch.object(feeds_mod, "get_json", return_value=data):
            feed = YahooFeed(clock=lambda: meta["regularMarketTime"], retry_delay=0)
            price = feed.ticker("XAUUSD")
        self.assertAlmostEqual(price, float(meta["regularMarketPrice"]))
        self.assertEqual(feed.last_quote["source"], "yahoo")
        self.assertEqual(feed.last_quote["symbol"], "XAUUSD")
        self.assertEqual(feed.last_quote["quality"], "live_quote")

    def test_gold_falls_back_to_gate_spot_xaut(self):
        tick = _fixture("gate_xaut_ticker.json")
        now = time.time()

        def fake(url, **kwargs):
            if "query1.finance.yahoo.com" in url:
                raise LiveError("yahoo unavailable", status=500)
            if "spot/tickers" in url and "XAUT_USDT" in url:
                return tick
            raise AssertionError("unexpected " + url)

        with mock.patch.object(feeds_mod, "get_json", side_effect=fake):
            feed = AutoFeed("auto", retry_attempts=1, retry_delay=0,
                            clock=lambda: now)
            price = feed.ticker("XAUUSD")
        self.assertAlmostEqual(price, float(tick[0]["last"]))
        self.assertEqual(feed.active, "gate-xaut")
        self.assertEqual(feed.last_quote["source"], "gate-xaut")

    def test_gate_xaut_candles_parse_recorded_fixture(self):
        data = _fixture("gate_xaut_candles.json")
        last_ts = max(int(r[0]) for r in data)
        with mock.patch.object(feeds_mod, "get_json", return_value=data):
            rows = GateGoldFeed(clock=lambda: last_ts + 60, retry_delay=0).candles(
                "XAUUSD", "1m", 5)
        self.assertEqual(len(rows), 5)
        self.assertAlmostEqual(rows[-1].close, float(data[-1][2]))
        self.assertAlmostEqual(rows[-1].open, float(data[-1][5]))


class WebhookTests(unittest.TestCase):
    def test_payload_fields_and_hmac_signature(self):
        payload = build_price_payload(
            symbol="BTCUSDT", timeframe="1m", last_close=48302.1,
            candle_timestamps=["2026-12-29T13:10:00Z"],
            indicators={"rsi14": 54.2, "vwap": 48250.0},
            processed_at="2026-12-29T13:12:03Z", source="gate")
        for key in ("symbol", "timeframe", "last_close", "candle_timestamps",
                    "indicators", "processed_at", "source"):
            self.assertIn(key, payload)
        body = encode_payload(payload)
        sig = sign_body("s3cret", body)
        self.assertTrue(verify_signature("s3cret", body, sig))
        self.assertFalse(verify_signature("wrong", body, sig))

        calls = []

        def poster(url, raw, headers, timeout):
            calls.append((url, raw, headers, timeout))
            return 200

        result = deliver_price_webhook("https://hook.example/prices", "s3cret",
                                       payload, poster=poster)
        self.assertTrue(result["delivered"])
        self.assertEqual(result["attempts"], 1)
        self.assertEqual(calls[0][2][SIGNATURE_HEADER],
                         sign_body("s3cret", calls[0][1]))

    def test_retry_three_times_with_backoff_then_drop_with_log(self):
        payload = build_price_payload(
            symbol="ETHUSDT", timeframe="4h", last_close=1555.41,
            candle_timestamps=[], indicators={}, source="gate")
        calls = []
        sleeps = []

        def failing(url, raw, headers, timeout):
            calls.append(1)
            raise RuntimeError("network down")

        with self.assertLogs("blackbird.price_webhook", level="ERROR") as logs:
            result = deliver_price_webhook(
                "https://hook.example/prices", "secret", payload,
                retries=3, backoff=0.5, poster=failing,
                sleeper=sleeps.append)
        self.assertFalse(result["delivered"])
        self.assertEqual(result["reason"], "dropped")
        self.assertEqual(result["attempts"], 4)      # initial + 3 retries
        self.assertEqual(len(calls), 4)
        self.assertEqual(sleeps, [0.5, 1.0, 2.0])
        self.assertTrue(any("dropped" in line for line in logs.output))

    def test_retry_then_succeeds_on_third_attempt(self):
        payload = build_price_payload(
            symbol="BTCUSDT", timeframe="1m", last_close=1.0,
            candle_timestamps=[], indicators={}, source="gate")
        calls = []
        sleeps = []

        def flaky(url, raw, headers, timeout):
            calls.append(1)
            if len(calls) < 3:
                raise RuntimeError("temporary")
            return 200

        result = deliver_price_webhook(
            "https://hook.example/prices", "secret", payload,
            retries=3, backoff=0.25, poster=flaky, sleeper=sleeps.append)
        self.assertTrue(result["delivered"])
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(sleeps, [0.25, 0.5])

    def test_unset_url_logs_and_continues_fail_open(self):
        payload = build_price_payload(
            symbol="BTCUSDT", timeframe="1m", last_close=1.0,
            candle_timestamps=[], indicators={}, source="gate")
        with mock.patch.dict(os.environ, {"BLACKBIRD_PRICE_WEBHOOK_URL": ""}):
            with self.assertLogs("blackbird.price_webhook", level="WARNING") as logs:
                result = deliver_price_webhook(
                    None, "secret", payload,
                    poster=lambda *a: self.fail("must not post"))
        self.assertFalse(result["delivered"])
        self.assertTrue(result["skipped"])
        self.assertEqual(result["reason"], "url_unset")
        self.assertTrue(any("unset" in line for line in logs.output))


class StaleSourceTests(unittest.TestCase):
    def test_old_timestamp_is_flagged_and_no_webhook_on_stale(self):
        import scripts.run_feed_prices as fp
        now = 1_800_000_000.0
        old = now - 3600

        class StaleFeed:
            active = "gate"

            def candles(self, symbol, interval, limit):
                return [Candle(ts=old, open=100, high=101, low=99,
                               close=100.5, volume=1.0)]

        rows = StaleFeed().candles("BTCUSDT", "1m", 1)
        stale, age = fp.is_stale_candles(rows, "1m", now=now)
        self.assertTrue(stale)
        self.assertGreater(age, 180)
        calls = []
        out = fp.run_cycle(StaleFeed(), ["BTCUSDT"], "1m", 1, "https://hook", "sec",
                           now=now, deliver=lambda *a: calls.append(a), log=lambda *a: None)
        self.assertEqual(calls, [])
        self.assertTrue(out["symbols"]["BTCUSDT"]["stale"])
        self.assertFalse(out["symbols"]["BTCUSDT"]["ok"])
        self.assertEqual(out["webhook"]["sent"], 0)

    def test_no_entry_on_stale_price_at_lifecycle(self):
        from blackbird.lifecycle import BlackBird
        from blackbird.models import Account, MarketData
        bird = BlackBird(Account(1000.0, 1000.0, 1000.0))
        stale = MarketData(symbol="BTCUSDT", price=100_000.0, vwap=99_900.0,
                           trend="up", timestamp=time.time() - 100_000)
        result = bird.run_cycle(stale)
        self.assertEqual(result.step, "stale")
        self.assertIsNone(result.order)

    def test_stale_feed_raises_and_marks_status_stale(self):
        old = 1_700_000_000.0
        payload = [{"t": int(old), "o": "1", "h": "2", "l": "0.5", "c": "1.5",
                    "v": "10"}]
        with mock.patch.object(feeds_mod, "get_json", return_value=payload):
            feed = AutoFeed("gate", retry_attempts=1, retry_delay=0,
                            clock=lambda: old + 3600)
            with self.assertRaises(LiveError):
                feed.candles("BTCUSDT", "1m", 1)
        self.assertTrue(feed.status_snapshot()["stale"])


class NewsFeedTests(unittest.TestCase):
    RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
      <title>Example News</title>
      <item><title>Market &amp; Bitcoin update</title>
        <description>&lt;p&gt;Summary one&lt;/p&gt;</description>
        <link>https://example.com/a</link><pubDate>Tue, 29 Dec 2026 10:00:00 GMT</pubDate></item>
      <item><title>Second headline</title><description>Summary two</description>
        <link>https://example.com/b</link></item>
    </channel></rss>"""

    def test_parse_feed_and_dedupe(self):
        items = parse_feed(self.RSS, "Example News", "https://example.com/rss",
                           fetched_at=1_800_000_000.0)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["title"], "Market & Bitcoin update")
        self.assertEqual(items[0]["summary"], "Summary one")
        merged, new_count = dedupe_items([], items)
        self.assertEqual(len(merged), 2)
        self.assertEqual(new_count, 2)
        again, new_count2 = dedupe_items(merged, items)
        self.assertEqual(len(again), 2)
        self.assertEqual(new_count2, 0)

    def test_reader_writes_small_deduped_jsonl_without_dashboard(self):
        tmp = Path(tempfile.mkdtemp())
        state = tmp / "news_feed.jsonl"
        calls = []

        def fake_fetch(url, timeout):
            calls.append(url)
            return self.RSS

        reader = NewsFeedReader(feeds=["https://example.com/rss"],
                                state_path=state,
                                fetch_text=fake_fetch,
                                clock=lambda: 1_800_000_000.0, max_items=50)
        first = reader.refresh()
        second = reader.refresh()
        self.assertTrue(first["ok"])
        self.assertEqual(first["total"], 2)
        self.assertEqual(first["new_items"], 2)
        self.assertEqual(second["new_items"], 0)
        rows = read_jsonl(state)
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]["id"], rows[1]["id"])
        self.assertEqual(len(calls), 2)

    def test_feed_scripts_import_without_dashboard_server(self):
        code = (
            "import sys; sys.path.insert(0, %r);"
            "import scripts.run_feed_prices, scripts.run_feed_news;"
            "print('blackbird.server' in sys.modules)" % str(ROOT)
        )
        out = subprocess.check_output([sys.executable, "-c", code],
                                      cwd=str(ROOT), text=True).strip()
        self.assertEqual(out, "False")


class StatusAndOffloadTests(unittest.TestCase):
    def test_three_process_status_files_and_section(self):
        tmp = Path(tempfile.mkdtemp())
        now = 1_800_000_000.0
        for name, service in (("dashboard", "dashboard"),
                              ("feed_prices", "feed-prices"),
                              ("feed_news", "feed-news")):
            (tmp / f"{name}_status.json").write_text(json.dumps({
                "service": service, "ok": True, "stale": False,
                "last_update": _iso(now), "last_update_ts": now,
            }), encoding="utf-8")
        # feed_prices/feed_news status file names differ from kind names
        (tmp / "feed_prices_status.json").write_text(json.dumps({
            "service": "feed-prices", "ok": True, "stale": False,
            "last_update": _iso(now), "last_update_ts": now}), encoding="utf-8")
        (tmp / "feed_news_status.json").write_text(json.dumps({
            "service": "feed-news", "ok": True, "stale": False,
            "last_update": _iso(now), "last_update_ts": now}), encoding="utf-8")
        procs = process_statuses(root=tmp, now=now)
        self.assertEqual(procs["count"], 3)
        self.assertTrue(procs["ok"])
        self.assertEqual([p["name"] for p in procs["items"]],
                         ["dashboard", "feed_prices", "feed_news"])
        for p in procs["items"]:
            self.assertEqual(p["last_update"], _iso(now))

    def test_dashboard_market_snapshot_reads_state_with_zero_outbound(self):
        from blackbird import server
        tmp = Path(tempfile.mkdtemp())
        state_path = tmp / "feed_prices_status.json"
        state_path.write_text(json.dumps({
            "service": "feed-prices", "ok": True, "stale": False,
            "last_update": _iso(time.time()), "last_update_ts": time.time(),
            "symbols": {"BTCUSDT": {
                "ok": True, "stale": False, "source": "gate",
                "last_close": 48302.1, "candle_ts": time.time(),
                "indicators": {"vwap": 48250.0, "trend": "up"},
            }},
        }), encoding="utf-8")
        old_data = server.STATE.get("data")
        old_slot = server.STATE.get("data_slot")
        try:
            with mock.patch.dict(os.environ, {
                    "BLACKBIRD_FEED_PRICES_STATUS": str(state_path)}):
                with mock.patch.object(server.STATE["hub"], "snapshot",
                                       side_effect=AssertionError("no outbound")):
                    server.STATE["data"] = None
                    server.STATE["data_slot"] = -1
                    with mock.patch.object(server.CFG, "symbol", "BTCUSDT"):
                        md = server.market_snapshot()
            self.assertEqual(md.price, 48302.1)
            self.assertEqual(md.trend, "up")
        finally:
            server.STATE["data"] = old_data
            server.STATE["data_slot"] = old_slot

    def test_dashboard_news_items_read_jsonl_only(self):
        from blackbird import server
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "news_feed.jsonl"
        path.write_text(json.dumps({
            "id": "n1", "title": "Headline one", "source": "Example",
            "summary": "s", "fetched_at": _iso(time.time()),
        }) + "\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {
                "BLACKBIRD_NEWS_FEED_JSONL": str(path)}):
            items = server._news_items(8)
            section = server._news_section()
        self.assertEqual(items[0]["title"], "Headline one")
        self.assertEqual(section["source"], "feed-news")
        self.assertEqual(section["count"], 1)

    def test_forex_overview_exposes_feed_last_update_and_stale(self):
        tmp = Path(tempfile.mkdtemp())
        now = time.time()
        (tmp / "engine_status_forex.json").write_text(json.dumps({
            "feed": "yahoo", "feed_source": "yahoo",
            "feed_last_update_time": _iso(now), "feed_stale": False,
            "feed_last_error": None,
        }), encoding="utf-8")
        cfg = LiveConfig(symbol="EURUSD", forex_enabled=True,
                         forex_balance=100.0, var_dir=tmp)
        with mock.patch.dict(os.environ, {
                "BLACKBIRD_FOREX_ENABLED": "1",
                "BLACKBIRD_FOREX_BALANCE": "100"}, clear=False):
            overview = build_forex_overview(cfg=cfg, var_dir=tmp, now=now)
        self.assertEqual(overview["feed_source"], "yahoo")
        self.assertEqual(overview["feed_last_update_time"], _iso(now))
        self.assertFalse(overview["feed_stale"])

    def test_healthz_helper_reports_last_update(self):
        payload = health_payload("feed-prices", lambda: {
            "ok": True, "stale": False, "last_update": _iso(1_800_000_000.0),
            "source": "gate"})
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["service"], "feed-prices")
        self.assertEqual(payload["source"], "gate")

    def test_dashboard_asset_and_process_section_present(self):
        html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "dashboard" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="processes"', html)
        self.assertIn('id="processesBody"', html)
        self.assertIn("processesBody", js)


if __name__ == "__main__":
    unittest.main()
