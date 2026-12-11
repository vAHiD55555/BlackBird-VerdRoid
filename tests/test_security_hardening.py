"""تست‌های سخت‌سازی — احراز هویت واقعی، default-deny و مسیر ایستا.

کلید RSA از بردار آزمون RFC 7515 ضمیمه A.2 است تا تست بدون وابستگی خارجی
و بدون تولید کلید اجرا شود.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest import mock

from blackbird.security.access import AccessControl, Role
from blackbird.security.google_auth import (
    GoogleAuth,
    GoogleAuthResult,
    GoogleUser,
    _rsa_pkcs1_v15_sha256_verify,
)

N_B64 = (
    "ofgWCuLjybRlzo0tZWJjNiuSfb4p4fAkd_wWJcyQoTbji9k0l8W26mPddxHmfHQp-Vaw-4qPCJrcS2mJPME"
    "zP1Pt0Bm4d4QlL-yRT-SFd2lZS-pCgNMsD1W_YpRPEwOWvG6b32690r2jZ47soMZo9wGzjb_7OMg0LOL-bSf"
    "63kpaSHSXndS5z5rexMdbBYUsLA9e-KXBdQOS-UTo7WTBEMa2R2CapHg665xsmtdVMTBQY4uDZlxvb3qCo"
    "5ZwKh9kG4LT6_I5IhlJH7aGhyxXFvUK-DWNmoudF8NAco9_h9iaGNj8q2ethFkMLs91kzk2PAcDTW9gb5"
    "4h4FRWyuXpoQ"
)
E_B64 = "AQAB"
D_B64 = (
    "Eq5xpGnNCivDflJsRQBXHx1hdR1k6Ulwe2JZD50LpXyWPEAeP88vLNO97IjlA7_GQ5sLKMgvfTeXZx9SE-"
    "7YwVol2NXOoAJe46sui395IW_GO-pWJ1O0BkTGoVEn2bKVRUCgu-GjBVaYLU6f3l9kJfFNS3E0QbVdxzu"
    "bSu3Mkqzjkn439X0M_V51gfpRLI9JYanrC4D4qAdGcopV_0ZHHzQlBjudU2QvXt4ehNYTCBr6XCLQUShb1"
    "juUO1ZdiYoFaFQT5Tw8bGUl_x_jTj3ccPDVZFD9pIuhLhBOneufuBiB4cS98l2SR_RQyGWSeWjnczT0QU9"
    "1p1DhOVRuOopznQ"
)
_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


def _b64d(seg: str) -> bytes:
    return base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4))


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


N = int.from_bytes(_b64d(N_B64), "big")
D = int.from_bytes(_b64d(D_B64), "big")
E = 65537


def sign(payload: dict, header: dict | None = None) -> str:
    h = _b64e(json.dumps(header or {"alg": "RS256", "kid": "k1", "typ": "JWT"},
                         separators=(",", ":")).encode())
    p = _b64e(json.dumps(payload, separators=(",", ":")).encode())
    message = f"{h}.{p}".encode()
    k = (N.bit_length() + 7) // 8
    digest_info = _DIGEST_INFO + hashlib.sha256(message).digest()
    encoded = b"\x00\x01" + b"\xff" * (k - len(digest_info) - 3) + b"\x00" + digest_info
    signature = pow(int.from_bytes(encoded, "big"), D, N).to_bytes(k, "big")
    return f"{h}.{p}.{_b64e(signature)}"


def claims(**overrides) -> dict:
    now = int(time.time())
    base = {
        "iss": "https://accounts.google.com",
        "aud": "test-client",
        "azp": "test-client",
        "iat": now,
        "exp": now + 600,
        "email": "owner@blackbird.ir",
        "email_verified": True,
        "name": "Owner",
        "sub": "1234567890",
        "hd": "blackbird.ir",
    }
    base.update(overrides)
    return base


class FakeJwksAuth(GoogleAuth):
    def _fetch_jwks(self) -> dict:
        return {"keys": [{"kid": "k1", "kty": "RSA", "n": N_B64, "e": E_B64}]}


class TestRsaVerification(unittest.TestCase):
    def test_valid_signature(self):
        message = b"blackbird"
        k = (N.bit_length() + 7) // 8
        digest_info = _DIGEST_INFO + hashlib.sha256(message).digest()
        encoded = b"\x00\x01" + b"\xff" * (k - len(digest_info) - 3) + b"\x00" + digest_info
        signature = pow(int.from_bytes(encoded, "big"), D, N).to_bytes(k, "big")
        self.assertTrue(_rsa_pkcs1_v15_sha256_verify(N, E, signature, message))

    def test_tampered_message_fails(self):
        message = b"blackbird"
        k = (N.bit_length() + 7) // 8
        digest_info = _DIGEST_INFO + hashlib.sha256(message).digest()
        encoded = b"\x00\x01" + b"\xff" * (k - len(digest_info) - 3) + b"\x00" + digest_info
        signature = pow(int.from_bytes(encoded, "big"), D, N).to_bytes(k, "big")
        self.assertFalse(_rsa_pkcs1_v15_sha256_verify(N, E, signature, b"blackbird2"))


class TestGoogleToken(unittest.TestCase):
    def setUp(self):
        self.auth = FakeJwksAuth(client_id="test-client")

    def test_accepts_valid_token(self):
        result = self.auth.verify_token(sign(claims()))
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.user.email, "owner@blackbird.ir")
        self.assertTrue(result.user.verified_email)

    def test_rejects_tampered_payload(self):
        token = sign(claims())
        h, _p, s = token.split(".")
        forged_payload = _b64e(json.dumps(claims(email="attacker@evil.com"),
                                          separators=(",", ":")).encode())
        self.assertFalse(self.auth.verify_token(f"{h}.{forged_payload}.{s}").ok)

    def test_rejects_none_algorithm(self):
        token = sign(claims(), header={"alg": "none", "kid": "k1"})
        self.assertFalse(self.auth.verify_token(token).ok)

    def test_rejects_wrong_audience(self):
        self.assertFalse(self.auth.verify_token(sign(claims(aud="other-client"))).ok)

    def test_rejects_wrong_issuer(self):
        self.assertFalse(self.auth.verify_token(sign(claims(iss="https://evil.example"))).ok)

    def test_rejects_expired(self):
        self.assertFalse(self.auth.verify_token(sign(claims(exp=int(time.time()) - 3600))).ok)

    def test_rejects_unverified_email(self):
        self.assertFalse(self.auth.verify_token(sign(claims(email_verified=False))).ok)

    def test_rejects_unknown_key(self):
        token = sign(claims(), header={"alg": "RS256", "kid": "unknown"})
        self.assertFalse(self.auth.verify_token(token).ok)

    def test_disabled_without_client_id(self):
        self.assertFalse(GoogleAuth(client_id="").verify_token(sign(claims())).ok)


class TestMembership(unittest.TestCase):
    def setUp(self):
        env = {
            "GOOGLE_CLIENT_ID": "test-client",
            "GOOGLE_ALLOWED_DOMAINS": "blackbird.ir",
            "GOOGLE_AUTHORIZED_EMAILS": "boss@other.com:admin,ops@blackbird.ir:employer",
            "BLACKBIRD_OWNER_EMAIL": "",
        }
        self.patcher = mock.patch.dict(os.environ, env, clear=False)
        self.patcher.start()
        self.access = AccessControl()

    def tearDown(self):
        self.patcher.stop()

    def test_email_role_wins(self):
        self.assertEqual(self.access.role_for("boss@other.com"), Role.ADMIN)
        self.assertEqual(self.access.role_for("ops@blackbird.ir"), Role.EMPLOYER)

    def test_domain_grants_user(self):
        self.assertEqual(self.access.role_for("anyone@blackbird.ir"), Role.USER)

    def test_outsider_is_none(self):
        self.assertIsNone(self.access.role_for("random@gmail.com"))

    def test_valid_google_outsider_gets_no_session(self):
        user = GoogleUser(email="random@gmail.com", sub="9", verified_email=True)
        self.access.google.verify_token = lambda token: GoogleAuthResult(ok=True, user=user)
        result, role = self.access.authenticate_google("fake", "1.2.3.4", "ua")
        self.assertTrue(result.ok)
        self.assertIsNone(role)
        self.assertEqual(len(self.access.sessions), 0)

    def test_member_gets_session(self):
        user = GoogleUser(email="anyone@blackbird.ir", sub="10", verified_email=True)
        self.access.google.verify_token = lambda token: GoogleAuthResult(ok=True, user=user)
        result, role = self.access.authenticate_google("fake", "1.2.3.4", "ua")
        self.assertEqual(role, Role.USER)
        session = self.access.create_session(user.email, "A", "", user.sub, role)
        self.assertTrue(self.access.get_session(session.token))


class TestDefaultDeny(unittest.TestCase):
    def setUp(self):
        self.patcher = mock.patch.dict(os.environ, {
            "GOOGLE_CLIENT_ID": "",
            "GOOGLE_ALLOWED_DOMAINS": "",
            "GOOGLE_AUTHORIZED_EMAILS": "",
        }, clear=False)
        self.patcher.start()
        self.access = AccessControl()
        self.headers = {"User-Agent": "unit-test"}

    def tearDown(self):
        self.patcher.stop()

    def test_unknown_api_is_denied(self):
        for path in ("/api/snapshot", "/api/overview", "/api/whatever",
                     "/api/vars", "/ops/status"):
            decision = self.access.decide("1.2.3.4", self.headers, path)
            self.assertFalse(decision.allowed, path)
            self.assertIn(decision.status_code, (401, 403))

    def test_public_paths_allowed(self):
        for path in ("/health", "/healthz", "/api/public/status", "/api/session", "/demo"):
            self.assertTrue(self.access.decide("1.2.3.4", self.headers, path).allowed, path)

    def test_member_cannot_use_admin_route(self):
        session = self.access.create_session("u@x.com", "U", "", "s", Role.USER)
        decision = self.access.decide("1.2.3.4", self.headers, "/api/control",
                                      token=session.token)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.status_code, 403)

    def test_admin_allowed(self):
        session = self.access.create_session("a@x.com", "A", "", "s", Role.ADMIN)
        decision = self.access.decide("1.2.3.4", self.headers, "/api/control",
                                      token=session.token)
        self.assertTrue(decision.allowed)

    def test_expired_session_rejected(self):
        session = self.access.create_session("u@x.com", "U", "", "s", Role.USER)
        session.last_access = time.time() - 40_000
        decision = self.access.decide("1.2.3.4", self.headers, "/api/snapshot",
                                      token=session.token)
        self.assertFalse(decision.allowed)


class TestHttpSurface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from blackbird import server
        cls.server = server
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)

    def request(self, method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = dict(headers or {})
        conn.request(method, path, body=body, headers=hdrs)
        response = conn.getresponse()
        data = response.read()
        result = (response.status, dict(response.getheaders()), data)
        conn.close()
        return result

    def session_cookie(self, role="admin"):
        session = self.server.ACCESS.create_session(
            f"{role}@blackbird.ir", "Test", "", f"sub-{role}", role
        )
        return {"Cookie": f"bb_session={session.token}"}

    def session_user(self, role="user"):
        return self.server.ACCESS.create_session(
            f"{role}@blackbird.ir", "Test", "", f"sub-{role}", role
        )

    def test_health_is_public(self):
        status, headers, _ = self.request("GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")

    def test_dashboard_redirects_anonymous(self):
        status, headers, _ = self.request("GET", "/dashboard")
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("Location"), "/")

    def test_guide_redirects_anonymous(self):
        status, _, _ = self.request("GET", "/guide")
        self.assertEqual(status, 302)

    def test_root_serves_galaxy_demo(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"galaxy.js", body)
        self.assertIn("Content-Security-Policy", headers)
        self.assertNotIn("accounts.google.com/gsi/client", headers.get(
            "Access-Control-Allow-Origin", ""))

    def test_no_wildcard_cors(self):
        _, headers, _ = self.request("GET", "/api/session")
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_static_is_served(self):
        status, headers, body = self.request("GET", "/static/app.css")
        self.assertEqual(status, 200)
        self.assertIn(b"--blue", body)
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")

    def test_static_revalidates_immediately(self):
        """CSS/JS نباید ۵ دقیقه در کش بماند؛ باید فوراً بازاعتبارسنجی شود."""
        status, headers, _ = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-cache")
        etag = headers.get("ETag")
        self.assertTrue(etag)
        status2, _, body2 = self.request("GET", "/static/app.js",
                                         headers={"If-None-Match": etag})
        self.assertEqual(status2, 304)
        self.assertEqual(body2, b"")

    def test_pages_version_asset_urls(self):
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        version = self.server.ASSET_VERSION.encode("ascii")
        self.assertIn(b"/static/app.css?v=" + version, body)
        self.assertIn(b"/static/galaxy.js?v=" + version, body)
        self.assertNotIn(b"__ASSET_VERSION__", body)

    def test_overview_clock_is_shared(self):
        """داشبورد و راهنما باید همان زمان تولید داده را نشان دهند.

        زمان ثابت می‌شود تا تست به مرز بازهٔ کش نخورد.
        """
        from blackbird import server as srv
        with mock.patch.object(srv.time, "time", return_value=1_800_000_000.0):
            srv.STATE["data_slot"] = -1
            first = srv.build_overview(self.session_user())
            second = srv.build_overview(self.session_user())
        self.assertEqual(first["generated_at"], second["generated_at"])
        self.assertEqual(first["market"]["price"], second["market"]["price"])

    def test_frame_ancestors_override_for_preview(self):
        """پیش‌فرض DENY است؛ با تنظیم صریح، iframe مجاز می‌شود."""
        import os
        previous = os.environ.get("BLACKBIRD_FRAME_ANCESTORS")
        os.environ["BLACKBIRD_FRAME_ANCESTORS"] = "https://panel.example.com"
        try:
            status, headers, _ = self.request("GET", "/")
            self.assertEqual(status, 200)
            self.assertNotIn("X-Frame-Options", headers)
            csp = headers.get("Content-Security-Policy", "")
            self.assertIn("frame-ancestors https://panel.example.com", csp)
            self.assertNotIn("frame-ancestors 'none'", csp)
            # مبدأ نامعتبر نباید به هدر راه یابد
            os.environ["BLACKBIRD_FRAME_ANCESTORS"] = "https://ok.example.com;evil"
            _, headers2, _ = self.request("GET", "/")
            self.assertEqual(headers2.get("Content-Security-Policy").count("frame-ancestors"), 1)
            self.assertNotIn(";evil", headers2.get("Content-Security-Policy", ""))
            # `*` هرگز پذیرفته نمی‌شود؛ پس fallback به DENY است
            os.environ["BLACKBIRD_FRAME_ANCESTORS"] = "*"
            _, headers3, _ = self.request("GET", "/")
            self.assertEqual(headers3.get("X-Frame-Options"), "DENY")
            self.assertIn("frame-ancestors 'none'",
                          headers3.get("Content-Security-Policy", ""))
        finally:
            if previous is None:
                os.environ.pop("BLACKBIRD_FRAME_ANCESTORS", None)
            else:
                os.environ["BLACKBIRD_FRAME_ANCESTORS"] = previous

    def test_static_traversal_blocked(self):
        """هیچ تلاش پیمایش مسیر نباید محتوای فایل را برگرداند.

        IDS ممکن است IP را موقتاً قرنطینه کند؛ برای اینکه تست‌های بعدی همین
        میزبان آسیب نگیرند، صف قرنطینه در پایان پاک می‌شود.
        """
        try:
            for path in ("/static/../config.json", "/static/blackbird/server.py"):
                status, _, body = self.request("GET", path)
                self.assertNotEqual(status, 200, path)
                self.assertNotIn(b"api_key", body)
                self.assertNotIn(b"LiveConfig", body)
        finally:
            self.server.ACCESS.ids._quarantine.clear()

    def test_overview_requires_auth(self):
        status, _, _ = self.request("GET", "/api/overview")
        self.assertEqual(status, 401)

    def test_login_requires_body(self):
        status, _, _ = self.request("POST", "/api/auth/google", body="{}",
                                    headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)

    def test_cross_origin_post_rejected(self):
        status, _, _ = self.request(
            "POST", "/api/control", body=json.dumps({"action": "halt"}),
            headers={**self.session_cookie("admin"),
                     "Content-Type": "application/json",
                     "Origin": "https://evil.example"},
        )
        self.assertEqual(status, 403)

    def test_admin_api_ok(self):
        status, _, body = self.request("GET", "/api/overview",
                                       headers=self.session_cookie("admin"))
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertIn("risk", payload)
        self.assertIn("account", payload)
        self.assertEqual(payload["risk"]["limits"]["daily_loss_pct"], 0.04)

    def test_member_cannot_halt(self):
        status, _, _ = self.request(
            "POST", "/api/control", body=json.dumps({"action": "halt"}),
            headers={**self.session_cookie("user"), "Content-Type": "application/json"},
        )
        self.assertEqual(status, 403)

    def test_dashboard_and_guide_served_for_member(self):
        for path in ("/dashboard", "/guide"):
            status, headers, body = self.request("GET", path,
                                                 headers=self.session_cookie("user"))
            self.assertEqual(status, 200, path)
            self.assertIn("text/html", headers.get("Content-Type", ""))
            self.assertIn("Content-Security-Policy", headers)
            self.assertIn(b"app.css", body)

    def test_secrets_are_masked(self):
        original = self.server.CFG.api_key
        self.server.CFG.api_key = "super-secret-key"
        try:
            status, _, body = self.request("GET", "/api/vars/list",
                                           headers=self.session_cookie("admin"))
            self.assertEqual(status, 200)
            self.assertNotIn(b"super-secret-key", body)
            payload = json.loads(body)
            key_rows = [v for v in payload["vars"] if v["key"] == "BLACKBIRD_API_KEY"]
            self.assertTrue(key_rows)
            self.assertEqual(key_rows[0]["value"], "••••••")
        finally:
            self.server.CFG.api_key = original

    def test_logout_invalidates_session(self):
        headers = self.session_cookie("admin")
        status, _, _ = self.request("POST", "/api/auth/logout", body="{}",
                                    headers={**headers, "Content-Type": "application/json"})
        self.assertEqual(status, 200)
        status, _, _ = self.request("GET", "/api/overview", headers=headers)
        self.assertEqual(status, 401)


if __name__ == "__main__":
    unittest.main()
