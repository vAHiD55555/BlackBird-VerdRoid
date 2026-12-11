# -*- coding: utf-8 -*-
"""تست سازمان‌های سه‌گانه و Cloudflare Access (JWT) — آفلاین، fail-closed."""

from __future__ import annotations

import time
import unittest
from types import SimpleNamespace

from blackbird.orgs import (
    PlanningBudgetOrg,
    ResearchRebuildInnovationOrg,
    TaxAssetsAuditOrg,
)
from blackbird.security.access import AccessControl, Role
from blackbird.security.cloudflare_access import (
    CloudflareAccessAuth,
    CloudflareAccessResult,
)

try:
    from test_security_hardening import E_B64, N_B64, sign
except Exception:  # pragma: no cover - وقتی tests به‌صورت package خوانده شود
    from tests.test_security_hardening import E_B64, N_B64, sign


class TestResearchOrg(unittest.TestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(
            promote_min_expectancy=0.08,
            promote_min_profit_factor=1.1,
            promote_min_trades=5,
        )
        self.org = ResearchRebuildInnovationOrg(self.cfg)

    def test_paper_only_no_orders(self):
        self.assertTrue(self.org.paper_only)
        self.assertFalse(self.org.can_place_orders)

    def test_insufficient_data(self):
        out = self.org.evaluate_strategy({"name": "s1"})
        self.assertEqual(out["verdict"], "insufficient_data")

    def test_promote_candidate_requires_owner(self):
        out = self.org.evaluate_strategy(
            {"name": "s2", "expectancy": 0.2, "profit_factor": 1.4, "trades": 12})
        self.assertEqual(out["verdict"], "promote_candidate")
        self.assertTrue(out["requires_owner_approval"])

    def test_negative_needs_rebuild(self):
        out = self.org.evaluate_strategy(
            {"name": "s3", "expectancy": -0.1, "profit_factor": 0.8, "trades": 9})
        self.assertEqual(out["verdict"], "rebuild_needed")

    def test_snapshot_does_not_grow_evaluations(self):
        self.org.evaluate_strategy(
            {"name": "s4", "expectancy": 0.1, "profit_factor": 1.2, "trades": 6})
        before = len(self.org.evaluations)
        self.org.snapshot({"count": 1, "active": [{"name": "s4"}]})
        self.org.snapshot({"count": 1, "active": [{"name": "s4"}]})
        self.assertEqual(len(self.org.evaluations), before)

    def test_diagnose_halted(self):
        proposals = self.org.run_diagnostics(
            {"halted": True, "daily_loss": 0.05, "journal_ok": True, "bank_active": 2})
        self.assertGreaterEqual(len(proposals), 2)
        self.assertTrue(all(p["status"] == "pending" for p in proposals))


class TestPlanningOrg(unittest.TestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(
            symbols=["BTCUSDT", "EURUSD"],
            max_position_fraction=0.20,
        )
        self.org = PlanningBudgetOrg(self.cfg, monthly_budget_usd=10.0)

    def test_allocate_respects_caps_and_hints(self):
        rows = self.org.allocate()
        self.assertEqual(len(rows), 2)
        self.assertLessEqual(sum(r["max_position_fraction"] for r in rows), 0.40 + 1e-9)
        fx = [r for r in rows if r["symbol"] == "EURUSD"][0]
        self.assertEqual(fx["market"], "forex")
        self.assertEqual(fx["feed_hint"], "frankfurter")
        self.assertEqual(fx["broker_hint"], "forex_paper")

    def test_service_decision_budget(self):
        free = self.org.service_decision(0.0)
        self.assertTrue(free["free"])
        over = self.org.service_decision(50.0, spent_usd=0.0)
        self.assertEqual(over["recommendation"], "reject_over_budget")

    def test_snapshot_cannot_exceed_limits(self):
        snap = self.org.snapshot()
        self.assertFalse(snap["can_exceed_risk_limits"])
        self.assertFalse(snap["can_place_orders"])


class TestTaxAuditOrg(unittest.TestCase):
    def test_ledger_totals_and_paper_tax(self):
        org = TaxAssetsAuditOrg()
        org.record("pnl", 100.0, "EURUSD")
        org.record("fee", -2.0, "EURUSD")
        org.record("swap", -1.0, "EURUSD")
        totals = org.totals()
        self.assertAlmostEqual(totals["net_usd"], 97.0)
        tax = org.paper_tax(100.0, tax_rate=0.2)
        self.assertTrue(tax["simulation_only"])
        self.assertAlmostEqual(tax["paper_tax_usd"], 20.0)

    def test_reconcile_and_readonly(self):
        org = TaxAssetsAuditOrg()
        self.assertTrue(org.reconcile(1000.0, 1000.005)["ok"])
        self.assertFalse(org.reconcile(1000.0, 900.0)["ok"])
        snap = org.snapshot()
        self.assertTrue(snap["read_only"])
        self.assertFalse(snap["can_place_orders"])


def _cf_claims(**overrides):
    now = int(time.time())
    base = {
        "iss": "https://test-team.cloudflareaccess.com",
        "aud": "test-aud",
        "iat": now,
        "nbf": now - 10,
        "exp": now + 600,
        "email": "owner@blackbird.ir",
        "name": "Owner",
        "sub": "cf-sub-1",
    }
    base.update(overrides)
    return base


class _FakeCertsAuth(CloudflareAccessAuth):
    def _fetch_jwks(self):
        return {"keys": [{"kid": "k1", "kty": "RSA", "n": N_B64, "e": E_B64}]}


class TestCloudflareAccessJwt(unittest.TestCase):
    def setUp(self):
        self.auth = _FakeCertsAuth(
            team_domain="test-team", aud="test-aud",
            certs_url="https://example.invalid/certs")

    def test_valid_token(self):
        result = self.auth.verify_token(sign(_cf_claims()))
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.email, "owner@blackbird.ir")

    def test_wrong_aud_fails(self):
        result = self.auth.verify_token(sign(_cf_claims(aud="other-aud")))
        self.assertFalse(result.ok)

    def test_expired_fails(self):
        now = int(time.time())
        result = self.auth.verify_token(sign(_cf_claims(exp=now - 3600)))
        self.assertFalse(result.ok)

    def test_wrong_issuer_fails(self):
        result = self.auth.verify_token(
            sign(_cf_claims(iss="https://evil.cloudflareaccess.com")))
        self.assertFalse(result.ok)

    def test_disabled_without_config(self):
        auth = CloudflareAccessAuth(team_domain="", aud="", certs_url="")
        auth.team_domain = ""
        auth.aud = ""
        auth.certs_url = ""
        auth.enabled = False
        result = auth.verify_token(sign(_cf_claims()))
        self.assertFalse(result.ok)


class TestAccessControlCloudflare(unittest.TestCase):
    def setUp(self):
        self.access = AccessControl()
        self.access.email_roles["owner@blackbird.ir"] = Role.ADMIN

    def test_member_gets_role(self):
        self.access.cf_access.verify_token = lambda token: CloudflareAccessResult(
            ok=True, email="owner@blackbird.ir", name="Owner", sub="cf-sub-1")
        result, role = self.access.authenticate_cloudflare_access(
            "whatever", "1.2.3.4", "ua")
        self.assertTrue(result.ok)
        self.assertEqual(role, Role.ADMIN)

    def test_nonmember_gets_no_role(self):
        self.access.cf_access.verify_token = lambda token: CloudflareAccessResult(
            ok=True, email="outsider@example.com", name="Out", sub="cf-sub-2")
        result, role = self.access.authenticate_cloudflare_access(
            "whatever", "1.2.3.4", "ua")
        self.assertTrue(result.ok)
        self.assertIsNone(role)
        self.assertEqual(self.access.stats["cf_access_nonmember"], 1)

    def test_invalid_token_fails_closed(self):
        self.access.cf_access.verify_token = lambda token: CloudflareAccessResult(
            ok=False, error="bad")
        result, role = self.access.authenticate_cloudflare_access(
            "bad", "1.2.3.4", "ua")
        self.assertFalse(result.ok)
        self.assertIsNone(role)


if __name__ == "__main__":
    unittest.main()
