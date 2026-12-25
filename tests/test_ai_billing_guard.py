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
        auto = decide(FREE, "openrouter/auto", ev=evidence("groq", "openrouter/auto"))
        self.assertIn("unrestricted_router_refused", codes(auto))
        self.assertIn("unrestricted_router_refused", codes(decide(FREE, "openai/gpt-oss-20b:nitro",
                                                                  ev=evidence("groq", "openai/gpt-oss-20b:nitro"))))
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
        out = decide(quota={"state": "unknown"})
        self.assertIn("quota_unavailable_no_fallback", codes(out))
        out = decide(requested_route="anthropic/claude-sonnet-5-5")
        self.assertIn("route_change_refused", codes(out))

    def test_omnigent_prefixed_metered_vars_and_mixed_provider_without_allowlist_fail_closed(self):
        ev = evidence("claude", "claude-sonnet-5-5", "subscription_included")
        self.assertIn("unexpected_credentials", codes(decide(CLAUDE, "claude-sonnet-5-5",
                                                             env={"OMNIGENT_ANTHROPIC_API_KEY": "x"}, ev=ev)))
        mixed = {"worker_id": "oc/mixed", "harness": "opencode-native", "provider": "groq",
                 "cost_tier": "free", "paid_models_present": True}
        self.assertIn("paid_model_rejected", codes(decide(mixed, "openai/gpt-oss-20b",
                                                          ev=evidence("groq", "openai/gpt-oss-20b"))))

    def test_restored_environment_cannot_activate_production_billing(self):
        out = decide(env={"STRIPE_SECRET_KEY": "x", "ERPNEXT_API_KEY": "y", "GROQ_API_KEY": "k"},
                     restored_environment=True)
        self.assertIn("production_credentials_in_restored_environment", codes(out))
        self.assertTrue(decide(env={"STRIPE_SECRET_KEY": "x"}, restored_environment=False)["allowed"])


OR_FREE = {"worker_id": "oc/openrouter-free", "harness": "opencode-native", "provider": "openrouter-free",
           "cost_tier": "free", "paid_models_present": True, "zero_cost_enforced": True}
OR_QUALIFIED = {"opencode-native:openrouter/openrouter/free": {"status": "qualified"},
                "opencode-native:google/gemma-4-31b-it:free": {"status": "qualified"},
                "opencode-native:openrouter/openrouter/auto": {"status": "qualified"},
                "opencode-native:anthropic/claude-sonnet-4.5": {"status": "qualified"}}


class DynamicRouterTests(unittest.TestCase):
    """The qualified OpenRouter Free route stays usable; routers that can pick paid models never are."""

    def run_guard(self, model, status="verified_free", env=None, provider="openrouter"):
        return bg.decide_launch(worker=OR_FREE, model=model, environment=env or {"OPENROUTER_API_KEY": "k"},
                                billing_evidence=evidence(provider, model, status), qualified_models=OR_QUALIFIED,
                                now=NOW)

    def test_existing_qualified_free_router_is_allowed_under_both_spellings(self):
        for model in ("openrouter/openrouter/free", "openrouter/free"):
            qualified = {**OR_QUALIFIED, f"opencode-native:{model}": {"status": "qualified"}}
            out = bg.decide_launch(worker=OR_FREE, model=model, environment={"OPENROUTER_API_KEY": "k"},
                                   billing_evidence=evidence("openrouter-free", model), qualified_models=qualified,
                                   now=NOW)
            self.assertTrue(out["allowed"], out)
            self.assertEqual(out["route_kind"], "free_only_router")

    def test_free_router_still_needs_qualification_and_verified_free_billing(self):
        unqualified = bg.decide_launch(worker=OR_FREE, model="openrouter/openrouter/free",
                                       environment={}, billing_evidence=evidence("openrouter", "openrouter/openrouter/free"),
                                       qualified_models={}, now=NOW)
        self.assertIn("model_not_qualified", codes(unqualified))
        self.assertIn("billing_status_unknown", codes(self.run_guard("openrouter/openrouter/free", status="unknown")))
        self.assertIn("billing_status_not_free", codes(self.run_guard("openrouter/openrouter/free", status="paid")))

    def test_routers_that_can_choose_paid_models_are_refused_even_if_listed_qualified(self):
        for model in ("openrouter/openrouter/auto", "openrouter/auto", "google/gemma-4-31b-it:free:nitro"):
            self.assertIn("unrestricted_router_refused", codes(self.run_guard(model)), model)

    def test_exact_free_model_allowed_and_paid_model_on_a_mixed_provider_rejected(self):
        self.assertTrue(self.run_guard("google/gemma-4-31b-it:free")["allowed"])
        self.assertIn("paid_model_rejected", codes(self.run_guard("anthropic/claude-sonnet-4.5")))

    def test_credentials_for_other_routes_still_reject_the_free_router(self):
        out = self.run_guard("openrouter/openrouter/free", env={"OPENROUTER_API_KEY": "k", "ANTHROPIC_API_KEY": "x"})
        self.assertIn("unexpected_credentials", codes(out))


class LaunchEnvironmentCollectionTests(unittest.TestCase):
    def test_only_names_of_relevant_non_empty_variables_are_returned(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "4242"
            d.mkdir()
            (d / "environ").write_bytes(b"PATH=/usr/bin\0ANTHROPIC_API_KEY=sk-ant-secret\0OPENAI_API_KEY=\0"
                                        b"GROQ_API_KEY=gsk_secretvalue\0STRIPE_SECRET_KEY=x\0HOME=/h\0")
            names = bg.environment_names_of_process(4242, proc_root=tmp)
        self.assertEqual(names, ["ANTHROPIC_API_KEY", "GROQ_API_KEY", "STRIPE_SECRET_KEY"])
        self.assertNotIn("secret", json.dumps(names))

    def test_a_missing_or_foreign_process_is_an_error_not_an_empty_environment(self):
        with self.assertRaises(OSError):
            bg.environment_names_of_process(999999999, proc_root="/proc")


class ManagedAgentCatalogTests(unittest.TestCase):
    """The browser/picker path is gated at registration: existing agents stay, unsafe routes cannot be added."""

    def setUp(self):
        self.agents = json.loads((ROOT / "docs" / "ai" / "omnigent-agent-catalog.json").read_text())["agents"]

    def test_every_existing_free_agent_is_an_exact_model_or_the_free_only_router(self):
        kinds = {a["agent_name"]: bg.route_kind(a["model"]) for a in self.agents
                 if a.get("billing") == "free" and a.get("model")}
        self.assertEqual(kinds["ro-opencode-openrouter-free"], "free_only_router")
        self.assertNotIn("unrestricted_router", kinds.values())

    def test_registration_withholds_an_unrestricted_router_but_keeps_the_free_router(self):
        spec = importlib.util.spec_from_file_location("ai_omnigent_agents_for_billing", ROOT / "scripts" / "ai_omnigent_agents.py")
        agents = importlib.util.module_from_spec(spec)
        import sys
        sys.modules[spec.name] = agents
        spec.loader.exec_module(agents)
        catalog = json.loads((ROOT / "docs" / "ai" / "omnigent-agent-catalog.json").read_text())
        policy = json.loads((ROOT / "docs" / "ai" / "worker-routing-policy.json").read_text())
        providers = json.loads((ROOT / "docs" / "ai" / "free-inference-providers.json").read_text())
        plan = agents.plan(catalog, policy, providers, agents.Evidence(), now=NOW)
        rows = {r["agent_name"]: r for r in plan["register"] + plan["withheld"]}
        self.assertIn("ro-opencode-openrouter-free", rows)          # still part of the plan, never newly blocked
        self.assertNotIn("unrestricted_router", rows["ro-opencode-openrouter-free"].get("reasons", []))
        mutated = json.loads(json.dumps(catalog))
        free = next(a for a in mutated["agents"] if a["agent_name"] == "ro-opencode-openrouter-free")
        mutated["agents"].append(dict(json.loads(json.dumps(free)), agent_name="ro-opencode-openrouter-auto",
                                      display_name="OpenRouter Auto", model="openrouter/openrouter/auto",
                                      workers=[]))
        with self.assertRaises(agents.RegistrationError) as ctx:   # catalog validation refuses it outright
            agents.plan(mutated, policy, providers, agents.Evidence(), now=NOW)
        self.assertIn("paid_model_rejected", json.dumps(ctx.exception.facts))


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

    def test_collection_is_read_only_gets_with_per_endpoint_status_and_never_echoes_the_key(self):
        calls = []

        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False

        bodies = {"/api/v1/credits": {"data": {"total_credits": 10, "total_usage": 4.09}},
                  "/api/v1/key": {"data": {"label": "k", "usage": 0.0, "usage_daily": 0.0, "is_free_tier": False}},
                  "/api/v1/activity": {"data": [
                      {"date": "2026-12-01", "model": "google/gemma-4-31b-it:free", "usage": 0, "requests": 100},
                      {"date": "2026-12-02", "model": "openrouter/free", "usage": 0, "requests": 54},
                      {"date": "2026-11-20", "model": "vendor/paid-model", "usage": 4.09, "requests": 3}]}}

        def opener(req, timeout):
            calls.append((req.get_method(), req.full_url.replace("https://openrouter.ai", "")))
            return Resp(json.dumps(bodies[calls[-1][1]]).encode())

        out = bg.collect_openrouter({"OPENROUTER_API_KEY": "sk-or-v1-secretsecretsecret"}, opener=opener)
        self.assertEqual(calls, [("GET", "/api/v1/credits"), ("GET", "/api/v1/key"), ("GET", "/api/v1/activity")])
        self.assertNotIn("secretsecret", json.dumps(out))
        self.assertEqual((out["remaining_credits"], out["free_requests_per_day_cap"]), (5.91, 1000))
        self.assertEqual(out["activity"]["free_model_requests"], 154)       # the operator's dashboard figure
        self.assertEqual(out["activity"]["spend_usd"], 4.09)
        self.assertEqual(out["activity"]["models_with_spend"], ["vendor/paid-model"])
        self.assertIsNone(out["activity"]["unattributed_account_usage_usd"])
        self.assertEqual((out["inference_requests"], out["purchases"]), (0, 0))
        self.assertEqual(out["unresolved"], [] if out["key"]["usage"] is not None else ["key_usage"])

    def test_missing_management_key_degrades_to_balance_only_and_flags_unattributed_spend(self):
        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def opener(req, timeout):
            if req.full_url.endswith("/activity"):
                raise urllib.error.HTTPError(req.full_url, 403, "forbidden", {}, None)
            return Resp(json.dumps({"data": {"total_credits": 10, "total_usage": 6.0, "usage": 0.0}}).encode())

        out = bg.collect_openrouter({"OPENROUTER_API_KEY": "k"}, opener=opener)
        self.assertEqual(out["endpoints"]["activity"], "requires_management_key")
        self.assertIsNone(out["activity"])
        self.assertIn("historical_consumption", out["unresolved"])
        s = bg.summarize_openrouter({"data": {"total_credits": 10, "total_usage": 6.0}}, {},
                                    {"data": [{"date": "d", "model": "x", "usage": 4.09, "requests": 1}]})
        self.assertEqual(s["activity"]["unattributed_account_usage_usd"], 1.91)  # balance not explained by activity

    def test_every_endpoint_failing_and_missing_keys_are_errors(self):
        with self.assertRaises(ValueError):
            bg.collect_openrouter({})

        def failing(req, timeout):
            raise urllib.error.URLError("sk-or-v1-secretsecretsecret leaked in message")
        with self.assertRaises(ValueError) as ctx:
            bg.collect_openrouter({"OPENROUTER_API_KEY": "k"}, opener=failing)
        self.assertNotIn("secretsecret", str(ctx.exception))

    def test_key_files_must_be_private_regular_files(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good"
            good.write_text("sk-or-v1-abc\n")
            good.chmod(0o600)
            self.assertEqual(bg.read_key_file(good), "sk-or-v1-abc")
            loose = Path(tmp) / "loose"
            loose.write_text("x")
            loose.chmod(0o644)
            link = Path(tmp) / "link"
            link.symlink_to(good)
            for bad in (loose, link):
                with self.assertRaises(ValueError):
                    bg.read_key_file(bad)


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
