import datetime as dt
import importlib.util
import io
import json
from pathlib import Path
import unittest
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ai_billing_guard", ROOT / "scripts" / "ai_billing_guard.py")
bg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bg)
CATALOG = json.loads((ROOT / "docs" / "ai" / "free-inference-providers.json").read_text())
NOW = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.timezone.utc)
STAMP = "2026-12-21T10:00:00Z"

FREE = {"worker_id": "oc/groq", "harness": "opencode-native", "provider": "groq"}
CLAUDE = {"worker_id": "ro-claude", "harness": "claude-native", "provider": "claude"}
QUALIFIED = {"opencode-native:openai/gpt-oss-20b": {"status": "qualified"},
             "claude-native:claude-sonnet-5-5": {"status": "qualified"},
             "opencode-native:unqualified/model": {"status": "candidate"}}


def evidence(provider, model, status="verified_free", at=STAMP):
    return {"status": status, "provider": provider, "model": model, "verified_at": at, "method": "operator"}


def decide(worker=FREE, model="openai/gpt-oss-20b", env=None, ev="default", **kw):
    if ev == "default":
        ev = evidence(worker["provider"], model)
    return bg.decide_launch(worker=worker, model=model, environment=env or {}, billing_evidence=ev,
                            qualified_models=QUALIFIED, now=NOW, **kw)


def codes(result):
    return [r["code"] for r in result["reasons"]]


class LaunchDecisionTests(unittest.TestCase):
    def test_verified_qualified_pinned_route_is_allowed(self):
        out = decide(env={"GROQ_API_KEY": "secret-value"})
        self.assertTrue(out["allowed"], out)
        self.assertNotIn("secret-value", json.dumps(out))  # values are never returned

    def test_claude_subscription_with_no_api_credentials_is_allowed(self):
        ev = evidence("claude", "claude-sonnet-5-5", "subscription_included")
        self.assertTrue(decide(CLAUDE, "claude-sonnet-5-5", ev=ev)["allowed"])

    def test_unknown_or_missing_billing_is_not_free(self):
        for ev in (None, {}, {"status": "unknown"}):
            self.assertIn("billing_status_unknown", codes(decide(ev=ev)))
        self.assertIn("billing_status_not_free", codes(decide(ev=evidence("groq", "openai/gpt-oss-20b", "paid"))))

    def test_stale_future_and_mismatched_evidence_is_refused(self):
        self.assertIn("billing_evidence_stale", codes(decide(ev=evidence("groq", "openai/gpt-oss-20b",
                                                                      at="2026-12-19T10:00:00Z"))))
        self.assertIn("billing_evidence_stale", codes(decide(ev=evidence("groq", "openai/gpt-oss-20b",
                                                                      at="2026-12-21T13:00:00Z"))))
        self.assertIn("billing_evidence_mismatch", codes(decide(ev=evidence("openrouter", "openai/gpt-oss-20b"))))

    def test_unqualified_dynamic_and_unspecified_models_are_never_dispatched(self):
        self.assertIn("model_not_qualified", codes(decide(model="unqualified/model")))
        self.assertIn("model_not_qualified", codes(decide(model="never/seen")))
        self.assertIn("dynamic_router_refused", codes(decide(FREE, "openrouter/free",
                                                             ev=evidence("groq", "openrouter/free"))))
        self.assertIn("model_unspecified", codes(decide(model=None, ev=evidence("groq", None))))

    def test_unexpected_api_credentials_reject_the_launch(self):
        ev = evidence("claude", "claude-sonnet-5-5", "subscription_included")
        for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_USE_BEDROCK", "ANTHROPIC_AUTH_TOKEN"):
            with self.subTest(name):
                out = decide(CLAUDE, "claude-sonnet-5-5", env={name: "x"}, ev=ev)
                self.assertIn("unexpected_credentials", codes(out))
        # a free route may carry only its own provider's key
        out = decide(env={"GROQ_API_KEY": "x", "OPENROUTER_API_KEY": "y", "OPENAI_API_KEY": "z"})
        self.assertEqual(out["reasons"][0]["names"], ["OPENAI_API_KEY", "OPENROUTER_API_KEY"])
        self.assertIn("OPENROUTER_API_KEY", out["reasons"][0]["names"])
        self.assertFalse(out["allowed"])
        self.assertTrue(decide(env={"GROQ_API_KEY": "", "UNRELATED": "x"})["allowed"])  # empty values do not count

    def test_exhausted_worker_cannot_switch_route_or_continue(self):
        out = decide(quota={"state": "exhausted"})
        self.assertIn("quota_exhausted_no_fallback", codes(out))
        out = decide(requested_route="anthropic/claude-sonnet-5-5")
        self.assertIn("route_change_refused", codes(out))

    def test_restored_environment_cannot_activate_production_billing(self):
        out = decide(env={"STRIPE_SECRET_KEY": "x", "ERPNEXT_API_KEY": "y", "GROQ_API_KEY": "k"},
                     restored_environment=True)
        self.assertIn("production_credentials_in_restored_environment", codes(out))
        self.assertTrue(decide(env={"STRIPE_SECRET_KEY": "x"}, restored_environment=False)["allowed"])


class UsageTelemetryTests(unittest.TestCase):
    def test_claude_usage_is_normalized_and_never_called_spend(self):
        out = bg.normalize_claude_usage({
            "source": "cli_json", "observed_at": STAMP, "extra_usage": "disabled", "api_equivalent_cost_usd": 12.5,
            "windows": {"five_hour": {"used_percent": 40, "resets_at": "2026-12-21T15:00:00Z"},
                        "weekly": {"used_percent": 140}}})
        self.assertEqual(out["windows"]["five_hour"]["used_percent"], 40)
        self.assertIsNone(out["windows"]["weekly"]["used_percent"])  # out of range is unknown, not clamped
        self.assertEqual((out["billing_basis"], out["extra_usage_credits"]), ("subscription", "disabled"))
        self.assertIn("not a subscription charge", out["api_equivalent_cost_note"])
        with self.assertRaises(ValueError):
            bg.normalize_claude_usage({"source": "guess", "windows": {}})
        self.assertEqual(bg.normalize_claude_usage({"source": "cli_json"})["extra_usage_credits"], "unknown")

    def test_openrouter_balance_and_free_cap_follow_purchased_credits(self):
        out = bg.summarize_openrouter({"data": {"total_credits": 10, "total_usage": 4.09}},
                                      {"data": {"label": "k", "usage": 0.0, "limit": None, "is_free_tier": False}})
        self.assertEqual(out["remaining_credits"], 5.91)
        self.assertEqual(out["free_requests_per_day_cap"], 1000)
        self.assertFalse(out["negative_balance_blocks_free_models"])
        over = bg.summarize_openrouter({"data": {"total_credits": 5, "total_usage": 6}}, None)
        self.assertTrue(over["negative_balance_blocks_free_models"])
        self.assertEqual(over["free_requests_per_day_cap"], 50)
        unknown = bg.summarize_openrouter({}, {})
        self.assertIsNone(unknown["remaining_credits"])
        self.assertIn("remaining_credits", unknown["unresolved"])

    def test_collection_is_two_read_only_gets_and_never_echoes_the_key(self):
        calls = []

        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def opener(req, timeout):
            calls.append((req.get_method(), req.full_url))
            return Resp(json.dumps({"data": {"total_credits": 10, "total_usage": 1}}).encode())

        out = bg.collect_openrouter({"OPENROUTER_API_KEY": "sk-or-v1-secretsecretsecret"}, opener=opener)
        self.assertEqual(calls, [("GET", "https://openrouter.ai/api/v1/credits"),
                                 ("GET", "https://openrouter.ai/api/v1/key")])
        self.assertNotIn("secretsecret", json.dumps(out))
        with self.assertRaises(ValueError):
            bg.collect_openrouter({})

        def failing(req, timeout):
            raise urllib.error.URLError("sk-or-v1-secretsecretsecret leaked in message")
        with self.assertRaises(ValueError) as ctx:
            bg.collect_openrouter({"OPENROUTER_API_KEY": "k"}, opener=failing)
        self.assertNotIn("secretsecret", str(ctx.exception))


class CoexistenceTests(unittest.TestCase):
    def test_free_providers_coexist_with_no_fallback_and_report_pools(self):
        out = bg.coexistence_report(CATALOG, ["google", "groq", "openrouter"])
        self.assertEqual(out["problems"], [])
        self.assertTrue(out["fallback_policy"].startswith("none"))
        self.assertEqual(out["shared_quota_pools"], {})
        self.assertTrue(any(i["provider"] == "openrouter" for i in out["info"]))  # router never dispatched

    def test_unknown_provider_and_missing_rules_are_problems(self):
        self.assertEqual(bg.coexistence_report(CATALOG, ["nope"])["problems"][0]["code"], "provider_unknown")
        broken = json.loads(json.dumps(CATALOG))
        for p in broken["providers"]:
            if p["provider_id"] == "groq":
                p["zero_cost_rule"] = ""
                p["free_models"] = []
        problems = [x["code"] for x in bg.coexistence_report(broken, ["groq"])["problems"]]
        self.assertEqual(sorted(problems), ["no_pinned_free_model", "zero_cost_rule_missing"])

    def test_acceptance_plan_names_real_commands_and_the_one_allowance_step(self):
        plan = bg.acceptance_plan(CATALOG, "openrouter")
        spent = [s for s in plan["steps"] if s["inference_requests"]]
        self.assertEqual(len(spent), 1)
        self.assertIsNone(spent[0]["command"])  # the live canary is manual, never scripted here
        text = json.dumps(plan)
        self.assertIn("apply --enable openrouter --only-verified-free --dry-run", text)
        self.assertNotIn("confirm-zero-cost", text)


if __name__ == "__main__":
    unittest.main()
