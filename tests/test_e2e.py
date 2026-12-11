"""تست‌های end-to-end برای BlackBird — از سیگنال تا اجرا و نوتیفیکیشن."""

from __future__ import annotations

import io
import json
import unittest


class FakeHTTPRequest:
    """شبیه‌سازی درخواست HTTP برای تست endpointها."""

    def __init__(self, method: str, path: str, body: dict | None = None,
                 headers: dict | None = None):
        self.method = method
        self.path = path
        self._body = json.dumps(body or {}).encode("utf-8")
        self.headers = headers or {}
        self.headers["Content-Length"] = str(len(self._body))
        self.rfile = io.BytesIO(self._body)


def call_endpoint(method: str, path: str, body: dict | None = None,
                  auth: str | None = "admin") -> dict:
    """فراخوانی یک endpoint سرور بدون نیاز به شبکه.

    از نسخهٔ ۳.۱، APIها پیش‌فرض-بسته‌اند؛ تست‌ها با یک جلسهٔ سازمانی
    (admin یا user) فراخوانی می‌کنند و مسیرهای عمومی را با auth=None می‌سنجند.
    """
    from blackbird import server

    req = FakeHTTPRequest(method, path, body)
    headers = {
        "User-Agent": "blackbird-test",
        "Origin": "http://testserver",
        "Host": "testserver",
        "Content-Length": req.headers.get("Content-Length", "0"),
    }
    if auth:
        role = "admin" if auth == "admin" else "user"
        sess = server.ACCESS.create_session(
            f"{role}-e2e@org.local", "E2E", "", f"sub-{role}", role
        )
        headers["Cookie"] = f"bb_session={sess.token}"
    handler = server.Handler.__new__(server.Handler)
    handler.command = method
    handler.path = path
    handler.rfile = req.rfile
    handler.headers = headers
    handler.wfile = io.BytesIO()
    handler.client_address = ("127.0.0.1", 0)

    captured = {}

    def _json(obj, code=200, extra=None):
        captured["code"] = code
        captured["body"] = obj
        captured["headers"] = extra or {}

    def _html(*args, **kwargs):
        captured["code"] = kwargs.get("code", 200)
        captured["body"] = args[0] if args else None
        captured["headers"] = {}

    handler._json = _json
    handler._html = _html

    if method == "GET":
        handler.do_GET()
    else:
        handler.do_POST()
    return captured


class TestCoreEndToEnd(unittest.TestCase):
    """اتصال سه هسته به سرور و تست گام به گام."""

    def test_core_snapshot_endpoint(self):
        captured = call_endpoint("GET", "/api/cores/snapshot")
        self.assertEqual(captured["code"], 200)
        body = captured["body"]
        self.assertIn("alpha", body)
        self.assertIn("beta", body)
        self.assertIn("gamma", body)
        self.assertIn("load", body)
        self.assertEqual(body["alpha"]["name"], "alpha")
        self.assertEqual(body["beta"]["name"], "beta")
        self.assertEqual(body["gamma"]["name"], "gamma")

    def test_core_step_endpoint(self):
        captured = call_endpoint("POST", "/api/cores/step", {"core": "alpha"})
        self.assertEqual(captured["code"], 200)
        body = captured["body"]
        self.assertTrue(body["ok"])
        self.assertEqual(body["core"], "alpha")

    def test_core_step_unknown_core(self):
        captured = call_endpoint("POST", "/api/cores/step", {"core": "delta"})
        self.assertEqual(captured["code"], 400)

    def test_core_control_heartbeat(self):
        captured = call_endpoint("POST", "/api/cores/control",
                                 {"core": "beta", "action": "heartbeat"})
        self.assertEqual(captured["code"], 200)
        self.assertTrue(captured["body"]["ok"])

    def test_cores_all_three_step(self):
        for core in ("alpha", "beta", "gamma"):
            captured = call_endpoint("POST", "/api/cores/step", {"core": core})
            self.assertEqual(captured["code"], 200, f"Core {core} failed")
            self.assertTrue(captured["body"]["ok"], f"Core {core} not ok")


class TestMinistryEndToEnd(unittest.TestCase):
    """تست جریان وزارت: ثبت آپدیت → رأی‌گیری → اجرا در Paper mode."""

    def test_ministry_submit_and_vote(self):
        captured = call_endpoint("POST", "/api/ministry/submit",
                                 {"id": "e2e-upd-1", "title": "تست آپدیت"})
        self.assertEqual(captured["code"], 200)
        for sid, approve in (("src-1", True), ("src-2", True), ("src-3", False)):
            captured = call_endpoint("POST", "/api/ministry/vote",
                                     {"id": "e2e-upd-1", "source_id": sid,
                                      "approve": approve, "reason": "نظر ناظر"})
            self.assertEqual(captured["code"], 200)
        snap = call_endpoint("GET", "/api/ministry/snapshot")
        self.assertEqual(snap["code"], 200)
        # اجماع ۲/۳ = ۶۶.۶٪ < ۷۵٪ → تایید نشد

    def test_ministry_full_consensus(self):
        captured = call_endpoint("POST", "/api/ministry/submit",
                                 {"id": "e2e-upd-2", "title": "تست اجماع کامل"})
        self.assertEqual(captured["code"], 200)
        for sid in ("src-1", "src-2", "src-3"):
            captured = call_endpoint("POST", "/api/ministry/vote",
                                     {"id": "e2e-upd-2", "source_id": sid,
                                      "approve": True, "reason": "مفید است"})
            self.assertEqual(captured["code"], 200)
        snap = call_endpoint("GET", "/api/ministry/snapshot")
        self.assertEqual(snap["code"], 200)


class TestResourcesEndToEnd(unittest.TestCase):
    """تست مدیریت منابع سازمانی و مدل‌های AI رایگان."""

    def test_task_planner_classification(self):
        from blackbird.resources import TaskPlanner
        planner = TaskPlanner()
        spec = planner.plan("تحلیل بازار بیتکوین و پیش‌بینی قیمت")
        self.assertEqual(spec.domain.value, "market")
        self.assertIn("پیش‌بینی", spec.text)

        spec2 = planner.plan("سلام، وضعیت سیستم چطور است؟")
        self.assertEqual(spec2.domain.value, "general")

    def test_model_selector_free_models(self):
        from blackbird.resources import ModelSelector
        selector = ModelSelector()
        pick = selector.select(["reasoning", "analysis"], min_context=4096)
        if pick is not None:
            self.assertEqual(pick.model.cost_per_1k_tokens_usd, 0.0)

    def test_cost_calculator_under_budget(self):
        from blackbird.resources import CostCalculator
        calc = CostCalculator(monthly_free_budget_usd=10.0)
        est = calc.estimate(model_cost_per_1k=0.0, tokens_in=1000, tokens_out=500)
        self.assertTrue(est.within_free_tier)
        self.assertEqual(est.cost_usd, 0.0)

    def test_ai_manager_handle(self):
        from blackbird.resources import AIManager
        ai = AIManager()
        result = ai.handle("تحلیل بازار بیتکوین")
        self.assertIsInstance(result.used_ai, bool)
        self.assertIsInstance(result.model_name, str)
        self.assertGreaterEqual(result.cost_usd, 0.0)

    def test_ai_manager_general_no_ai(self):
        from blackbird.resources import AIManager
        ai = AIManager()
        result = ai.handle("سلام، حالتون چطوره؟")
        self.assertFalse(result.used_ai)
        self.assertEqual(result.cost_usd, 0.0)


class TestLifecycleEndToEnd(unittest.TestCase):
    """تست چرخه کامل حیات: سیگنال → تصمیم → اجرا → ثبت."""

    def test_full_cycle_via_server(self):
        captured = call_endpoint("POST", "/api/cycle")
        self.assertEqual(captured["code"], 200)
        body = captured["body"]
        self.assertIn("account", body)
        self.assertIn("market", body)
        self.assertIn("risk", body)
        self.assertIn("equity", body["account"])

    def test_public_status_has_no_financials(self):
        captured = call_endpoint("GET", "/api/public/status", auth=None)
        self.assertEqual(captured["code"], 200)
        body = captured["body"]
        self.assertEqual(body["status"], "ok")
        self.assertNotIn("equity", body)
        self.assertNotIn("account", body)

    def test_data_endpoints_require_session(self):
        for path in ("/api/snapshot", "/api/overview", "/api/strategies",
                     "/api/security/status", "/api/vars/list"):
            captured = call_endpoint("GET", path, auth=None)
            self.assertEqual(captured["code"], 401, path)

    def test_health_endpoints(self):
        for path in ("/health", "/healthz", "/readyz"):
            captured = call_endpoint("GET", path)
            self.assertEqual(captured["code"], 200)
            self.assertEqual(captured["body"]["status"], "ok")


class TestSecurityEndToEnd(unittest.TestCase):
    """تست لایه امنیتی: سپر، تشخیص نفوذ، رمزنگاری."""

    def test_security_status(self):
        captured = call_endpoint("GET", "/api/security/status")
        self.assertEqual(captured["code"], 200)
        self.assertIn("status", captured["body"])

    def test_security_health(self):
        captured = call_endpoint("GET", "/api/security/health")
        self.assertEqual(captured["code"], 200)


class TestNotifyEndToEnd(unittest.TestCase):
    """تست نوتیفیکیشن: تلگرام + ایمیل."""

    def test_notify_status(self):
        captured = call_endpoint("GET", "/api/notify/status")
        self.assertEqual(captured["code"], 200)

    def test_email_test(self):
        captured = call_endpoint("POST", "/api/email/test")
        self.assertEqual(captured["code"], 200)
        self.assertIn("ok", captured["body"])


class TestMediaEndToEnd(unittest.TestCase):
    """تست رسانه و خبر."""

    def test_media_snapshot(self):
        captured = call_endpoint("GET", "/api/media/snapshot")
        self.assertEqual(captured["code"], 200)

    def test_media_pulse(self):
        captured = call_endpoint("GET", "/api/media/pulse")
        self.assertEqual(captured["code"], 200)


class TestMonitorEndToEnd(unittest.TestCase):
    """تست پایش بار هسته‌ها و منابع خارجی."""

    def test_monitor_snapshot(self):
        captured = call_endpoint("GET", "/api/monitor/snapshot")
        self.assertEqual(captured["code"], 200)
        body = captured["body"]
        self.assertIn("cores", body)
        self.assertIn("underutilized", body)

    def test_monitor_poll_sources(self):
        captured = call_endpoint("GET", "/api/monitor/poll-sources")
        self.assertEqual(captured["code"], 200)
        self.assertIn("ideas", captured["body"])

    def test_monitor_cost_benefit(self):
        captured = call_endpoint("GET", "/api/monitor/cost-benefit")
        self.assertEqual(captured["code"], 200)


class TestConfigEndToEnd(unittest.TestCase):
    """تست تنظیمات سرور (پورت، هاست، حالت)."""

    def test_config_public(self):
        captured = call_endpoint("GET", "/api/config/public")
        self.assertEqual(captured["code"], 200)
        body = captured["body"]
        self.assertIn("port", body)
        self.assertIn("host", body)
        self.assertIn("mode", body)
        self.assertEqual(body["mode"], "paper")


if __name__ == "__main__":
    unittest.main()