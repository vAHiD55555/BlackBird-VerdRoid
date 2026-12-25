"""Tests for the fixed semantic colour/glyph map and the separated
log-stream / server-2 dashboard design.

Covers the required checks:
  * colours/glyphs come from one fixed map and unknown input is rejected;
  * log-stream line format/parse + unique id;
  * data-tree retention (dedupe, pruning with persistent tree);
  * complete fallback when server 2 is absent (old local behavior);
  * sidecar HTTP ingest + dashboard serving from the stream.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from blackbird.live import analyst_client, analyst_forward, log_stream, performance_server, semantic
from services.dashboard_analyst import analyst as svc
from services.dashboard_analyst import dashboard as svc_dashboard
from services.dashboard_analyst import stream as svc_stream
from services.dashboard_analyst.app import make_handler
from services.dashboard_analyst.run import replay_stream_file

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "dashboard" / "static"
SIDE_STATIC = ROOT / "services" / "dashboard_analyst" / "static"


def _lines(specs):
    out = []
    for item in specs:
        kind, data = item
        out.append(log_stream.format_record(kind, data, source="core", ts=1000.0 + len(out)))
    return out


def _clean_env(**extra):
    env = {"BLACKBIRD_DASHBOARD_URL": "", "BLACKBIRD_ANALYST_URL": "",
           "BLACKBIRD_LOG_ONLY": "", "BLACKBIRD_ANALYST_SECRET": "",
           "BLACKBIRD_ANALYST_TIMEOUT": "0.2", "ANALYST_SECRET": "",
           "ANALYST_DASHBOARD_PUBLIC": "", "ANALYST_STREAM_KEEP": "0"}
    env.update(extra)
    return mock.patch.dict(os.environ, env, clear=False)


class SemanticMapTests(unittest.TestCase):
    def test_fixed_map_and_unknown_rejected(self):
        self.assertEqual(set(semantic.SEMANTIC_MAP.keys()), {
            "profit", "loss", "risk", "onduty", "veto", "error", "quiet", "unknown",
        })
        seen_cls = set()
        for key, entry in semantic.SEMANTIC_MAP.items():
            self.assertEqual(entry["key"], key)
            self.assertIn(entry["glyph"], semantic.GLYPHS)
            self.assertTrue(entry["cls"].startswith("sem-"))
            self.assertNotIn(entry["cls"], seen_cls)
            seen_cls.add(entry["cls"])
            self.assertTrue(entry["symbol"].strip())
            self.assertTrue(entry["label_fa"].strip())
            got = semantic.resolve(key)
            self.assertEqual(got, entry)
            got["label_fa"] = "changed"
            self.assertNotEqual(semantic.SEMANTIC_MAP[key]["label_fa"], "changed")
        for bad in ("evil", "PROFIT", "", None, 5, ["profit"], {"key": "profit"}, "#ff0000"):
            self.assertIsNone(semantic.resolve(bad), f"accepted unknown key {bad!r}")
            with self.assertRaises(ValueError):
                semantic.require(bad)
            self.assertEqual(semantic.sanitize_key(bad), "unknown")
            self.assertEqual(semantic.meaning_for_event(bad, {}), "unknown")

    def test_meaning_helpers_are_fixed_keys(self):
        self.assertEqual(semantic.meaning_for_pnl(2.5), "profit")
        self.assertEqual(semantic.meaning_for_pnl(-1), "loss")
        self.assertEqual(semantic.meaning_for_pnl(0), "unknown")
        self.assertEqual(semantic.meaning_for_pnl("x"), "unknown")
        self.assertEqual(semantic.meaning_for_pnl(True), "unknown")
        self.assertEqual(semantic.meaning_for_event("proposal_vetoed", {}), "veto")
        self.assertEqual(semantic.meaning_for_event("watch_error", {}), "error")
        self.assertEqual(semantic.meaning_for_event("watch_quiet", {}), "quiet")
        self.assertEqual(semantic.meaning_for_event("trade_closed", {"pnl": -3}), "loss")
        self.assertEqual(semantic.meaning_for_event("onduty_state", {"to": True}), "onduty")
        self.assertEqual(semantic.meaning_for_event("onduty_state", {"to": False}), "quiet")
        self.assertEqual(semantic.meaning_for_risk({"halted": True}), "risk")
        self.assertEqual(semantic.meaning_for_risk({"drawdown_pct": 8, "drawdown_limit_pct": 10}), "risk")
        self.assertEqual(semantic.meaning_for_risk({"drawdown_pct": 1, "drawdown_limit_pct": 10, "equity": 100}), "onduty")
        self.assertEqual(semantic.meaning_for_risk({}), "quiet")
        self.assertEqual(semantic.meaning_for_onduty("active"), "onduty")
        self.assertEqual(semantic.meaning_for_onduty("active", errors=2), "error")
        self.assertEqual(semantic.meaning_for_onduty("off"), "quiet")
        self.assertEqual(semantic.meaning_for_onduty("weird"), "unknown")

        self.assertEqual(semantic.overall_meaning(halted=True, errors=3), "risk")
        self.assertEqual(semantic.overall_meaning(errors=1, realized_pnl=10, closed_trades=1), "error")
        self.assertEqual(semantic.overall_meaning(realized_pnl=10, closed_trades=1), "profit")
        self.assertEqual(semantic.overall_meaning(realized_pnl=-2, closed_trades=1), "loss")
        self.assertEqual(semantic.overall_meaning(vetoes=1, lines=3), "veto")
        self.assertEqual(semantic.overall_meaning(active_lanes=1), "onduty")
        self.assertEqual(semantic.overall_meaning(lines=2), "onduty")
        self.assertEqual(semantic.overall_meaning(), "quiet")
        for kwargs in ({"errors": 1}, {"realized_pnl": 2, "closed_trades": 1}, {}, {"halted": True}):
            self.assertIn(semantic.overall_meaning(**kwargs), semantic.SEMANTIC_KEYS)

    def test_js_and_css_mirror_the_python_map(self):
        js = (STATIC / "semantic.js").read_text(encoding="utf-8")
        css = (STATIC / "semantic.css").read_text(encoding="utf-8")
        for key, entry in semantic.SEMANTIC_MAP.items():
            literal = ('%s: {cls:"%s", glyph:"%s", symbol:"%s", label:"%s"}'
                       % (key, entry["cls"], entry["glyph"], entry["symbol"], entry["label_fa"]))
            self.assertIn(literal, js, f"semantic.js out of sync for {key}")
            self.assertIn("." + entry["cls"] + "{", css)
            self.assertIn(".glyph-" + entry["glyph"], css)
        self.assertIn('if (typeof key !== "string" || !has(MAP, key)) return null;', js)
        self.assertIn("if (!def) return false;", js)
        self.assertNotIn(".innerHTML", js)
        self.assertIn("@media (prefers-reduced-motion:reduce)", css)

    def test_pages_and_csp_friendly_assets(self):
        for path in (STATIC / "semantic.css", STATIC / "semantic.js",
                     STATIC / "logs.css", STATIC / "logs.js",
                     SIDE_STATIC / "dashboard.html", SIDE_STATIC / "dashboard.css",
                     SIDE_STATIC / "dashboard.js", ROOT / "dashboard" / "logs.html"):
            self.assertTrue(path.is_file(), f"missing {path}")
        for html_path in (ROOT / "dashboard" / "logs.html", SIDE_STATIC / "dashboard.html"):
            html = html_path.read_text(encoding="utf-8")
            self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)[^>]*>", "inline script found")
            self.assertNotRegex(html, r"\sstyle\s*=", "inline style found")
            self.assertNotRegex(html, r"\son[a-z]+\s*=", "inline handler found")
            self.assertIn('href="/static/semantic.css', html)
            self.assertIn('src="/static/semantic.js', html)
        perf = (ROOT / "dashboard" / "performance.html").read_text(encoding="utf-8")
        self.assertIn('href="/static/semantic.css', perf)
        self.assertIn('src="/static/semantic.js', perf)

    def test_inject_links_adds_semantic_assets_without_inline(self):
        raw = b'<!doctype html><html><head><link rel="stylesheet" href="/static/x.css"></head><body><p>x</p></body></html>'
        out = performance_server._inject_links(raw, "mobile.html", "9").decode("utf-8")
        self.assertIn('href="/static/semantic.css?v=9"', out)
        self.assertIn('src="/static/semantic.js?v=9"', out)
        self.assertNotRegex(out, r"<script(?![^>]*\bsrc=)[^>]*>")
        self.assertNotRegex(out, r"\sstyle\s*=")
        again = performance_server._inject_links(out.encode("utf-8"), "mobile.html", "9").decode("utf-8")
        self.assertEqual(again.count("/static/semantic.css"), 1)
        self.assertEqual(again.count("/static/semantic.js"), 1)


class StreamFormatTests(unittest.TestCase):
    def test_line_format_parse_roundtrip_and_unique_ids(self):
        rec = log_stream.format_record("trade_closed", {"symbol": "BTCUSDT", "pnl": 2.0}, ts=1735000000.123)
        self.assertEqual(rec["v"], 1)
        self.assertEqual(rec["meaning"], "profit")
        self.assertEqual(rec["level"], "info")
        self.assertRegex(rec["time"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
        line = log_stream.to_line(rec)
        self.assertEqual(line.count("\n"), 0)
        parsed = log_stream.parse_line(line)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["id"], rec["id"])
        self.assertEqual(parsed["data"], rec["data"])
        self.assertEqual(svc_stream.parse_line(line)["id"], rec["id"])
        self.assertEqual(svc_stream.parse_line(line)["meaning"], "profit")
        ids = {log_stream.format_record("watch_note", {"i": i}, ts=100.0 + i)["id"] for i in range(600)}
        self.assertEqual(len(ids), 600)
        self.assertEqual(log_stream.format_record("engine_error", {})["level"], "error")
        self.assertEqual(log_stream.format_record("engine_error", {})["meaning"], "error")
        self.assertEqual(log_stream.format_record("watch_quiet", {})["meaning"], "quiet")
        self.assertEqual(log_stream.format_record("proposal_vetoed", {})["meaning"], "veto")
        self.assertEqual(log_stream.format_record("whatever_new", {})["meaning"], "unknown")

    def test_parse_rejects_bad_input(self):
        good = log_stream.format_record("watch_note", {"a": 1}, ts=1000.0)
        bads = [
            "", "not json", "[]", "{}", "{\"id\":\"a\"}",
            json.dumps({**good, "id": ""}), json.dumps({**good, "id": "x" * 200}),
            json.dumps({**good, "ts": True}), json.dumps({**good, "ts": -1}),
            json.dumps({**good, "ts": "yesterday"}), json.dumps({**good, "kind": ""}),
            json.dumps({**good, "level": "evil"}), json.dumps({**good, "data": ["x"]}),
            json.dumps({**good, "v": 2}), json.dumps({**good, "source": 5}),
            json.dumps(good) + "\n" + json.dumps(good),
        ]
        for raw in bads:
            self.assertIsNone(log_stream.parse_line(raw), f"accepted bad line: {raw!r}")
            self.assertIsNone(svc_stream.parse_line(raw), f"sidecar accepted bad line: {raw!r}")
        # Unknown meaning is replaced by the fixed fallback, never kept.
        weird = json.loads(json.dumps(good))
        weird["meaning"] = "evil"
        parsed = svc_stream.parse_line(weird)
        self.assertIn(parsed["meaning"], semantic.SEMANTIC_KEYS)
        self.assertEqual(parsed["meaning"], "onduty")

    def test_forward_event_keeps_local_line_and_sends_stream(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stream_file = Path(tmp.name) / "stream.jsonl"
        captured = []
        analyst_forward.reset_for_tests()
        self.addCleanup(analyst_forward.reset_for_tests)
        with _clean_env(BLACKBIRD_LOG_STREAM_PATH=str(stream_file)):
            self.assertFalse(analyst_forward.forward_event("trade_closed", {"pnl": 1.0}))
            rows = log_stream.read_recent(limit=10, path=stream_file)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["meaning"], "profit")
        with _clean_env(BLACKBIRD_LOG_STREAM_PATH=str(stream_file),
                        BLACKBIRD_ANALYST_URL="http://127.0.0.1:1"), \
                mock.patch.object(analyst_forward, "_SENDER", lambda ev: captured.append(ev) or True):
            self.assertTrue(analyst_forward.forward_event("trade_opened", {"symbol": "BTCUSDT"}))
            self.assertTrue(analyst_forward.drain(2.0))
        self.assertEqual(len(captured), 1)
        ev = captured[0]
        self.assertEqual(ev["kind"], "trade_opened")
        self.assertIsInstance(ev["id"], str)
        self.assertRegex(ev["time"], r"Z$")
        parsed = log_stream.parse_line(ev["line"])
        self.assertEqual(parsed["id"], ev["id"])
        self.assertEqual(parsed["meaning"], "onduty")
        self.assertEqual(len(log_stream.read_recent(limit=10, path=stream_file)), 2)

    def test_forward_payload_includes_lines_only_when_built(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with _clean_env(BLACKBIRD_LOG_STREAM_PATH=str(Path(tmp.name) / "s.jsonl"),
                        BLACKBIRD_DASHBOARD_URL="http://127.0.0.1:1"), \
                mock.patch("urllib.request.urlopen") as m:
            self.assertTrue(analyst_forward.enabled())
            self.assertEqual(analyst_forward.url(), "http://127.0.0.1:1")
            resp = mock.MagicMock()
            resp.__enter__.return_value.status = 200
            m.return_value = resp
            ev = {"ts": 1.0, "kind": "watch_note", "data": {}, "line": "{}"}
            self.assertTrue(analyst_forward._post(ev))
            body = json.loads(m.call_args[0][0].data.decode("utf-8"))
            self.assertEqual(body["lines"], ["{}"])
            self.assertEqual(body["events"][0]["kind"], "watch_note")


class DataTreeRetentionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def _specs(self):
        return [
            ("trade_opened", {"symbol": "BTCUSDT", "side": "BUY", "entry": 100.0}),
            ("trade_closed", {"symbol": "BTCUSDT", "side": "BUY", "pnl": 2.5, "reason": "target"}),
            ("proposal_vetoed", {"symbol": "ETHUSDT"}),
            ("proposal_allowed", {"symbol": "BTCUSDT"}),
            ("watch_note", {"symbol": "BTCUSDT"}),
            ("watch_quiet", {}),
            ("advisor_call", {"model": "m"}),
            ("model_free_outcome", {"symbol": "BTCUSDT", "pnl": -1.0}),
            ("risk", {"equity": 1002.5, "drawdown_pct": 0.5, "drawdown_limit_pct": 10.0,
                      "daily_loss_pct": 0.0, "daily_limit_pct": 5.0, "halted": False}),
            ("onduty_state", {"lane": "gemini_onduty", "from": False, "to": True}),
        ]

    def test_dashboard_tree_built_from_stream_only(self):
        store = svc.Store(self.base / "data")
        recs = _lines(self._specs())
        self.assertEqual(store.append_stream([log_stream.to_line(r) for r in recs]), len(recs))
        dash = svc_dashboard.build_dashboard(store, limit=50, now=5000.0)
        self.assertTrue(dash["ok"])
        self.assertTrue(dash["available"])
        self.assertEqual(dash["source"], "stream_store")
        self.assertEqual(dash["summary"]["closed_trades"], 1)
        self.assertEqual(dash["summary"]["wins"], 1)
        self.assertEqual(dash["summary"]["realized_pnl"], 2.5)
        self.assertEqual(dash["summary"]["open_positions"], 0)
        self.assertEqual(dash["summary"]["vetoes"], 1)
        self.assertEqual(dash["summary"]["allows"], 1)
        self.assertEqual(dash["overall"]["meaning"], "profit")
        self.assertIn(dash["overall"]["meaning"], semantic.SEMANTIC_KEYS)
        self.assertEqual(dash["risk"]["level"], "risk-low")
        self.assertEqual(dash["risk"]["meaning"], "onduty")
        self.assertEqual(dash["risk"]["equity"], 1002.5)
        self.assertEqual(dash["trades"]["closed"][0]["meaning"], "profit")
        self.assertEqual(dash["onduty_change"]["data"]["lane"], "gemini_onduty")
        # Persistent data tree keeps every source → kind counter.
        tree = dash["tree"]
        self.assertEqual(tree["total"], len(recs))
        self.assertEqual(tree["sources"]["core"]["trade_closed"], 1)
        self.assertEqual(tree["sources"]["core"]["risk"], 1)
        self.assertEqual(tree["kinds"]["proposal_vetoed"], 1)
        self.assertEqual(dash["stream"]["stored"], len(recs))
        self.assertEqual(dash["log"][0]["meaning"], "onduty")
        for row in dash["log"]:
            self.assertIn(row["meaning"], semantic.SEMANTIC_KEYS)
            self.assertIn(row["level"], log_stream.LEVELS)
        self.assertEqual(dash["semantic_keys"], list(semantic.SEMANTIC_KEYS))

    def test_overall_priorities_and_empty_stream(self):
        store = svc.Store(self.base / "empty")
        empty = svc_dashboard.build_dashboard(store, now=100.0)
        self.assertFalse(empty["available"])
        self.assertEqual(empty["overall"]["meaning"], "quiet")
        self.assertEqual(empty["summary"]["realized_pnl"], None)
        self.assertEqual(empty["risk"]["level"], "risk-low")

        store2 = svc.Store(self.base / "halted")
        store2.append_stream([log_stream.to_line(r) for r in _lines([
            ("trade_closed", {"pnl": 5.0}),
            ("risk", {"equity": 10, "drawdown_pct": 9, "drawdown_limit_pct": 10, "halted": True}),
        ])])
        d2 = svc_dashboard.build_dashboard(store2, now=100.0)
        self.assertEqual(d2["overall"]["meaning"], "risk")
        self.assertEqual(d2["risk"]["level"], "risk-high")
        self.assertEqual(d2["risk"]["meaning"], "risk")

        store3 = svc.Store(self.base / "err")
        store3.append_stream([log_stream.to_line(r) for r in _lines([
            ("trade_closed", {"pnl": 5.0}), ("engine_error", {"error": "boom"}),
        ])])
        d3 = svc_dashboard.build_dashboard(store3, now=100.0)
        self.assertEqual(d3["overall"]["meaning"], "error")
        self.assertEqual(d3["summary"]["errors"], 1)

    def test_dedupe_and_bounded_retention_keep_tree(self):
        store = svc.Store(self.base / "retain")
        recs = _lines(self._specs())
        lines = [log_stream.to_line(r) for r in recs]
        self.assertEqual(store.append_stream(lines), len(recs))
        self.assertEqual(store.append_stream(lines), 0)  # duplicate ids rejected
        self.assertEqual(store.stream_count(), len(recs))

        with _clean_env(ANALYST_STREAM_KEEP="4"):
            store2 = svc.Store(self.base / "pruned")
            all_lines = []
            for i in range(8):
                rec = log_stream.format_record("watch_note", {"i": i}, ts=2000.0 + i)
                all_lines.append(log_stream.to_line(rec))
            self.assertEqual(store2.append_stream(all_lines), 8)
            # Retention keeps newest 4 lines, while the tree still counts all 8.
            self.assertEqual(store2.stream_count(), 4)
            self.assertEqual(store2.stream.tree()["total"], 8)
            self.assertEqual(store2.stream.tree()["kinds"]["watch_note"], 8)
            retained = store2.read_stream()
            self.assertEqual([r["data"]["i"] for r in retained], [4, 5, 6, 7])
            self.assertEqual(store2.append_stream(all_lines[-1:]), 0)
            dash = svc_dashboard.build_dashboard(store2, now=9000.0)
            self.assertEqual(dash["stream"]["stored"], 8)
            self.assertEqual(dash["stream"]["retained"], 4)
            self.assertEqual(dash["tree"]["total"], 8)
            self.assertEqual(dash["tree"]["kinds"]["watch_note"], 8)
            # A fresh Store on the same folder reloads the persistent tree.
            reopened = svc.Store(self.base / "pruned")
            self.assertEqual(reopened.stream.tree()["total"], 8)
            self.assertEqual(reopened.stream_count(), 4)

    def test_replay_stream_file_works_locally_without_server(self):
        stream_file = self.base / "replay.jsonl"
        recs = _lines(self._specs())
        stream_file.write_text("\n".join(log_stream.to_line(r) for r in recs) + "\nnot-json\n",
                               encoding="utf-8")
        store = svc.Store(self.base / "replayed")
        self.assertEqual(replay_stream_file(store, str(stream_file)), len(recs))
        self.assertEqual(replay_stream_file(store, str(stream_file)), 0)
        self.assertEqual(replay_stream_file(store, str(self.base / "missing.jsonl")), 0)
        dash = svc_dashboard.build_dashboard(store, now=100.0)
        self.assertTrue(dash["available"])
        self.assertEqual(dash["summary"]["closed_trades"], 1)


class SidecarHttpTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = svc.Store(Path(self._tmp.name))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.store))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def req(self, method, path, body=None, secret="top-secret", raw=None, ctype="application/json"):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        if secret is not None:
            headers["X-BlackBird-Secret"] = secret
        data = None
        if raw is not None:
            data = raw.encode("utf-8") if isinstance(raw, str) else raw
            headers["Content-Type"] = ctype
            headers["Content-Length"] = str(len(data))
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload = resp.read()
        hdrs = dict(resp.getheaders())
        status = resp.status
        conn.close()
        return status, payload, hdrs

    def jreq(self, method, path, body=None, secret="top-secret", raw=None, ctype="application/json"):
        status, payload, _hdrs = self.req(method, path, body=body, secret=secret, raw=raw, ctype=ctype)
        try:
            data = json.loads(payload.decode("utf-8")) if payload else {}
        except json.JSONDecodeError:
            data = {}
        return status, data

    def test_stream_ingest_dedupe_events_and_auth(self):
        recs = _lines([
            ("trade_opened", {"symbol": "BTCUSDT", "side": "BUY"}),
            ("trade_closed", {"symbol": "BTCUSDT", "pnl": 3.0}),
            ("proposal_vetoed", {"symbol": "ETHUSDT"}),
            ("engine_error", {"error": "boom"}),
        ])
        lines = [log_stream.to_line(r) for r in recs]
        with _clean_env(ANALYST_SECRET="top-secret"):
            self.assertEqual(self.jreq("POST", "/api/log/ingest", {"lines": lines}, secret="wrong")[0], 401)
            status, body = self.jreq("POST", "/api/log/ingest", {"lines": lines})
            self.assertEqual((status, body["accepted"]), (200, 4))
            self.assertEqual(body["stored"], 4)
            self.assertEqual(body["tree"]["total"], 4)
            status, body = self.jreq("POST", "/api/log/ingest", {"lines": lines})
            self.assertEqual((status, body["accepted"]), (200, 0))

            extra = log_stream.format_record("watch_note", {"n": 1}, ts=1500.0)
            raw = log_stream.to_line(extra) + "\n"
            status, body = self.jreq("POST", "/api/log/ingest", raw=raw,
                                     ctype="application/x-ndjson")
            self.assertEqual((status, body["accepted"], body["stored"]), (200, 1, 5))
            status, body = self.jreq("POST", "/api/log/ingest", {"lines": ["not json"]})
            self.assertEqual((status, body["accepted"]), (200, 0))
            status, body = self.jreq("POST", "/api/log/ingest", raw="garbage", ctype="text/plain")
            self.assertEqual((status, body["accepted"]), (200, 0))
            status, body = self.jreq("POST", "/api/log/ingest", raw="", ctype="text/plain")
            self.assertEqual((status, body["accepted"]), (200, 0))

            # Existing /api/events endpoint also accepts the stream lines.
            rec2 = log_stream.format_record("share", {"a": 1}, ts=1600.0)
            status, body = self.jreq("POST", "/api/events", {
                "events": [{"ts": 1600.0, "kind": "advisor_call", "data": {"model": "m"}}],
                "lines": [log_stream.to_line(rec2)],
            })
            self.assertEqual((status, body["accepted"], body["lines_accepted"]), (200, 1, 1))
            self.assertEqual(body["stream_stored"], 6)

            status, body = self.jreq("GET", "/api/log/recent?limit=2")
            self.assertEqual(status, 200)
            self.assertEqual(len(body["lines"]), 2)
            self.assertEqual(body["count"], 6)
            status, tree = self.jreq("GET", "/api/log/tree")
            self.assertEqual((status, tree["tree"]["total"]), (200, 6))

    def test_dashboard_serving_public_flag_and_analyst_meaning(self):
        recs = _lines([
            ("trade_opened", {"symbol": "BTCUSDT", "side": "BUY"}),
            ("trade_closed", {"symbol": "BTCUSDT", "pnl": 4.0}),
            ("proposal_vetoed", {"symbol": "ETHUSDT"}),
            ("advisor_call", {"model": "m"}),
            ("risk", {"equity": 1004.0, "drawdown_pct": 0.2, "drawdown_limit_pct": 10.0, "halted": False}),
        ])
        lines = [log_stream.to_line(r) for r in recs]
        with _clean_env(ANALYST_SECRET="top-secret",
                        ANALYST_LLM_URL="", ANALYST_LLM_KEY="",
                        ANALYST_CF_ACCOUNT_ID="", ANALYST_CF_API_TOKEN="",
                        CLOUDFLARE_API_TOKEN=""):
            self.assertEqual(self.jreq("POST", "/api/log/ingest", {"lines": lines})[0], 200)
            self.assertEqual(self.jreq("GET", "/api/dashboard", secret=None)[0], 401)
            status, dash = self.jreq("GET", "/api/dashboard")
            self.assertEqual(status, 200)
            self.assertTrue(dash["available"])
            self.assertEqual(dash["overall"]["meaning"], "profit")
            self.assertEqual(dash["summary"]["closed_trades"], 1)
            self.assertEqual(dash["ai"]["advisor"]["calls"], 1)
            self.assertEqual(dash["ai"]["gemini"]["veto_veto"], 1)
            self.assertEqual(dash["risk"]["meaning"], "onduty")
            self.assertEqual(dash["tree"]["total"], 5)

            with mock.patch.dict(os.environ, {"ANALYST_DASHBOARD_PUBLIC": "1"}, clear=False):
                status, dash_pub = self.jreq("GET", "/api/dashboard", secret=None)
                self.assertEqual((status, dash_pub["overall"]["meaning"]), (200, "profit"))
                # Mutating routes still require the secret.
                self.assertEqual(self.jreq("POST", "/api/log/ingest", {"lines": []}, secret=None)[0], 401)

            status, run = self.jreq("POST", "/api/analyst/run", {})
            self.assertEqual(status, 200)
            self.assertIn(run["interpretation"]["meaning"], semantic.SEMANTIC_KEYS)
            status, adash = self.jreq("GET", "/api/analyst/dashboard")
            self.assertEqual(status, 200)
            self.assertIn(adash["interpretations"][0]["meaning"], semantic.SEMANTIC_KEYS)
            status, dash2 = self.jreq("GET", "/api/dashboard")
            self.assertEqual(dash2["interpretations"][0]["meaning"], "profit")

    def test_dashboard_page_static_assets_and_csp(self):
        with _clean_env(ANALYST_SECRET="top-secret"):
            for path in ("/", "/dashboard", "/logs"):
                status, payload, hdrs = self.req("GET", path, secret=None)
                self.assertEqual(status, 200, path)
                html = payload.decode("utf-8")
                self.assertIn("script-src 'self'", hdrs.get("Content-Security-Policy", ""))
                self.assertIn("style-src 'self'", hdrs.get("Content-Security-Policy", ""))
                self.assertIn('href="/static/semantic.css"', html)
                self.assertIn('src="/static/semantic.js"', html)
                self.assertIn('src="/static/dashboard.js"', html)
                self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)[^>]*>")
                self.assertNotRegex(html, r"\sstyle\s*=")
                self.assertNotIn("http://", html)
                self.assertNotIn("https://", html)
            status, js, hdrs = self.req("GET", "/static/semantic.js", secret=None)
            self.assertEqual(status, 200)
            self.assertIn("javascript", hdrs.get("Content-Type", ""))
            self.assertIn(b"BBSemantic", js)
            status, css, _ = self.req("GET", "/static/semantic.css", secret=None)
            self.assertEqual((status, b".sem-good" in css), (200, True))
            status, side_js, _ = self.req("GET", "/static/dashboard.js", secret=None)
            self.assertEqual((status, b"/api/dashboard" in side_js), (200, True))
            for bad in ("/static/../app.py", "/static/%2e%2e/app.py", "/static/nope.js", "/api/nope"):
                status, _payload, _ = self.req("GET", bad, secret=None)
                self.assertEqual(status, 404, bad)


class FallbackTests(unittest.TestCase):
    def test_empty_second_server_url_keeps_old_behavior(self):
        with _clean_env():
            self.assertEqual(log_stream.remote_url(), "")
            self.assertEqual(log_stream.dashboard_mode(), "local")
            self.assertFalse(analyst_forward.enabled())
            data = analyst_client.fetch_dashboard()
            self.assertTrue(data["ok"])
            self.assertFalse(data["available"])
            self.assertEqual(data["interpretations"], [])
            self.assertIsNone(data["layout"])
            self.assertTrue(data["reason_fa"])

    def test_second_server_url_or_log_only_switches_to_light_logs(self):
        with _clean_env(BLACKBIRD_DASHBOARD_URL="http://10.0.0.5:8099/"):
            self.assertEqual(log_stream.remote_url(), "http://10.0.0.5:8099")
            self.assertEqual(log_stream.dashboard_mode(), "log_only")
            self.assertEqual(analyst_forward.url(), "http://10.0.0.5:8099")
            self.assertTrue(analyst_forward.enabled())
        with _clean_env(BLACKBIRD_LOG_ONLY="1"):
            self.assertEqual(log_stream.remote_url(), "")
            self.assertEqual(log_stream.dashboard_mode(), "log_only")
        with _clean_env(BLACKBIRD_ANALYST_URL="http://10.0.0.5:8099"):
            # Old proxy-only setup still has the old local dashboard.
            self.assertEqual(log_stream.dashboard_mode(), "local")
            self.assertTrue(analyst_forward.enabled())

    def test_local_stream_overall_and_tree_helpers(self):
        lines = _lines([
            ("trade_closed", {"pnl": 1.5}),
            ("risk", {"equity": 1001.5, "halted": False}),
        ])
        overall = performance_server._overall_for_lines(lines)
        self.assertEqual(overall["key"], "profit")
        self.assertEqual(set(overall.keys()), {"key", "cls", "tone", "glyph", "symbol", "label_fa"})
        tree = performance_server._tree_for_lines(lines)
        self.assertEqual(tree["total"], 2)
        self.assertEqual(tree["sources"]["core"]["trade_closed"], 1)
        self.assertEqual(tree["kinds"]["risk"], 1)
        self.assertEqual(performance_server._overall_for_lines([])["key"], "quiet")
        err = performance_server._overall_for_lines(_lines([("engine_error", {})]))
        self.assertEqual(err["key"], "error")
        # Missing local stream file is an empty list, never an error.
        with tempfile.TemporaryDirectory() as tmp:
            with _clean_env(BLACKBIRD_LOG_STREAM_PATH=str(Path(tmp) / "none.jsonl")):
                self.assertEqual(log_stream.read_recent(), [])
                self.assertEqual(log_stream.read_lines(), [])
                self.assertTrue(log_stream.append_line(log_stream.format_record("watch_note", {})))
                self.assertEqual(len(log_stream.read_recent()), 1)


if __name__ == "__main__":
    unittest.main()
