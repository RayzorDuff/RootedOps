import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fp = _load("ai_free_providers", "scripts/ai_free_providers.py")
inv = _load("ai_worker_inventory", "scripts/ai_worker_inventory.py")
routing = _load("ai_worker_routing", "scripts/ai_worker_routing.py")
adapter = _load("ai_worker_omnigent_adapter", "scripts/ai_worker_omnigent_adapter.py")


class FreeProviderConfigTests(unittest.TestCase):
    def setUp(self):
        self.catalog = fp.load_catalog()

    def test_catalog_has_five_priority_providers_disabled_by_default(self):
        ids = {p["provider_id"] for p in self.catalog["providers"]}
        self.assertEqual(ids, {"google", "groq", "openrouter", "cloudflare-workers-ai", "nvidia"})
        for prov in self.catalog["providers"]:
            self.assertFalse(prov["enabled_default"])
            self.assertEqual(prov["privacy"]["max_data_classification"], "public")

    def test_merge_preserves_existing_openrouter_and_dell_configs(self):
        existing = {
            "$schema": fp.OPENCODE_SCHEMA,
            "model": "ollama-dell/gpt-oss-mac-ai:32k",
            "providers": {
                "ollama-dell": {
                    "name": "Dell Ollama",
                    "package": "@opencode/ai/providers/openai-compatible",
                    "settings": {"baseURL": "http://127.0.0.1:11435/v1"},
                    "models": {"gpt-oss-mac-ai:32k": {"name": "Dell 32k", "limit": {"context": 32768, "output": 4096}}},
                },
                "openrouter": {
                    "name": "Existing OpenRouter",
                    "env": ["OPENROUTER_API_KEY"],
                    "package": "@opencode/ai/providers/openrouter",
                    "models": {"openrouter/free": {"name": "Existing Free Router"}},
                },
            },
            "policies": [{"action": "provider.use", "resource": "ollama-dell", "effect": "allow"}],
        }
        merged, report = fp.merge_config(existing, self.catalog, env={})
        self.assertEqual(merged["model"], "ollama-dell/gpt-oss-mac-ai:32k")
        self.assertIn("ollama-dell", report["preserved"])
        self.assertIn("openrouter", report["preserved"])
        self.assertEqual(merged["providers"]["openrouter"]["name"], "Existing OpenRouter")
        self.assertIn("groq", merged["providers"])
        self.assertIn("google", merged["providers"])
        self.assertIn("cloudflare-workers-ai", merged["providers"])
        self.assertIn("nvidia", merged["providers"])
        # All catalog providers stay denied without credentials & explicit enable.
        cat_policies = {
            r["resource"]: r["effect"]
            for r in merged["policies"]
            if r["action"] == "provider.use" and r["resource"] != "ollama-dell"
        }
        self.assertTrue(all(v == "deny" for v in cat_policies.values()))

    def test_enable_blocked_without_credentials_and_enabled_with_presence(self):
        _, report_missing = fp.merge_config(None, self.catalog, enabled_providers={"groq"}, env={})
        self.assertEqual(report_missing["enabled"], [])
        self.assertEqual(report_missing["blocked"][0]["provider_id"], "groq")
        self.assertEqual(report_missing["blocked"][0]["reason"], "missing_credentials")

        merged, report_ok = fp.merge_config(None, self.catalog, enabled_providers={"groq"},
                                            env={"GROQ_API_KEY": "synthetic-placeholder-not-real"})
        self.assertEqual(report_ok["enabled"], ["groq"])
        # Secret value must never appear in emitted config.
        self.assertNotIn("synthetic-placeholder-not-real", json.dumps(merged))

    def test_rejects_paid_openrouter_model_and_hardcoded_secret(self):
        bad_paid = {
            "$schema": fp.OPENCODE_SCHEMA,
            "providers": {
                "openrouter": {
                    "env": ["OPENROUTER_API_KEY"],
                    "models": {"anthropic/claude-3.5-sonnet": {"modelID": "anthropic/claude-3.5-sonnet"}},
                }
            },
        }
        errs = fp.validate_opencode_config(bad_paid, self.catalog)
        self.assertTrue(any("zero-cost policy" in e for e in errs))

        bad_secret = {
            "$schema": fp.OPENCODE_SCHEMA,
            "providers": {"groq": {"settings": {"baseURL": "https://api.groq.com/openai/v1", "apiKey": "gsk_1234567890abcdefghij"}}},
        }
        errs_secret = fp.validate_opencode_config(bad_secret, self.catalog)
        self.assertTrue(any("secret" in e or "API key" in e for e in errs_secret))

    def test_rejects_legacy_v1_keys_and_insecure_base_url(self):
        bad_v1 = {"provider": {}, "disabled_providers": ["x"]}
        errs = fp.validate_opencode_config(bad_v1, self.catalog)
        self.assertTrue(any("legacy v1" in e for e in errs))

        with self.assertRaises(fp.ProviderConfigError):
            fp.validate_base_url("http://api.example.com/v1")
        # Loopback HTTP (e.g. Dell tunnel) is permitted.
        fp.validate_base_url("http://127.0.0.1:11435/v1")

    def test_atomic_write_backup_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "opencode" / "opencode.json"
            original = {"$schema": fp.OPENCODE_SCHEMA, "providers": {"custom": {"env": ["MY_API_KEY"]}}}
            fp.atomic_write_config(cfg_path, original, backup=False)
            self.assertEqual(oct(stat.S_IMODE(cfg_path.stat().st_mode)), "0o600")
            merged, _ = fp.merge_config(original, self.catalog, env={})
            res = fp.atomic_write_config(cfg_path, merged, backup=True)
            self.assertIsNotNone(res["backup_path"])
            self.assertIn("groq", json.loads(cfg_path.read_text())["providers"])
            fp.rollback_config(cfg_path, Path(res["backup_path"]))
            restored = json.loads(cfg_path.read_text())
            self.assertEqual(restored, original)

    def test_dynamic_router_distinction(self):
        self.assertTrue(fp.is_dynamic_router("openrouter", "openrouter/free"))
        self.assertTrue(fp.is_dynamic_router("openrouter", "openrouter/openrouter/free"))
        self.assertFalse(fp.is_dynamic_router("openrouter", "google/gemma-4-31b-it:free"))

    def test_env_passthrough_gap_reported(self):
        res = fp.check_omnigent_env_passthrough(self.catalog, env={})
        self.assertIn("GROQ_API_KEY", res["dropped_by_default"])
        self.assertIn("OPENROUTER_API_KEY", res["dropped_by_default"])
        res2 = fp.check_omnigent_env_passthrough(
            self.catalog, env={"OMNIGENT_RUNNER_ENV_PASSTHROUGH": "GROQ_API_KEY,OPENROUTER_API_KEY"}
        )
        self.assertNotIn("GROQ_API_KEY", res2["dropped_by_default"])
        self.assertIn("NVIDIA_API_KEY", res2["dropped_by_default"])

    def test_probe_openrouter_public_catalog_zero_tokens_and_outage(self):
        sample = json.dumps({
            "data": [
                {"id": "openrouter/free", "pricing": {"prompt": "0", "completion": "0"},
                 "context_length": 200000, "supported_parameters": ["tools"]},
                {"id": "vendor/paid", "pricing": {"prompt": "0.001", "completion": "0.002"},
                 "context_length": 128000, "supported_parameters": ["tools"]},
                {"id": "vendor/model:free", "pricing": {"prompt": "0", "completion": "0"},
                 "context_length": 131072, "supported_parameters": ["tools"]},
            ]
        }).encode("utf-8")

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return sample

        res = fp.probe_openrouter_public_catalog(opener=lambda req, timeout: FakeResp())
        self.assertTrue(res["reachable"])
        self.assertEqual(res["tokens_consumed"], 0)
        ids = [m["id"] for m in res["free_tool_models"]]
        self.assertEqual(ids, ["openrouter/free", "vendor/model:free"])

        def fail_opener(req, timeout):
            raise OSError("network down")

        down = fp.probe_openrouter_public_catalog(opener=fail_opener)
        self.assertFalse(down["reachable"])
        self.assertEqual(down["error"], "OSError")

    def test_inventory_api_providers_separate_and_no_secrets(self):
        records = inv.collect_api_providers(
            env={"GROQ_API_KEY": "secret-value-never-emit"},
            rate_limits={"nvidia": {"cooldown_until": "2026-12-20T00:00:00Z", "retry_after_seconds": 30,
                                        "reachability": "unreachable"}},
        )
        self.assertEqual(len(records), 5)
        self.assertNotIn("secret-value-never-emit", json.dumps(records))
        by_p = {r["provider"]: r for r in records}
        self.assertEqual(by_p["groq"]["resource_kind"], "api_inference")
        self.assertTrue(by_p["groq"]["credential_available"])
        self.assertEqual(by_p["groq"]["quota_state"], "unknown")
        self.assertEqual(by_p["groq"]["tokens_consumed"], 0)
        self.assertFalse(by_p["google"]["credential_available"])
        self.assertEqual(by_p["google"]["status"], "missing_credentials")
        self.assertEqual(by_p["nvidia"]["quota_state"], "rate_limited")
        self.assertEqual(by_p["nvidia"]["reachability"], "unreachable")
        self.assertEqual(by_p["nvidia"]["rate_limit"]["retry_after_seconds"], 30)

        snap = inv.routing_snapshot([], api_resources=records)
        self.assertEqual(snap["resources"], [])
        self.assertEqual(len(snap["api_resources"]), 5)

    def test_routing_policy_and_zero_cost_enforcement(self):
        policy = routing.load_policy()
        # All 5 priority providers exist in policy.
        providers = {w["provider"] for w in policy["workers"]}
        for expected in ("openrouter-free", "groq-free", "gemini-api", "cloudflare-workers-ai", "nvidia"):
            self.assertIn(expected, providers)

        # Synthetic worker with paid model on mixed free OpenRouter provider must fail.
        test_worker = {
            "worker_id": "test/openrouter-paid", "host_name": "ai-rooted", "provider": "openrouter-free",
            "harness": "opencode-native", "model": "anthropic/claude-sonnet", "cost_tier": "free",
            "paid_models_present": True, "zero_cost_enforced": True, "allowance": "undeclared",
            "max_data_classification": "public", "status": "active", "strength": 2, "context_window": 128000,
            "capabilities": {"text": "native_accepted"},
        }
        task = {
            "task_id": "t1", "beneficiary": "rooted-psyche", "capabilities": ["text"],
            "complexity": "routine", "urgency": "normal", "supervision": "supervised",
            "expected_minutes": 10, "context_tokens": 1000, "data_classification": "public",
        }
        res = routing.evaluate_worker(test_worker, task, policy, {"resources": {}},
                                      routing.utc_now(), {}, {}, None)
        codes = {r["code"] for r in res["reasons"]}
        self.assertIn("paid_model_rejected", codes)

        # Dynamic router openrouter/free must not pass as an exact pinned model.
        dyn_worker = dict(test_worker, model="openrouter/free")
        res_dyn = routing.evaluate_worker(dyn_worker, task, policy, {"resources": {}},
                                          routing.utc_now(), {}, {}, None)
        self.assertIn("dynamic_router_unverified", {r["code"] for r in res_dyn["reasons"]})
        qualified = routing.evaluate_worker(dict(dyn_worker, free_only_router_qualified=True), task, policy,
                                            {"resources": {}}, routing.utc_now(), {}, {}, None)
        self.assertNotIn("dynamic_router_unverified", {r["code"] for r in qualified["reasons"]})
        auto = routing.evaluate_worker(dict(test_worker, model="openrouter/auto", free_only_router_qualified=True),
                                       task, policy, {"resources": {}}, routing.utc_now(), {}, {}, None)
        self.assertTrue({"unrestricted_router_refused", "paid_model_rejected"} & {r["code"] for r in auto["reasons"]})

    def test_adapter_rejects_paid_and_dynamic_router_and_builds_agent_spec(self):
        now = adapter.dt.datetime(2026, 12, 19, 2, 0, tzinfo=adapter.dt.timezone.utc)
        caps = {
            "kind": adapter.CAPABILITIES_KIND, "omnigent_version": adapter.OMNIGENT_VERSION,
            "discovered_at": now.isoformat(), "host_id": "a" * 32, "host_name": "ai-dank",
            "host_online": True, "prerequisites": {},
            "harnesses": {"opencode-native": {"readiness": True, "agent_id": "agent_oc",
                                              "permission_modes": [], "model_catalog": None}},
        }
        task = {"task_id": "t1", "repository": None}
        attempt = {"attempt_id": "a1", "number": 1, "dispatch_key": "dk1"}
        receipt = {"workspace_type": "scratch", "linux_account": "ai-dank",
                   "omnigent_host_name": "ai-dank", "path": "/home/ai-dank/omnigent-workspaces/scratch/t1"}
        worker_paid = {
            "worker_id": "w1", "host_name": "ai-dank", "omnigent_host_id": "a" * 32,
            "linux_account": "ai-dank", "provider": "openrouter-free", "harness": "opencode-native",
            "cost_tier": "free", "paid_models_present": True, "model": "openrouter/anthropic/claude-3.5-sonnet",
            "context_window": 128000,
        }
        probs = adapter.validate_launch_inputs(task=task, attempt=attempt, worker=worker_paid,
                                               workspace_receipt=receipt, capabilities=caps, now=now)
        self.assertIn("paid_model_rejected", {p["code"] for p in probs})

        worker_dyn = dict(worker_paid, model="openrouter/openrouter/free")
        probs_dyn = adapter.validate_launch_inputs(task=task, attempt=attempt, worker=worker_dyn,
                                                   workspace_receipt=receipt, capabilities=caps, now=now)
        self.assertIn("dynamic_router_not_pinned", {p["code"] for p in probs_dyn})

        # An operator-qualified free-only router is routable; it is the existing OpenRouter Free route.
        qualified = dict(worker_dyn, free_only_router_qualified=True)
        probs_ok = adapter.validate_launch_inputs(task=task, attempt=attempt, worker=qualified,
                                                  workspace_receipt=receipt, capabilities=caps, now=now)
        self.assertNotIn("dynamic_router_not_pinned", {p["code"] for p in probs_ok})
        self.assertNotIn("paid_model_rejected", {p["code"] for p in probs_ok})
        # openrouter/auto and friends can choose paid models, so qualification never admits them.
        auto = dict(worker_paid, model="openrouter/openrouter/auto", free_only_router_qualified=True)
        self.assertIn("paid_model_rejected", {p["code"] for p in adapter.validate_launch_inputs(
            task=task, attempt=attempt, worker=auto, workspace_receipt=receipt, capabilities=caps, now=now)})

        spec = adapter.build_pinned_agent_spec(
            name="OpenRouter Gemma 4 Free", harness="opencode-native",
            model="openrouter/google/gemma-4-31b-it:free", context_window=262144,
        )
        self.assertEqual(spec["kind"], "rootedops.omnigent_pinned_agent_proposal")
        self.assertFalse(spec["dynamic_router"])
        self.assertFalse(spec["dispatch"]["authorized"])



class CredentialStoreAndZeroCostTests(unittest.TestCase):
    def test_opencode_store_names_count_as_credentials_without_reading_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / ".local" / "share" / "opencode"
            store.mkdir(parents=True)
            (store / "auth.json").write_text(json.dumps({"groq": {"type": "api", "key": "placeholder-value"}}))
            old = os.environ.pop("XDG_DATA_HOME", None)
            try:
                ids = fp.stored_opencode_provider_ids(Path(tmp))
            finally:
                if old is not None:
                    os.environ["XDG_DATA_HOME"] = old
            self.assertEqual(ids, {"groq"})
            catalog = fp.load_catalog()
            groq = next(p for p in catalog["providers"] if p["provider_id"] == "groq")
            out = fp.credential_presence(groq, {}, ids)
            self.assertEqual(out["credential_source"], "opencode_credential_store")
            self.assertNotIn("placeholder-value", json.dumps(out))

    def test_zero_cost_enforcement_fails_closed_without_allowlist(self):
        worker = {"cost_tier": "free", "paid_models_present": True, "zero_cost_enforced": True,
                  "provider": "groq-free"}
        self.assertTrue(adapter.is_paid_model_violation(worker, "groq/openai/gpt-oss-120b"))
        worker["free_model_allowlist"] = ["groq/openai/gpt-oss-120b"]
        self.assertFalse(adapter.is_paid_model_violation(worker, "groq/openai/gpt-oss-120b"))
        self.assertTrue(adapter.is_paid_model_violation(worker, "groq/llama-paid-70b"))

    def test_catalog_matches_verified_identifiers(self):
        catalog = fp.load_catalog()
        by_id = {p["provider_id"]: p for p in catalog["providers"]}
        self.assertEqual(list(by_id), ["google", "groq", "openrouter", "cloudflare-workers-ai", "nvidia"])
        models = {p: {m["id"] for m in v["free_models"]} for p, v in by_id.items()}
        self.assertNotIn("gemini-2.5-flash", models["google"])
        self.assertIn("nvidia/nemotron-3.5-super-vl-120b-a12b", models["nvidia"])
        self.assertNotIn("@cf/meta/llama-3.1-8b-instruct", models["cloudflare-workers-ai"])
        self.assertEqual(by_id["cloudflare-workers-ai"]["env_vars"], ["CLOUDFLARE_API_KEY", "CLOUDFLARE_ACCOUNT_ID"])
        self.assertIn("{env:CLOUDFLARE_ACCOUNT_ID}", by_id["cloudflare-workers-ai"]["base_url"])
        self.assertTrue(by_id["nvidia"]["privacy"]["trains_on_data"])
        self.assertTrue(all(p["privacy"]["max_data_classification"] == "public" for p in by_id.values()))
        self.assertTrue(all(not p["enabled_default"] for p in by_id.values()))
        block = fp.build_provider_block(by_id["cloudflare-workers-ai"])
        self.assertEqual(fp.validate_opencode_config({"providers": {"cloudflare-workers-ai": block}}), [])

    def test_policy_effect_ask_is_rejected(self):
        errors = fp.validate_opencode_config({"policies": [{"action": "provider.use", "resource": "*",
                                                            "effect": "ask"}]})
        self.assertTrue(errors)

class CredentialReferenceTests(unittest.TestCase):
    """#289 review corrections and the account-local key-file reference pattern."""

    def setUp(self):
        self.catalog = fp.load_catalog()
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.secrets = self.home / ".config" / "opencode-secrets"
        self.secrets.mkdir(parents=True, mode=0o700)
        os.chmod(self.secrets, 0o700)
        self.key = self.secrets / "openrouter.key"
        self.key.write_text("synthetic-not-a-real-key\n")
        os.chmod(self.key, 0o600)

    def tearDown(self):
        self.tmp.cleanup()

    def test_enable_honors_saved_opencode_credentials_like_status(self):
        # Defect 1: status saw the store, enablement did not.
        _, report = fp.merge_config(None, self.catalog, enabled_providers={"openrouter"}, env={},
                                    stored={"openrouter"})
        self.assertEqual(report["enabled"], ["openrouter"])
        _, report_none = fp.merge_config(None, self.catalog, enabled_providers={"openrouter"}, env={},
                                         stored=set())
        self.assertEqual(report_none["enabled"], [])

    def test_dell_local_only_placeholder_is_not_a_secret(self):
        # Defect 2: the non-secret Dell placeholder was rejected.
        cfg = {"providers": {"ollama-dell": {"settings": {"baseURL": "http://127.0.0.1:11435/v1",
                                                           "apiKey": "local-only"}}}}
        self.assertEqual(fp.validate_opencode_config(cfg, self.catalog), [])
        # Strict scanning remains for anything else, including near-misses.
        for value in ("local-only-but-secret", "LOCAL-ONLY", "hunter2", "sk-or-v1-" + "a" * 32):
            cfg["providers"]["ollama-dell"]["settings"]["apiKey"] = value
            self.assertTrue(fp.validate_opencode_config(cfg, self.catalog), value)
        # The placeholder is only accepted as an apiKey, not as another secret field.
        self.assertTrue(fp.validate_opencode_config({"providers": {"x": {"settings": {"token": "local-only"}}}}))

    def test_file_reference_validation_is_exact(self):
        ok = "{file:%s}" % self.key
        self.assertEqual(fp.parse_file_reference(ok), self.key)
        for bad in ("{file:relative/key}", "{file:~/key}", "{file:/a/../etc/shadow}", "{file:/a b}",
                    "prefix{file:/a}", "{file:/a}{file:/b}", "{file:/a/./b}"):
            self.assertIsNone(fp.parse_file_reference(bad), bad)
            cfg = {"providers": {"openrouter": {"settings": {"apiKey": bad}}}}
            self.assertTrue(fp.validate_opencode_config(cfg, self.catalog), bad)
        self.assertEqual(fp.validate_opencode_config(
            {"providers": {"openrouter": {"settings": {"apiKey": ok}}}}, self.catalog), [])

    def test_key_file_checks_mode_owner_and_type(self):
        self.assertTrue(fp.check_key_file(self.key)["ok"])
        os.chmod(self.key, 0o640)
        self.assertEqual(fp.check_key_file(self.key)["reason"], "key_file_mode_too_open")
        os.chmod(self.key, 0o600)
        os.chmod(self.secrets, 0o750)
        self.assertEqual(fp.check_key_file(self.key)["reason"], "key_dir_not_private")
        os.chmod(self.secrets, 0o700)
        link = self.secrets / "link.key"
        link.symlink_to(self.key)
        self.assertEqual(fp.check_key_file(link)["reason"], "key_file_not_regular")
        self.assertEqual(fp.check_key_file(self.secrets / "absent")["reason"], "key_file_missing")
        self.assertEqual(fp.check_key_file(self.key, uid=os.getuid() + 1)["reason"], "key_file_foreign_owner")

    def test_set_key_reference_preserves_config_and_does_not_enable(self):
        existing = {
            "$schema": fp.OPENCODE_SCHEMA, "model": "ollama-dell/gpt-oss-mac-ai:32k",
            "mcp": {"keep": {"type": "local"}},
            "providers": {
                "ollama-dell": {"settings": {"baseURL": "http://127.0.0.1:11435/v1", "apiKey": "local-only"}},
                "openrouter": {"name": "Existing", "package": "@opencode/ai/providers/openrouter",
                               "settings": {"baseURL": "https://openrouter.ai/api/v1"},
                               "models": {"openrouter/free": {"name": "Free router"}}},
            },
            "policies": [{"action": "provider.use", "resource": "openrouter", "effect": "deny"}],
        }
        merged, report = fp.set_key_reference(existing, self.catalog, "openrouter", self.key, home=self.home)
        self.assertEqual(report["action"], "updated")
        self.assertEqual(merged["providers"]["openrouter"]["settings"]["apiKey"], "{file:%s}" % self.key)
        self.assertEqual(merged["providers"]["openrouter"]["settings"]["baseURL"], "https://openrouter.ai/api/v1")
        self.assertEqual(merged["providers"]["ollama-dell"], existing["providers"]["ollama-dell"])
        self.assertEqual(merged["mcp"], existing["mcp"])
        self.assertEqual(merged["model"], existing["model"])
        self.assertEqual(merged["policies"], existing["policies"])  # activation stays explicit
        self.assertNotIn("synthetic-not-a-real-key", json.dumps(merged))
        again, report2 = fp.set_key_reference(merged, self.catalog, "openrouter", self.key, home=self.home)
        self.assertEqual(report2["action"], "unchanged")
        self.assertEqual(again, merged)

    def test_set_key_reference_refuses_files_outside_private_dir_and_other_accounts(self):
        outside = self.home / "openrouter.key"
        outside.write_text("x")
        os.chmod(outside, 0o600)
        with self.assertRaises(fp.ProviderConfigError) as ctx:
            fp.set_key_reference(None, self.catalog, "openrouter", outside, home=self.home)
        self.assertEqual(ctx.exception.code, "key_file_location")
        other_home = self.home / "other"
        with self.assertRaises(fp.ProviderConfigError) as ctx:
            fp.set_key_reference(None, self.catalog, "openrouter", self.key, home=other_home)
        self.assertEqual(ctx.exception.code, "key_file_location")
        os.chmod(self.key, 0o644)
        with self.assertRaises(fp.ProviderConfigError) as ctx:
            fp.set_key_reference(None, self.catalog, "openrouter", self.key, home=self.home)
        self.assertEqual(ctx.exception.code, "key_file_mode_too_open")

    def test_reference_counts_as_credential_for_status_and_enable(self):
        cfg, _ = fp.set_key_reference(None, self.catalog, "openrouter", self.key, home=self.home)
        merged, report = fp.merge_config(cfg, self.catalog, enabled_providers={"openrouter"}, env={}, stored=set())
        self.assertEqual(report["enabled"], ["openrouter"])
        os.chmod(self.key, 0o644)
        _, report_bad = fp.merge_config(cfg, self.catalog, enabled_providers={"openrouter"}, env={}, stored=set())
        self.assertEqual(report_bad["blocked"][0]["reason"], "key_file_mode_too_open")
        os.chmod(self.key, 0o600)
        cfg_path = self.home / ".config" / "opencode" / "opencode.json"
        fp.atomic_write_config(cfg_path, merged, backup=False)
        status = fp.status_report(self.catalog, cfg_path, env={})
        row = next(p for p in status["providers"] if p["provider_id"] == "openrouter")
        self.assertTrue(row["credential_available"])
        self.assertEqual(row["credential_source"], "opencode_file_reference")
        self.assertNotIn("synthetic-not-a-real-key", json.dumps(status))

    def test_default_model_requires_enabled_zero_cost_exact_model(self):
        cfg, _ = fp.set_key_reference(None, self.catalog, "openrouter", self.key, home=self.home)
        with self.assertRaises(fp.ProviderConfigError) as ctx:
            fp.set_default_model(cfg, self.catalog, "openrouter/openrouter/free")
        self.assertEqual(ctx.exception.code, "provider_not_enabled")
        enabled, _ = fp.merge_config(cfg, self.catalog, enabled_providers={"openrouter"}, env={}, stored=set())
        out, report = fp.set_default_model(enabled, self.catalog, "openrouter/openrouter/free")
        self.assertEqual(out["model"], "openrouter/openrouter/free")
        with self.assertRaises(fp.ProviderConfigError) as ctx:
            fp.set_default_model(enabled, self.catalog, "openrouter/anthropic/claude-sonnet-4")
        self.assertIn(ctx.exception.code, ("paid_model_rejected", "model_not_configured"))
        with self.assertRaises(fp.ProviderConfigError):
            fp.set_default_model(enabled, self.catalog, "free")

    def test_cli_set_key_reference_backup_and_rollback(self):
        cfg_path = self.home / ".config" / "opencode" / "opencode.json"
        original = {"$schema": fp.OPENCODE_SCHEMA,
                    "providers": {"ollama-dell": {"settings": {"baseURL": "http://127.0.0.1:11435/v1",
                                                               "apiKey": "local-only"}}}}
        fp.atomic_write_config(cfg_path, original, backup=False)
        out = io.StringIO()
        with patch.object(fp.Path, "home", return_value=self.home), patch("sys.stdout", out):
            rc = fp.main(["--config", str(cfg_path), "set-key-reference", "--provider", "openrouter",
                          "--key-file", str(self.key)])
        self.assertEqual(rc, 0)
        res = json.loads(out.getvalue())
        self.assertTrue(res["written"])
        self.assertNotIn("synthetic-not-a-real-key", out.getvalue())
        self.assertEqual(oct(stat.S_IMODE(cfg_path.stat().st_mode)), "0o600")
        backup = Path(res["backup_path"])
        self.assertEqual(oct(stat.S_IMODE(backup.stat().st_mode)), "0o600")
        fp.rollback_config(cfg_path, backup)
        self.assertEqual(json.loads(cfg_path.read_text()), original)


if __name__ == "__main__":
    unittest.main()
