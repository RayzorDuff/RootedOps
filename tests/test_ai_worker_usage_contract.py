"""Usage-reporting contract for API inference resources (#195, #216)."""

import datetime as dt
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import urllib.error

ROOT = Path(__file__).resolve().parents[1]


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


inv = _load("ai_worker_inventory_usage", "scripts/ai_worker_inventory.py")
fp = _load("ai_free_providers_usage", "scripts/ai_free_providers.py")
NOW = dt.datetime(2026, 12, 19, 12, 0, tzinfo=dt.timezone.utc)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class UsageContractTests(unittest.TestCase):
    def test_no_data_is_unknown_never_available(self):
        rec = inv.usage_record("groq", quota_scope="org", quota_domain=None, now=NOW)
        self.assertEqual(rec["state"], "unknown")
        self.assertIsNone(rec["free_allowance_remaining"])
        self.assertIsNone(rec["local_observed"]["requests"])

    def test_fresh_and_stale_local_observations(self):
        obs = {"requests": 12, "input_tokens": 3400, "output_tokens": 900,
               "observed_at": "2026-12-19T11:30:00Z", "source": "launch_receipts"}
        self.assertEqual(inv.usage_record("groq", quota_scope="org", quota_domain="d", observation=obs,
                                          now=NOW)["state"], "observed")
        obs["observed_at"] = "2026-12-19T09:00:00Z"
        rec = inv.usage_record("groq", quota_scope="org", quota_domain="d", observation=obs, now=NOW)
        self.assertEqual(rec["state"], "stale")
        self.assertEqual(rec["local_observed"]["input_tokens"], 3400)

    def test_exhaustion_and_rate_limit_failures(self):
        obs = {"observed_at": "2026-12-19T11:59:00Z",
               "rate_limit_failures": [{"at": "2026-12-19T11:58:00Z", "status": 429, "kind": "quota_exhausted",
                                        "retry_after_seconds": 3600}]}
        rec = inv.usage_record("google", quota_scope="project", quota_domain="d", observation=obs, now=NOW)
        self.assertEqual(rec["state"], "exhausted")
        self.assertEqual(rec["rate_limit_failures"][0]["status"], 429)
        rec = inv.usage_record("google", quota_scope="project", quota_domain="d", observation=obs, now=NOW,
                               cooldown="2026-12-19T13:00:00Z")
        self.assertEqual(rec["state"], "rate_limited")
        self.assertEqual(rec["reset_at"], "2026-12-19T13:00:00Z")

    def test_invalid_counters_are_dropped_not_coerced(self):
        obs = {"requests": -1, "input_tokens": True, "output_tokens": "9", "observed_at": "2026-12-19T11:59:00Z"}
        rec = inv.usage_record("groq", quota_scope="org", quota_domain="d", observation=obs, now=NOW)
        self.assertEqual(set(rec["local_observed"][k] for k in ("requests", "input_tokens", "output_tokens")),
                         {None})

    def test_credit_balance_is_not_free_allowance(self):
        report = {"observed_at": "2026-12-19T11:59:00Z", "limit_remaining": 0, "usage": 4.2}
        rec = inv.usage_record("openrouter", quota_scope="account", quota_domain="d",
                               provider_report=report, now=NOW)
        self.assertEqual(rec["state"], "observed")
        self.assertIsNone(rec["free_allowance_remaining"])

    def test_shared_quota_domain_is_recorded_per_resource(self):
        records = inv.collect_api_providers(env={}, stored=set(), opencode_config=None)
        for row in records:
            self.assertEqual(row["usage"]["quota_scope"], row["shared_quota_group"])
            self.assertEqual(row["usage"]["state"], "unknown")
            self.assertEqual(row["tokens_consumed"], 0)

    def test_inventory_uses_provider_manager_credential_detection(self):
        records = inv.collect_api_providers(env={}, stored={"openrouter"}, opencode_config=None)
        row = next(r for r in records if r["provider"] == "openrouter")
        self.assertTrue(row["credential_available"])
        self.assertEqual(row["credential_source"], "opencode_credential_store")
        self.assertEqual(row["auth_status"], "configured_unverified")  # authenticated != qualified
        self.assertEqual(row["qualification"], "not_evaluated")


class OpenRouterKeyQueryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.key = Path(self.tmp.name) / "openrouter.key"
        self.key.write_text("synthetic-key-value\n")
        os.chmod(self.key, 0o600)

    def tearDown(self):
        self.tmp.cleanup()

    def test_reports_documented_fields_only_and_never_the_key(self):
        seen = {}

        def opener(req, timeout):
            seen["method"], seen["url"] = req.get_method(), req.full_url
            seen["auth"] = req.get_header("Authorization")
            body = {"data": {"label": "sk-or-v1-secretlabel", "usage": 1.5, "limit": None,
                             "limit_remaining": None, "is_free_tier": False, "rate_limit": {"x": 1}}}
            return _Resp(json.dumps(body).encode())

        out = inv.query_openrouter_key_usage(self.key, opener=opener)
        self.assertEqual((seen["method"], seen["url"]), ("GET", inv.OPENROUTER_KEY_URL))
        self.assertEqual(seen["auth"], "Bearer synthetic-key-value")
        self.assertNotIn("synthetic-key-value", json.dumps(out))
        self.assertNotIn("label", out)
        self.assertNotIn("rate_limit", out)
        self.assertEqual(out["usage"], 1.5)
        self.assertEqual(out["tokens_consumed"], 0)

    def test_refuses_open_key_file_and_reports_http_errors(self):
        os.chmod(self.key, 0o644)
        self.assertEqual(inv.query_openrouter_key_usage(self.key, opener=None)["error"], "key_file_not_private")
        os.chmod(self.key, 0o600)

        def denied(req, timeout):
            raise urllib.error.HTTPError(req.full_url, 401, "unauthorized", {}, None)

        self.assertEqual(inv.query_openrouter_key_usage(self.key, opener=denied)["error"], "http_401")


if __name__ == "__main__":
    unittest.main()
