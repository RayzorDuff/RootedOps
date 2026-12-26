"""Pinned Omnigent picker agent registration (#216, #195)."""

import copy
import datetime as dt
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


reg = _load("ai_omnigent_agents", "scripts/ai_omnigent_agents.py")
NOW = dt.datetime(2026, 12, 19, 12, 0, tzinfo=dt.timezone.utc)
FRESH = "2026-12-19T11:50:00Z"


def native_row(account, provider, *, authenticated=True, status="quota_unknown", observed_at=FRESH):
    return {"linux_account": account, "provider": provider, "authenticated": authenticated, "status": status,
            "observed_at": observed_at, "quota_state": "unknown", "qualification": "not_evaluated"}


def provider_status(account, *, openrouter=True, effect="allow", cli=True, observed_at=FRESH, dell=False,
                    problem=None):
    configured = [{"provider_id": "openrouter", "policy_effect": effect, "model_ids": ["openrouter/free"]}]
    if dell:
        configured.append({"provider_id": "ollama-dell", "policy_effect": "allow", "model_ids": ["gpt-oss-mac-ai:32k"]})
    return {"kind": "rootedops.opencode_provider_status", "linux_account": account, "observed_at": observed_at,
            "opencode_cli": {"installed": cli, "version": "2.0.32"},
            "configured_providers": configured,
            "providers": [{"provider_id": "openrouter", "credential_available": openrouter,
                           "credential_source": "opencode_file_reference" if openrouter else "absent",
                           "credential_reference_problem": problem, "policy_effect": effect,
                           "qualification": "not_evaluated"}]}


def accepted(*pairs):
    """Operator fresh-session acceptance records: (agent, host) pairs for each agent's pinned model."""
    catalog = reg.read_json(reg.DEFAULT_CATALOG)
    models = {a["agent_name"]: a["model"] for a in catalog["agents"]}
    out = {}
    for agent, host in pairs:
        out.setdefault(agent, {})[host] = {"fresh_session_accepted_at": FRESH, "model": models[agent]}
    return out


FREE_ACCEPTED = accepted(("ro-opencode-openrouter-free", "ai-dank"), ("ro-opencode-free", "ai-dank"))


class RegistrationTestBase(unittest.TestCase):
    def setUp(self):
        self.catalog = reg.read_json(reg.DEFAULT_CATALOG)
        self.policy = reg.read_json(reg.DEFAULT_POLICY)
        self.providers = reg.fp.load_catalog()

    def plan(self, **evidence):
        return reg.plan(self.catalog, self.policy, self.providers, reg.Evidence(**evidence), now=NOW)

    @staticmethod
    def names(rows):
        return {r["agent_name"] for r in rows}


class CatalogValidationTests(RegistrationTestBase):
    def test_repository_catalog_is_valid(self):
        self.assertEqual(reg.validate_catalog(self.catalog, self.policy, self.providers), [])

    def mutate(self, name, **changes):
        cat = copy.deepcopy(self.catalog)
        entry = next(a for a in cat["agents"] if a["agent_name"] == name)
        entry.update(changes)
        return reg.validate_catalog(cat, self.policy, self.providers)

    def test_rejects_paid_and_unprefixed_opencode_models(self):
        self.assertTrue(any("paid_model_rejected" in p for p in
                            self.mutate("ro-opencode-openrouter-free", model="openrouter/anthropic/claude-sonnet-4")))
        self.assertTrue(any("provider/model" in p for p in self.mutate("ro-opencode-openrouter-free", model="free")))
        self.assertTrue(any("differs from provider" in p for p in
                            self.mutate("ro-opencode-openrouter-free", model="groq/openai/gpt-oss-120b")))

    def test_rejects_duplicates_and_packaged_overrides(self):
        cat = copy.deepcopy(self.catalog)
        dup = copy.deepcopy(next(a for a in cat["agents"] if a["agent_name"] == "ro-opencode-openrouter-free"))
        dup["agent_name"] = "ro-openrouter-again"
        cat["agents"].append(dup)
        self.assertTrue(any("same harness and model" in p for p in
                            reg.validate_catalog(cat, self.policy, self.providers)))
        self.assertTrue(self.mutate("ro-claude-code", agent_name="polly"))
        self.assertTrue(self.mutate("ro-claude-code", agent_name="ro-claude-native-ui"))

    def test_rejects_wrong_worker_identity_and_billing(self):
        self.assertTrue(any("is not in the routing policy" in p for p in
                            self.mutate("ro-claude-code", workers=["ai-edanks/claude-native/sonnet"])))
        self.assertTrue(any("uses harness" in p for p in
                            self.mutate("ro-claude-code", workers=["ai-rooted/codex-native/default"])))
        self.assertTrue(any("cost tier" in p for p in self.mutate("ro-opencode-free", billing="subscription")))
        self.assertTrue(any("candidate host" in p for p in
                            self.mutate("ro-opencode-gemini-free", candidate_hosts=["ai-unknown"])))

    def test_rejects_unsupported_configuration(self):
        self.assertTrue(self.mutate("ro-claude-code", harness="made-up-native"))
        self.assertTrue(self.mutate("ro-claude-code", readiness="trust_me"))
        self.assertTrue(self.mutate("ro-opencode-free", max_data_classification="private"))

    def test_initial_rollout_is_claude_code_and_verified_free_opencode(self):
        initial = {a["agent_name"] for a in self.catalog["agents"] if a["picker_rollout"] == "initial"}
        self.assertEqual(initial, {"ro-claude-code", "ro-opencode-openrouter-free", "ro-opencode-gemini-free",
                                   "ro-opencode-free", "ro-opencode-openrouter-gemma-4-31b",
                                   "ro-opencode-openrouter-gemma-4-26b"})
        exact = [a for a in self.catalog["agents"] if a["agent_name"].startswith("ro-opencode-openrouter-gemma")]
        for entry in exact:  # exact pinned free models: never routers, and withheld until an acceptance exists
            self.assertFalse(entry.get("dynamic_router"))
            self.assertTrue(entry["model"].endswith(":free") and entry["requires_acceptance"])
        for entry in self.catalog["agents"]:
            if entry["agent_name"] in initial and entry["billing"] == "free":
                self.assertTrue(entry["requires_acceptance"], entry["agent_name"])
        self.assertTrue(any("requires_acceptance" in p for p in
                            self.mutate("ro-opencode-free", requires_acceptance=False)))
        self.assertTrue(any("picker_rollout_reason" in p for p in
                            self.mutate("ro-claude-code", picker_rollout="withheld")))
        self.assertTrue(any("picker_rollout must be" in p for p in
                            self.mutate("ro-claude-code", picker_rollout="later")))


class PlanTests(RegistrationTestBase):
    def test_nothing_registers_without_evidence(self):
        out = self.plan()
        self.assertEqual(out["register"], [])
        self.assertEqual(len(out["withheld"]), len(self.catalog["agents"]))

    def test_native_agent_needs_fresh_authenticated_inventory(self):
        out = self.plan(inventories=[{"resources": [native_row("ai-rooted", "claude")]}])
        row = next(r for r in out["register"] if r["agent_name"] == "ro-claude-code")
        self.assertEqual(row["ready_hosts"], ["ai-rooted"])
        host = row["hosts"][0]["facts"]
        self.assertEqual(host["allowance"], "unknown")  # unknown allowance is not available allowance
        self.assertEqual(host["qualification"], "not_evaluated")  # authenticated is not qualified
        self.assertEqual(host["available_now"], "unknown")
        exhausted = dict(native_row("ai-rooted", "claude"), quota_state="exhausted")
        out = self.plan(inventories=[{"resources": [exhausted]}])
        host = next(r for r in out["register"] if r["agent_name"] == "ro-claude-code")["hosts"][0]["facts"]
        self.assertEqual((host["allowance"], host["available_now"]), ("exhausted", "no"))
        for bad in (native_row("ai-rooted", "claude", authenticated=None),
                    native_row("ai-rooted", "claude", status="identity_mismatch"),
                    native_row("ai-rooted", "claude", observed_at="2026-12-19T09:00:00Z")):
            out = self.plan(inventories=[{"resources": [bad]}])
            self.assertIn("ro-claude-code", self.names(out["withheld"]))

    def test_evidence_from_another_account_does_not_count(self):
        out = self.plan(inventories=[{"resources": [native_row("ai-dank", "claude")]}])
        self.assertIn("ro-claude-code", self.names(out["withheld"]))

    def test_free_agent_needs_acceptance_of_its_pinned_model(self):
        out = self.plan(provider_status=[provider_status("ai-dank")])
        row = next(r for r in out["withheld"] if r["agent_name"] == "ro-opencode-openrouter-free")
        self.assertIn("fresh_session_acceptance_missing", row["hosts"][0]["reasons"] + row["hosts"][1]["reasons"])
        stale = accepted(("ro-opencode-openrouter-free", "ai-dank"))
        stale["ro-opencode-openrouter-free"]["ai-dank"]["model"] = "openrouter/other:free"
        out = self.plan(provider_status=[provider_status("ai-dank")], acceptance=stale)
        row = next(r for r in out["withheld"] if r["agent_name"] == "ro-opencode-openrouter-free")
        dank = next(h for h in row["hosts"] if h["host"] == "ai-dank")
        self.assertEqual(dank["reasons"], ["acceptance_model_differs"])

    def test_openrouter_requires_credential_enablement_and_cli_per_account(self):
        out = self.plan(provider_status=[provider_status("ai-dank")], acceptance=FREE_ACCEPTED)
        row = next(r for r in out["register"] if r["agent_name"] == "ro-opencode-openrouter-free")
        self.assertEqual(row["ready_hosts"], ["ai-dank"])
        for kwargs, reason in (({"openrouter": False}, "missing_credentials"),
                               ({"openrouter": False, "problem": "key_file_mode_too_open"}, "key_file_mode_too_open"),
                               ({"effect": "deny"}, "provider_not_enabled"),
                               ({"cli": False}, "opencode_not_installed")):
            out = self.plan(provider_status=[provider_status("ai-dank", **kwargs)], acceptance=FREE_ACCEPTED)
            row = next(r for r in out["withheld"] if r["agent_name"] == "ro-opencode-openrouter-free")
            dank = next(h for h in row["hosts"] if h["host"] == "ai-dank")
            self.assertIn(reason, dank["reasons"])

    def test_hosted_free_model_needs_only_the_cli_on_its_policy_host(self):
        out = self.plan(provider_status=[provider_status("ai-dank", openrouter=False)], acceptance=FREE_ACCEPTED)
        self.assertEqual(next(r for r in out["register"] if r["agent_name"] == "ro-opencode-free")["ready_hosts"],
                         ["ai-dank"])
        out = self.plan(provider_status=[provider_status("ai-edanks")], acceptance=FREE_ACCEPTED)  # not its host
        self.assertIn("ro-opencode-free", self.names(out["withheld"]))

    def test_antigravity_and_unpinned_codex_are_withheld(self):
        rows = [native_row(a, p) for a in ("ai-rooted", "ai-dank", "ai-edanks") for p in ("codex", "antigravity")]
        out = self.plan(inventories=[{"resources": rows}])
        withheld = {r["agent_name"]: r["reasons"] for r in out["withheld"]}
        self.assertEqual(withheld["ro-antigravity"], ["not_in_initial_rollout", "harness_ignores_spec_model"])
        self.assertEqual(withheld["ro-codex"], ["not_in_initial_rollout", "model_not_pinned"])

    def test_groq_is_ready_only_with_acceptance_and_stays_out_of_the_initial_rollout(self):
        status = provider_status("ai-dank")
        status["configured_providers"].append({"provider_id": "groq", "policy_effect": "allow",
                                               "model_ids": ["openai/gpt-oss-120b"]})
        status["providers"].append({"provider_id": "groq", "credential_available": True, "policy_effect": "allow"})
        out = self.plan(provider_status=[status])
        row = next(r for r in out["withheld"] if r["agent_name"] == "ro-opencode-groq-free")
        self.assertIn("fresh_session_acceptance_missing", next(h for h in row["hosts"] if h["host"] == "ai-dank")["reasons"])
        out = self.plan(provider_status=[status], acceptance=accepted(("ro-opencode-groq-free", "ai-dank")))
        row = next(r for r in out["withheld"] if r["agent_name"] == "ro-opencode-groq-free")
        self.assertEqual((row["reasons"], row["ready_hosts"]), (["not_in_initial_rollout"], ["ai-dank"]))

    def test_dell_needs_healthy_resource_with_the_model_and_stays_withheld_until_qualified(self):
        status = provider_status("ai-dank", dell=True)
        healthy = {"dell-ollama": {"observed_at": FRESH, "healthy": True, "models": ["gpt-oss-mac-ai:32k"]}}
        out = self.plan(provider_status=[status], local_health=healthy)
        row = next(r for r in out["withheld"] if r["agent_name"] == "ro-opencode-dell-local")
        self.assertEqual((row["reasons"], row["ready_hosts"]), (["not_in_initial_rollout"], ["ai-dank"]))
        for health in ({"dell-ollama": dict(healthy["dell-ollama"], healthy=False)},
                       {"dell-ollama": dict(healthy["dell-ollama"], models=["other:7b"])}, {}):
            out = self.plan(provider_status=[status], local_health=health)
            row = next(r for r in out["withheld"] if r["agent_name"] == "ro-opencode-dell-local")
            self.assertEqual(row["ready_hosts"], [])

    def test_provider_status_must_name_one_account(self):
        with self.assertRaises(reg.RegistrationError):
            reg.Evidence(provider_status=[dict(provider_status("ai-dank"), linux_account=None)])
        with self.assertRaises(reg.RegistrationError):
            reg.Evidence(provider_status=[provider_status("ai-dank"), provider_status("ai-dank")])
        with self.assertRaises(reg.RegistrationError):
            reg.Evidence(provider_status=[{"providers": []}])


class RenderTests(RegistrationTestBase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "agents"
        self.plan_doc = self.plan(inventories=[{"resources": [native_row("ai-rooted", "claude")]}],
                                  provider_status=[provider_status("ai-dank")], acceptance=FREE_ACCEPTED)

    def tearDown(self):
        self.tmp.cleanup()

    def render(self, plan_doc=None):
        plan_doc = plan_doc or self.plan_doc
        files = reg.build_files(self.catalog, plan_doc)
        return reg.write_directory(self.out, files, reg.manifest_for(files, plan_doc, {}))

    def test_spec_pins_harness_model_without_spawn_or_bypass(self):
        entry = next(a for a in self.catalog["agents"] if a["agent_name"] == "ro-opencode-openrouter-free")
        spec = reg.render_spec(entry, ["ai-dank"])
        self.assertEqual(spec["name"], "ro-opencode-openrouter-free")
        self.assertEqual(spec["executor"], {"harness": "opencode-native", "model": "openrouter/openrouter/free"})
        self.assertFalse(spec["spawn"])
        self.assertNotIn("permission_mode", json.dumps(spec))
        self.assertIn("ai-dank", spec["description"])
        self.assertIn("public data only", spec["description"])
        self.assertEqual(json.loads(reg.spec_bytes(spec)), spec)

    def test_render_is_idempotent_and_backs_up_changes(self):
        first = self.render()
        self.assertTrue(first["changed"])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()),
                         ["manifest.json", "ro-claude-code.yaml", "ro-opencode-free.yaml",
                          "ro-opencode-openrouter-free.yaml"])
        for p in self.out.iterdir():
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o644)
        self.assertFalse(self.render()["changed"])
        self.assertEqual(reg.verify_directory(self.out), [])
        fewer = self.plan(inventories=[{"resources": [native_row("ai-rooted", "claude")]}])
        second = self.render(fewer)
        self.assertTrue(second["changed"])
        backup = Path(second["backup_path"])
        self.assertEqual(stat.S_IMODE(backup.parent.stat().st_mode), 0o700)
        self.assertFalse((self.out / "ro-opencode-openrouter-free.yaml").exists())
        restored = reg.rollback(self.out, backup)
        self.assertTrue(restored["changed"])
        self.assertTrue((self.out / "ro-opencode-openrouter-free.yaml").exists())
        self.assertEqual(reg.verify_directory(self.out), [])

    def test_refuses_to_replace_unmanaged_files(self):
        self.out.mkdir()
        (self.out / "house.yaml").write_text("name: house\n")
        with self.assertRaises(reg.RegistrationError) as ctx:
            self.render()
        self.assertEqual(ctx.exception.code, "unmanaged_files")
        self.assertTrue((self.out / "house.yaml").exists())

    def test_refuses_foreign_manifest_and_detects_tampering(self):
        self.render()
        spec = self.out / "ro-claude-code.yaml"
        spec.write_text(spec.read_text().replace("sonnet", "opus"))
        self.assertTrue(any("differs" in p for p in reg.verify_directory(self.out)))
        (self.out / "manifest.json").write_text(json.dumps({"kind": "other"}))
        with self.assertRaises(reg.RegistrationError):
            self.render()

    def test_env_value_lists_container_paths(self):
        self.render()
        manifest = reg.read_json(self.out / "manifest.json")
        self.assertEqual(reg.env_value(manifest, "/etc/omnigent/agents").split(os.pathsep),
                         ["/etc/omnigent/agents/ro-claude-code.yaml",
                          "/etc/omnigent/agents/ro-opencode-free.yaml",
                          "/etc/omnigent/agents/ro-opencode-openrouter-free.yaml"])

    def test_cli_plan_and_dry_run_never_write(self):
        inv = Path(self.tmp.name) / "inv.json"
        inv.write_text(json.dumps({"resources": [native_row("ai-rooted", "claude", observed_at=reg.utc_now())]}))
        out = io.StringIO()
        with patch("sys.stdout", out):
            rc = reg.main(["render", "--inventory", str(inv), "--out", str(self.out), "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertFalse(self.out.exists())
        self.assertIn("ro-claude-code.yaml", json.loads(out.getvalue())["specs"])


HOST_DANK = "a" * 32
HOST_ROOTED = "b" * 32


class SessionPreflightTests(RegistrationTestBase):
    """A picker-launched session is verified before any task or repository context is sent."""

    def setUp(self):
        super().setUp()
        self.policy = copy.deepcopy(self.policy)
        for host in self.policy["hosts"]:
            host["omnigent_host_id"] = {"ai-dank": HOST_DANK, "ai-rooted": HOST_ROOTED}.get(host["host_name"])
        plan_doc = self.plan(inventories=[{"resources": [native_row("ai-rooted", "claude")]}],
                             provider_status=[provider_status("ai-dank")], acceptance=FREE_ACCEPTED)
        files = reg.build_files(self.catalog, plan_doc)
        self.manifest = reg.manifest_for(files, plan_doc, {})
        self.discovery = {
            "hosts": [{"host_id": HOST_DANK, "name": "ai-dank"}, {"host_id": HOST_ROOTED, "name": "ai-rooted"}],
            "agents": [{"id": "ag_or", "name": "ro-opencode-openrouter-free", "harness": "opencode-native",
                        "builtin": True},
                       {"id": "ag_cc", "name": "ro-claude-code", "harness": "claude-native", "builtin": True},
                       {"id": "ag_stock", "name": "opencode-native-ui", "harness": "opencode-native",
                        "builtin": True}]}

    def snap(self, **kw):
        base = {"id": "conv_1", "agent_id": "ag_or", "host_id": HOST_DANK, "model_override": None,
                "llm_model": None, "model_options": {"models": [{"id": "openrouter/openrouter/free"},
                                                                {"id": "opencode/big-pickle"}]}}
        base.update(kw)
        return base

    def check(self, **kw):
        return reg.check_session(self.snap(**kw), self.discovery, self.manifest, self.policy)

    def test_verified_on_registered_host_and_pinned_model(self):
        out = self.check()
        self.assertEqual(out["status"], "verified", out)
        self.assertEqual((out["host_name"], out["linux_account"]), ("ai-dank", "ai-dank"))
        self.assertEqual(out["intended_model"], "openrouter/openrouter/free")

    def test_wrong_execution_identity_is_refused(self):
        self.assertIn("host_not_registered_for_agent", self.check(host_id=HOST_ROOTED)["reasons"])
        self.assertIn("host_not_pinned_in_policy", self.check(host_id="c" * 32)["reasons"])
        self.discovery["hosts"][0]["name"] = "ai-rooted"
        self.assertIn("host_identity_unconfirmed", self.check()["reasons"])

    def test_wrong_provider_or_model_is_refused(self):
        self.assertIn("session_model_override_differs",
                      self.check(model_override="opencode/big-pickle")["reasons"])
        out = self.check(model_options={"models": [{"id": "opencode/big-pickle"}]})
        self.assertEqual(out["status"], "refused")
        self.assertIn("model_mismatch", out["reasons"])
        self.assertEqual(self.check(model_options=None)["status"], "pending")

    def test_session_that_already_ran_inference_is_refused(self):
        self.assertIn("inference_already_ran", self.check(llm_model="opencode/big-pickle")["reasons"])
        self.assertIn("inference_already_ran", self.check(turn_count=1)["reasons"])

    def test_unregistered_or_stock_agent_is_refused(self):
        self.assertEqual(self.check(agent_id="ag_stock")["reasons"], ["agent_not_registered_pinned_agent"])
        self.assertEqual(self.check(agent_id="missing")["status"], "refused")


class SessionPreflightCliTests(SessionPreflightTests):
    """F1: the CLI loads private host IDs through the routing loader (--hosts-file)."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        files = reg.build_files(self.catalog, self.plan(inventories=[{"resources": [native_row("ai-rooted", "claude")]}],
                                                        provider_status=[provider_status("ai-dank")],
                                                        acceptance=FREE_ACCEPTED))
        self.dir = base / "active"
        reg.write_directory(self.dir, files, self.manifest)
        self.session, self.disc, self.hosts = base / "session.json", base / "discovery.json", base / "hosts.json"
        self.session.write_text(json.dumps(self.snap()))
        self.disc.write_text(json.dumps(self.discovery))
        self.hosts.write_text(json.dumps({"ai-dank": HOST_DANK, "ai-rooted": HOST_ROOTED}))

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdout", out), patch("sys.stderr", err):
            rc = reg.main(["check-session", "--dir", str(self.dir), "--session", str(self.session),
                           "--discovery", str(self.disc), *extra])
        return rc, json.loads(out.getvalue() or err.getvalue())

    def test_tracked_policy_alone_has_no_host_ids_and_refuses(self):
        rc, out = self.run_cli()
        self.assertEqual((rc, out["status"]), (3, "refused"))
        self.assertIn("host_not_pinned_in_policy", out["reasons"])

    def test_private_hosts_file_verifies_the_session(self):
        rc, out = self.run_cli("--hosts-file", str(self.hosts))
        self.assertEqual((rc, out["status"], out["host_name"]), (0, "verified", "ai-dank"), out)

    def test_hosts_file_naming_another_host_id_refuses(self):
        self.hosts.write_text(json.dumps({"ai-dank": "c" * 32}))
        rc, out = self.run_cli("--hosts-file", str(self.hosts))
        self.assertEqual(rc, 3)
        self.assertIn("host_not_pinned_in_policy", out["reasons"])

    def test_malformed_or_missing_hosts_file_fails_closed(self):
        self.hosts.write_text(json.dumps({"ai-dank": "not a host id"}))
        rc, out = self.run_cli("--hosts-file", str(self.hosts))
        self.assertEqual((rc, out["error"]), (2, "policy_invalid"))
        rc, out = self.run_cli("--hosts-file", str(self.hosts) + ".missing")
        self.assertEqual((rc, out["error"]), (2, "policy_invalid"))


ROSTER_NAMES = ["claude-native-ui", "house-agent", "opencode-native-ui", "polly"]


def discovery_doc(extra=()):
    agents = [{"id": f"id-{n}", "name": n, "harness": "x", "builtin": True} for n in ROSTER_NAMES]
    agents += [{"id": "id-user", "name": "my-own-agent", "builtin": False},
               {"id": "id-ro", "name": "ro-claude-code", "builtin": True}, *extra]
    return {"kind": "rootedops.omnigent_discovery", "omnigent_version": "0.24.0", "observed_at": FRESH,
            "server": "https://omnigent.example", "agents": agents}


class ActiveConfigurationTests(RegistrationTestBase):
    """Staged definitions are separate from the active server configuration; withdrawal keeps rows hidden."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.staged, self.active = base / "staged", base / "active"
        self.roster = reg.roster_from_discovery(discovery_doc())
        self.render(self.plan(inventories=[{"resources": [native_row("ai-rooted", "claude")]}],
                              provider_status=[provider_status("ai-dank")], acceptance=FREE_ACCEPTED))

    def tearDown(self):
        self.tmp.cleanup()

    def render(self, plan_doc):
        files = reg.build_files(self.catalog, plan_doc)
        return reg.write_directory(self.staged, files, reg.manifest_for(files, plan_doc, {}))

    def server_env(self):
        return reg.parse_server_env((self.active / reg.SERVER_ENV).read_text())

    def test_roster_keeps_packaged_and_operator_agents_only(self):
        self.assertEqual(self.roster["names"], ROSTER_NAMES)
        for bad in ({"kind": "other"}, dict(discovery_doc(), omnigent_version="0.26.0")):
            with self.assertRaises(reg.RegistrationError):
                reg.roster_from_discovery(bad)
        empty = dict(discovery_doc(), agents=[{"name": "ro-x", "builtin": True}])
        with self.assertRaises(reg.RegistrationError) as ctx:
            reg.roster_from_discovery(empty)
        self.assertEqual(ctx.exception.facts["problems"], ["roster_empty"])

    def test_activate_writes_server_env_with_agents_and_roster(self):
        self.assertTrue(reg.activate(self.staged, self.active, self.roster)["changed"])
        self.assertEqual(reg.verify_directory(self.active, role="active"), [])
        env = self.server_env()
        self.assertEqual(env["OMNIGENT_SEEDED_AGENTS"], ",".join(ROSTER_NAMES))
        self.assertEqual(env["OMNIGENT_BUILTIN_AGENT_DIRS"].split(os.pathsep),
                         ["/etc/omnigent/agents/ro-claude-code.yaml", "/etc/omnigent/agents/ro-opencode-free.yaml",
                          "/etc/omnigent/agents/ro-opencode-openrouter-free.yaml"])
        self.assertFalse(reg.activate(self.staged, self.active, self.roster)["changed"])  # idempotent
        self.assertEqual(reg.verify_directory(self.staged, role="staged"), [])  # staging untouched

    def test_activation_needs_a_verified_staged_directory_and_a_usable_roster(self):
        with self.assertRaises(reg.RegistrationError) as ctx:
            reg.activate(self.staged, self.staged, self.roster)
        self.assertEqual(ctx.exception.code, "staged_is_active")
        for roster in (dict(self.roster, names=[]), dict(self.roster, names=["polly", "ro-claude-code"]),
                       dict(self.roster, kind="other"), dict(self.roster, omnigent_version="0.26.0")):
            with self.assertRaises(reg.RegistrationError):
                reg.activate(self.staged, self.active, roster)
        self.assertFalse(self.active.exists())
        spec = self.staged / "ro-claude-code.yaml"
        spec.write_text(spec.read_text().replace("sonnet", "opus"))
        with self.assertRaises(reg.RegistrationError) as ctx:
            reg.activate(self.staged, self.active, self.roster)
        self.assertEqual(ctx.exception.code, "staged_invalid")
        self.assertFalse(self.active.exists())

    def test_dry_run_changes_nothing(self):
        out = reg.activate(self.staged, self.active, self.roster, dry_run=True)
        self.assertTrue(out["dry_run"])
        self.assertFalse(self.active.exists())

    def test_render_refuses_to_write_the_active_directory(self):
        reg.activate(self.staged, self.active, self.roster)
        inv = Path(self.tmp.name) / "inv.json"
        inv.write_text(json.dumps({"resources": [native_row("ai-rooted", "claude", observed_at=reg.utc_now())]}))
        err = io.StringIO()
        with patch("sys.stdout", io.StringIO()), patch("sys.stderr", err):
            rc = reg.main(["render", "--inventory", str(inv), "--out", str(self.active)])
        self.assertEqual((rc, json.loads(err.getvalue())["error"]), (2, "active_directory_refused"))
        self.assertEqual(reg.verify_directory(self.active, role="active"), [])

    def test_withdraw_one_agent_keeps_roster_and_other_agents(self):
        reg.activate(self.staged, self.active, self.roster)
        out = reg.withdraw(self.active, ["ro-opencode-openrouter-free"])
        self.assertEqual(out["withdrawn_now"], ["ro-opencode-openrouter-free"])
        self.assertTrue(out["changed"])
        env = self.server_env()
        self.assertNotIn("ro-opencode-openrouter-free", env["OMNIGENT_BUILTIN_AGENT_DIRS"])
        self.assertIn("ro-claude-code", env["OMNIGENT_BUILTIN_AGENT_DIRS"])
        self.assertEqual(env["OMNIGENT_SEEDED_AGENTS"], ",".join(ROSTER_NAMES))  # rows stay hidden
        self.assertFalse((self.active / "ro-opencode-openrouter-free.yaml").exists())
        self.assertFalse(reg.withdraw(self.active, ["ro-opencode-openrouter-free"])["changed"])  # repeatable
        with self.assertRaises(reg.RegistrationError) as ctx:
            reg.withdraw(self.active, ["polly"])
        self.assertEqual(ctx.exception.code, "agent_not_managed")
        # Restore: roll back to the backup taken by the withdrawal.
        restored = reg.rollback(self.active, out["backup_path"])
        self.assertTrue(restored["changed"])
        self.assertIn("ro-opencode-openrouter-free", self.server_env()["OMNIGENT_BUILTIN_AGENT_DIRS"])
        self.assertEqual(reg.verify_directory(self.active, role="active"), [])

    def test_withdraw_all_is_the_feature_rollback(self):
        reg.activate(self.staged, self.active, self.roster)
        out = reg.withdraw(self.active, withdraw_all=True)
        self.assertEqual(out["remaining"], [])
        env = self.server_env()
        self.assertEqual(env["OMNIGENT_BUILTIN_AGENT_DIRS"], "")
        self.assertEqual(env["OMNIGENT_SEEDED_AGENTS"], ",".join(ROSTER_NAMES))
        self.assertEqual(reg.verify_directory(self.active, role="active"), [])

    def test_reactivation_restores_a_withdrawn_agent_and_records_dropped_ones(self):
        reg.activate(self.staged, self.active, self.roster)
        reg.withdraw(self.active, ["ro-opencode-free"])
        manifest = reg.read_json(self.active / reg.MANIFEST)
        self.assertEqual(manifest["withdrawn"], ["ro-opencode-free"])
        self.render(self.plan(inventories=[{"resources": [native_row("ai-rooted", "claude")]}],
                              provider_status=[provider_status("ai-dank", openrouter=False)],
                              acceptance=FREE_ACCEPTED))
        reg.activate(self.staged, self.active, self.roster)
        manifest = reg.read_json(self.active / reg.MANIFEST)
        self.assertEqual([a["agent_name"] for a in manifest["agents"]], ["ro-claude-code", "ro-opencode-free"])
        self.assertEqual(manifest["withdrawn"], ["ro-opencode-openrouter-free"])

    def test_rollback_refuses_a_backup_of_the_other_role(self):
        reg.activate(self.staged, self.active, self.roster)
        with self.assertRaises(reg.RegistrationError) as ctx:
            reg.rollback(self.active, self.staged)
        self.assertEqual(ctx.exception.code, "backup_role_differs")

    def test_tampered_server_env_fails_verification(self):
        reg.activate(self.staged, self.active, self.roster)
        env = self.active / reg.SERVER_ENV
        env.chmod(0o644)
        env.write_text(env.read_text().replace(",polly", ""))
        self.assertTrue(any("differs" in p for p in reg.verify_directory(self.active)))


def _pinned_omnigent_python():
    candidate = os.environ.get("ROOTEDOPS_OMNIGENT_PYTHON") or \
        str(Path.home() / ".local/opt/omnigent-v0.24.0/bin/python")
    return candidate if os.access(candidate, os.X_OK) else None


@unittest.skipUnless(_pinned_omnigent_python(), "pinned Omnigent 0.24.0 Python is not installed here")
class PinnedOmnigentSeedingTests(unittest.TestCase):
    """Run the recovered seeding probe against the installed Omnigent 0.24.0 (no server, network or provider)."""

    @classmethod
    def setUpClass(cls):
        python = _pinned_omnigent_python()
        version = subprocess.run([python, "-I", "-c", "import importlib.metadata as m;print(m.version('omnigent'))"],
                                 capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
        if version.stdout.strip() != reg.OMNIGENT_VERSION:
            raise unittest.SkipTest("installed Omnigent is not " + reg.OMNIGENT_VERSION)
        cls.tmp = tempfile.TemporaryDirectory()
        proc = subprocess.run([python, "-I", str(ROOT / "tests/fixtures/omnigent_seeding_probe.py"),
                               str(Path(cls.tmp.name) / "work")], capture_output=True, text=True, timeout=300,
                              env={"PATH": "/usr/bin:/bin"})
        if proc.returncode:
            raise AssertionError(proc.stderr[-2000:])
        cls.out = json.loads(proc.stdout)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def ro(self, key):
        return [n for n in self.out[key] if n.startswith("ro-")]

    def test_withdrawal_without_roster_leaves_a_stale_row(self):
        self.assertEqual(self.ro("registered"), ["ro-claude", "ro-oc"])
        self.assertEqual(self.ro("withdrawn_without_allowlist"), ["ro-claude", "ro-oc"])

    def test_roster_allowlist_hides_withdrawn_row_and_keeps_everything_else(self):
        self.assertEqual(self.ro("withdrawn_with_roster"), ["ro-claude"])
        self.assertEqual(self.out["suppressed_with_roster"], ["ro-oc"])
        others = [n for n in self.out["baseline_with_operator_agent"]]
        self.assertEqual([n for n in self.out["withdrawn_with_roster"] if not n.startswith("ro-")], others)
        self.assertTrue(self.out["restart_stable"])

    def test_hidden_row_survives_for_existing_conversations_and_cannot_be_deleted(self):
        self.assertTrue(self.out["row_survives_when_hidden"])
        self.assertEqual(self.out["get_hidden_agent_by_id_status"], 200)
        self.assertNotIn(self.out["delete_server_agent_status"], (200, 204))

    def test_reregistration_reuses_the_row_and_refreshes_its_spec(self):
        self.assertEqual(self.ro("reregistered"), ["ro-claude", "ro-oc"])
        self.assertTrue(self.out["reregistered_same_id"])
        self.assertTrue(self.out["reregistered_bundle_refreshed"])

    def test_empty_allowlist_would_hide_every_packaged_agent(self):
        self.assertEqual(self.out["empty_allowlist"], ["ro-claude", "ro-oc"])

    def test_withdraw_all_matches_the_generated_server_env(self):
        # withdraw --all writes an empty agent list and keeps the roster: no ro- row stays offered.
        self.assertEqual(self.ro("withdraw_all_empty_dirs_with_roster"), [])
        self.assertEqual(self.out["withdraw_all_empty_dirs_with_roster"],
                         self.out["rollback_keys_cleared_with_roster"])
        # Clearing the roster too re-exposes the stale rows: the rollback must keep it.
        self.assertEqual(self.ro("rollback_everything_cleared"), ["ro-claude", "ro-oc"])


class DiscoveryCompatibilityTests(unittest.TestCase):
    def test_pinned_agents_do_not_make_native_wrappers_ambiguous(self):
        client = _load("ai_worker_omnigent_client_compat", "scripts/ai_worker_omnigent_client.py")
        agents = [{"id": "w_oc", "name": "opencode-native-ui", "harness": "opencode-native", "builtin": True},
                  {"id": "p_or", "name": "ro-opencode-openrouter-free", "harness": "opencode-native", "builtin": True},
                  {"id": "p_free", "name": "ro-opencode-free", "harness": "opencode-native", "builtin": True},
                  {"id": "w_cc", "name": "claude-native-ui", "harness": "claude-native", "builtin": True},
                  {"id": "p_cc", "name": "ro-claude-code", "harness": "claude-native", "builtin": True}]
        self.assertEqual(client.native_agents(agents), {"opencode-native": "w_oc", "claude-native": "w_cc"})
        self.assertEqual(set(client.pinned_agents(agents)),
                         {"ro-opencode-openrouter-free", "ro-opencode-free", "ro-claude-code"})


if __name__ == "__main__":
    unittest.main()
