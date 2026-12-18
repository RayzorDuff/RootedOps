import copy
import datetime as dt
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import unittest.mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("routing", ROOT / "scripts" / "ai_worker_routing.py")
routing = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(routing)

NOW = dt.datetime(2026, 12, 18, 20, 0, tzinfo=dt.timezone.utc)
PROBE = "a" * 64
PROFILES = {"ai-rooted": ("codex", "antigravity", "claude"), "ai-dank": ("codex", "antigravity", "opencode")}
DOMAIN_ROOTED_CODEX = "1" * 64
DOMAIN_GOOGLE = "2" * 64  # one Google account observed from two hosts
DOMAIN_TEAM = "3" * 64
DOMAIN_DANK_CODEX = "4" * 64
ACCEPTED = "native_accepted"


def at(minutes_ago):
    return (NOW - dt.timedelta(minutes=minutes_ago)).isoformat()


def policy():
    return routing.validate_policy({
        "schema_version": 1,
        "accepted_probe_sha256": [PROBE],
        "required_qualification": ACCEPTED,
        "freshness_seconds": {"default": 900, "local": 300},
        "scoring": {
            "cost_preference": {"local": 30, "free": 30, "subscription": 12, "premium": 0, "metered": 0},
            "urgent_cost_damping": 0.5, "headroom": 20,
            "overqualification_penalty": {"subscription": 4, "premium": 10},
            "speed": {"low": 0, "normal": 4, "high": 20}, "sponsor_preference": 6,
            "premium_reserve_fraction": 0.3, "minimum_remaining_floor": 0.05,
            "default_fraction_per_hour": {"local": 0, "free": 0.1, "subscription": 0.08,
                                          "premium": 0.15, "metered": 1},
        },
        "sponsors": {
            "rooted": {"beneficiaries": ["rooted-psyche", "rootedops-shared-rooted-psyche"],
                       "primary_beneficiaries": ["rooted-psyche"]},
            "dank": {"beneficiaries": ["dank-mushrooms", "rootedops-shared-rooted-psyche"],
                     "primary_beneficiaries": ["dank-mushrooms"]},
        },
        "hosts": [
            {"host_name": "ai-rooted", "linux_account": "ai-rooted", "sponsor": "rooted",
             "omnigent_host_id": "e" * 32},
            {"host_name": "ai-dank", "linux_account": "ai-dank", "sponsor": "dank"},
        ],
        "workers": [
            {"worker_id": "rooted/claude-opus", "host_name": "ai-rooted", "provider": "claude",
             "harness": "claude-native", "model": "opus", "cost_tier": "premium", "allowance": "observed",
             "quota_groups": ["team"], "strength": 4, "speed": 2, "context_window": 200000,
             "capabilities": {"text": ACCEPTED, "workspace-write": ACCEPTED}},
            {"worker_id": "rooted/codex", "host_name": "ai-rooted", "provider": "codex",
             "harness": "codex-native", "model": None, "cost_tier": "subscription", "allowance": "observed",
             "quota_groups": ["codex"], "strength": 3, "speed": 2, "context_window": 128000,
             "capabilities": {"text": ACCEPTED, "workspace-write": ACCEPTED}},
            {"worker_id": "rooted/agy", "host_name": "ai-rooted", "provider": "antigravity",
             "harness": "antigravity-native", "model": "gemini-high", "cost_tier": "subscription",
             "allowance": "observed", "quota_groups": ["Gemini Models"], "strength": 3, "speed": 2,
             "context_window": 128000, "capabilities": {"text": ACCEPTED}},
            {"worker_id": "dank/agy", "host_name": "ai-dank", "provider": "antigravity",
             "harness": "antigravity-native", "model": "gemini-high", "cost_tier": "subscription",
             "allowance": "observed", "quota_groups": ["Gemini Models"], "strength": 3, "speed": 2,
             "context_window": 128000, "capabilities": {"text": ACCEPTED}},
            {"worker_id": "dank/codex-unqualified", "host_name": "ai-dank", "provider": "codex",
             "harness": "codex-native", "model": None, "cost_tier": "subscription", "allowance": "observed",
             "quota_groups": ["codex"], "strength": 3, "speed": 2, "context_window": 128000,
             "capabilities": {"text": "source_reviewed"}},
            {"worker_id": "dank/local-dell", "host_name": "ai-dank", "provider": "ollama-dell",
             "harness": "opencode-native", "model": "gpt-oss:32k", "cost_tier": "local", "allowance": "local",
             "organization_restricted": False, "strength": 2, "speed": 1, "context_window": 32768,
             "max_session_minutes": 120, "capabilities": {"text": ACCEPTED}},
            {"worker_id": "dank/opencode-free", "host_name": "ai-dank", "provider": "opencode",
             "harness": "opencode-native", "model": "opencode/free", "cost_tier": "free",
             "allowance": "undeclared", "organization_restricted": False, "strength": 2, "speed": 2,
             "context_window": 32768, "capabilities": {"text": ACCEPTED}},
            {"worker_id": "planned/openrouter", "host_name": None, "provider": "openrouter-free",
             "harness": "opencode-native", "cost_tier": "free", "allowance": "undeclared",
             "organization_restricted": False, "status": "planned", "strength": 2,
             "context_window": 32768, "capabilities": {}},
        ],
    })


def window(fraction, reset=None, name="weekly"):
    return {"window": name, "remaining_fraction": fraction, "reset_at": reset}


def resource(account, provider, *, domain, groups, minutes_ago=1, authenticated=True, status="ok", models=None):
    return {"resource_id": f"{account}-{provider}", "linux_account": account, "provider": provider,
            "observed_at": at(minutes_ago), "authenticated": authenticated, "plan": None,
            "quota_domain": domain, "quota_state": "available", "quota_groups": groups,
            "model_ids": models, "qualification": "not_evaluated", "status": status, "source": "fixture"}


def group(gid, *fractions, state=None):
    windows = [window(f, name=f"w{i}") for i, f in enumerate(fractions)]
    return {"id": gid, "state": state or ("exhausted" if 0 in fractions else "available"), "windows": windows}


def envelope(host, account, resources, *, host_id=None, probe=PROBE, collected=1):
    return {"schema_version": 1, "kind": routing.OBSERVATION_KIND,
            "binding": {"omnigent_host_id": host_id or ("e" * 32 if host == "ai-rooted" else "d" * 32),
                        "omnigent_host_name": host, "linux_account": account, "probe_sha256": probe,
                        "collected_by": "runner-self", "collected_at": at(collected)},
            "snapshot": {"schema_version": 1, "observed_at": at(collected), "resources": resources}}


def healthy_fleet(**overrides):
    rooted = [
        resource("ai-rooted", "claude", domain=DOMAIN_TEAM, groups=[group("team", 0.9, 0.8)]),
        resource("ai-rooted", "codex", domain=DOMAIN_ROOTED_CODEX, groups=[group("codex", 0.7, 0.6)]),
        resource("ai-rooted", "antigravity", domain=DOMAIN_GOOGLE, groups=[group("Gemini Models", 0.5)],
                 models=["gemini-high"]),
    ]
    dank = [
        resource("ai-dank", "antigravity", domain=DOMAIN_GOOGLE, groups=[group("Gemini Models", 0.5)],
                 models=["gemini-high"]),
        resource("ai-dank", "codex", domain=DOMAIN_DANK_CODEX, groups=[group("codex", 1)]),
        resource("ai-dank", "opencode", domain=None, groups=[]),
    ]
    for key, value in overrides.items():
        for row in rooted + dank:
            if f"{row['linux_account']}/{row['provider']}" == key.replace("__", "/").replace("_", "-", 1):
                row.update(value)
    return [envelope("ai-rooted", "ai-rooted", rooted), envelope("ai-dank", "ai-dank", dank)]


def run(tasks, envelopes=None, *, local_health=None, failures=(), reservations=None, pol=None):
    pol = pol or policy()
    state = routing.ingest(envelopes if envelopes is not None else healthy_fleet(), pol, now=NOW,
                           profiles=PROFILES)
    state["local_health"] = local_health or {}
    return routing.recommend(tasks if isinstance(tasks, list) else [tasks], pol, state,
                             failures=failures, reservations=reservations, now=NOW)


def task(**kw):
    base = {"task_id": "t1", "beneficiary": "rooted-psyche", "capabilities": ["text"],
            "complexity": "routine", "urgency": "normal", "expected_minutes": 30, "context_tokens": 16000}
    base.update(kw)
    return base


def codes(result, worker_id):
    for item in result["rejected"]:
        if item["worker_id"] == worker_id:
            return [r["code"] for r in item["reasons"]]
    return None


class IngestionTests(unittest.TestCase):
    def test_accepts_bound_observations(self):
        state = routing.ingest(healthy_fleet(), policy(), now=NOW, profiles=PROFILES)
        self.assertEqual(state["rejected"], [])
        self.assertIn(("ai-rooted", "claude"), state["resources"])
        self.assertEqual(state["resources"][("ai-rooted", "claude")]["omnigent_host_id"], "e" * 32)
        self.assertEqual([w["code"] for w in state["warnings"]], ["host_id_unpinned"])

    def rejected_codes(self, env):
        state = routing.ingest([env], policy(), now=NOW, profiles=PROFILES)
        self.assertEqual(state["resources"], {})
        return [r["code"] for item in state["rejected"] for r in item["reasons"]]

    def test_rejects_unbound_or_mismatched_identity(self):
        good = healthy_fleet()[0]
        cases = {
            "host_identity_mismatch": dict(good, binding=dict(good["binding"], omnigent_host_id="f" * 32)),
            "account_binding_mismatch": dict(good, binding=dict(good["binding"], linux_account="ai-dank")),
            "host_unknown": dict(good, binding=dict(good["binding"], omnigent_host_name="laptop")),
            "probe_revision_unaccepted": dict(good, binding=dict(good["binding"], probe_sha256="b" * 64)),
            "observation_time_invalid": dict(good, binding=dict(good["binding"],
                                                                collected_at=(NOW + dt.timedelta(hours=1)).isoformat())),
            "observation_schema": {"kind": "arbitrary task stdout"},
        }
        for code, env in cases.items():
            with self.subTest(code=code):
                self.assertIn(code, self.rejected_codes(env))

    def test_rejects_identity_disclosure(self):
        env = copy.deepcopy(healthy_fleet()[0])
        env["snapshot"]["resources"][0]["email"] = "private@example.org"
        self.assertIn("identity_disclosed", self.rejected_codes(env))

    def test_rejects_resource_for_another_account_or_unprofiled_provider(self):
        env = copy.deepcopy(healthy_fleet()[1])
        env["snapshot"]["resources"].append(resource("ai-rooted", "claude", domain=DOMAIN_TEAM, groups=[]))
        env["snapshot"]["resources"].append(resource("ai-dank", "claude", domain=DOMAIN_TEAM, groups=[]))
        state = routing.ingest([env], policy(), now=NOW, profiles=PROFILES)
        found = [r["code"] for item in state["rejected"] for r in item["reasons"]]
        self.assertEqual(sorted(found), ["provider_not_profiled", "resource_account_mismatch"])
        self.assertIn(("ai-dank", "antigravity"), state["resources"])


class RecommendationTests(unittest.TestCase):
    def test_available_resource_recommended_with_explanation_and_contract(self):
        result = run(task(repository="RayzorDuff/RootedOps"))[0]
        self.assertEqual(result["decision"], "recommended")
        rec = result["recommendation"]
        self.assertEqual(rec["worker_id"], "rooted/codex")
        self.assertFalse(result["dispatch"]["authorized"])
        self.assertEqual(result["mode"], "dry_run")
        session = rec["omnigent_session"]
        self.assertEqual(session["host_id"], "e" * 32)
        self.assertEqual(session["harness_override"], "codex-native")
        self.assertEqual(session["host_type"], "external")
        self.assertIsNone(session["workspace"])
        self.assertEqual(session["git"]["branch_name"], "omnigent/t1")
        self.assertEqual(rec["workspace_request"]["owner_linux_account"], "ai-rooted")
        self.assertFalse(rec["workspace_request"]["provisioned"])
        self.assertAlmostEqual(sum(t["value"] for t in rec["score_terms"]), rec["score"], places=6)
        self.assertTrue(all(t["explanation"] for t in rec["score_terms"]))
        self.assertIn("planned/openrouter", [r["worker_id"] for r in result["rejected"]])
        self.assertEqual(codes(result, "planned/openrouter"), ["worker_not_active", "host_unassigned"])

    def test_deterministic(self):
        first = json.dumps(run([task(), task(task_id="t2")]), sort_keys=True)
        second = json.dumps(run([task(), task(task_id="t2")]), sort_keys=True)
        self.assertEqual(first, second)

    def test_exhausted_window_rejected_even_if_other_window_available(self):
        fleet = healthy_fleet(**{"ai-rooted__codex": {"quota_groups": [group("codex", 1, 0)]}})
        result = run(task(), fleet)[0]
        self.assertIn("allowance_exhausted", codes(result, "rooted/codex"))
        self.assertNotEqual(result["recommendation"]["worker_id"], "rooted/codex")

    def test_provider_block_rejected(self):
        fleet = healthy_fleet(**{"ai-rooted__codex": {"quota_state": "blocked"}})
        self.assertIn("allowance_blocked", codes(run(task(), fleet)[0], "rooted/codex"))

    def test_unknown_allowance_is_never_unlimited(self):
        fleet = healthy_fleet(**{"ai-rooted__codex": {"quota_groups": [group("codex", None, 0.9)]}})
        result = run(task(), fleet)[0]
        self.assertIn("allowance_unknown", codes(result, "rooted/codex"))
        # A free resource with no allowance interface is also refused automatically.
        self.assertIn("allowance_unknown", codes(result, "dank/opencode-free"))
        missing = healthy_fleet(**{"ai-rooted__claude": {"quota_groups": []}})
        self.assertIn("quota_group_unobserved", codes(run(task(), missing)[0], "rooted/claude-opus"))
        no_domain = healthy_fleet(**{"ai-rooted__codex": {"quota_domain": None}})
        self.assertIn("allowance_unknown", codes(run(task(), no_domain)[0], "rooted/codex"))

    def test_stale_and_unauthenticated_observations_rejected(self):
        fleet = healthy_fleet(**{"ai-rooted__codex": {"observed_at": at(60)},
                                 "ai-rooted__claude": {"authenticated": None, "status": "probe_failed"}})
        result = run(task(), fleet)[0]
        self.assertIn("observation_stale", codes(result, "rooted/codex"))
        self.assertIn("unauthenticated", codes(result, "rooted/claude-opus"))
        self.assertIn("probe_failed", codes(result, "rooted/claude-opus"))

    def test_missing_observation_rejected(self):
        result = run(task(), [healthy_fleet()[1]])[0]
        self.assertIn("no_observation", codes(result, "rooted/codex"))

    def test_unqualified_capability_rejected(self):
        result = run(task(beneficiary="dank-mushrooms"))[0]
        found = next(r for r in result["rejected"] if r["worker_id"] == "dank/codex-unqualified")
        self.assertEqual(found["reasons"][0]["code"], "unqualified")
        self.assertEqual(found["reasons"][0]["facts"]["qualification"], "source_reviewed")
        write = run(task(capabilities=["workspace-write"]))[0]
        self.assertIn("unqualified", codes(write, "rooted/agy"))

    def test_unattended_requires_containment_qualification(self):
        result = run(task(supervision="unattended"))[0]
        self.assertEqual(result["decision"], "no_eligible_worker")
        self.assertIn("unattended_unqualified", codes(result, "rooted/codex"))

    def test_model_absent_from_native_catalog(self):
        fleet = healthy_fleet(**{"ai-rooted__antigravity": {"model_ids": ["gemini-low"]}})
        self.assertIn("model_not_offered", codes(run(task(), fleet)[0], "rooted/agy"))

    def test_shared_quota_pool_partitioned_across_hosts(self):
        pol = policy()
        # Make Antigravity the only acceptable route for a shared beneficiary.
        for w in pol["workers"]:
            if w["provider"] in ("codex", "claude", "ollama-dell"):
                w["status"] = "disabled"
        shared = "rootedops-shared-rooted-psyche"
        fleet = healthy_fleet(**{"ai-rooted__antigravity": {"quota_groups": [group("Gemini Models", 0.25)]},
                                 "ai-dank__antigravity": {"quota_groups": [group("Gemini Models", 0.25)]}})
        tasks = [task(task_id=f"s{i}", beneficiary=shared, expected_minutes=60) for i in range(3)]
        results = run(tasks, fleet, pol=pol)
        pools = results[0]["recommendation"]["allowance"]["pools"]
        self.assertEqual(pools, ["antigravity:" + DOMAIN_GOOGLE + ":Gemini Models"])
        # 0.25 shared, 0.08 per hour, floor 0.05: two tasks fit, not two per host.
        self.assertEqual([r["decision"] for r in results], ["recommended", "recommended", "no_eligible_worker"])
        self.assertEqual(results[1]["recommendation"]["allowance"]["reserved_by_others"], 0.08)
        self.assertIn("allowance_insufficient_for_duration", codes(results[2], "dank/agy"))
        self.assertIn("allowance_insufficient_for_duration", codes(results[2], "rooted/agy"))

    def test_external_reservations_count_against_shared_pool(self):
        key = "codex:" + DOMAIN_ROOTED_CODEX + ":codex"
        result = run(task(), reservations={key: 0.58})[0]
        self.assertIn("allowance_insufficient_for_duration", codes(result, "rooted/codex"))

    def test_free_and_local_preferred_when_qualified_and_fresh(self):
        health = {"dank/local-dell": {"healthy": True, "observed_at": at(1)}}
        result = run(task(beneficiary="dank-mushrooms", context_tokens=8000), local_health=health)[0]
        self.assertEqual(result["recommendation"]["worker_id"], "dank/local-dell")
        self.assertEqual(result["recommendation"]["omnigent_session"]["harness_override"], "opencode-native")
        stale = {"dank/local-dell": {"healthy": True, "observed_at": at(30)}}
        self.assertIn("observation_stale", codes(run(task(beneficiary="dank-mushrooms"), local_health=stale)[0],
                                                 "dank/local-dell"))
        self.assertIn("no_observation", codes(run(task(beneficiary="dank-mushrooms"))[0], "dank/local-dell"))

    def test_context_and_complexity_requirements(self):
        health = {"dank/local-dell": {"healthy": True, "observed_at": at(1)}}
        result = run(task(beneficiary="dank-mushrooms", context_tokens=64000), local_health=health)[0]
        self.assertIn("context_window_insufficient", codes(result, "dank/local-dell"))
        self.assertEqual(result["recommendation"]["worker_id"], "dank/agy")
        hard = run(task(complexity="critical"))[0]
        self.assertEqual(hard["recommendation"]["worker_id"], "rooted/claude-opus")
        self.assertIn("complexity_exceeds_strength", codes(hard, "rooted/codex"))
        long = run(task(beneficiary="dank-mushrooms", expected_minutes=240), local_health=health)[0]
        self.assertIn("duration_exceeds_limit", codes(long, "dank/local-dell"))

    def test_premium_allowance_preserved_for_difficult_work(self):
        pol = policy()
        for w in pol["workers"]:
            if w["worker_id"] != "rooted/claude-opus":
                w["status"] = "disabled"
        fleet = healthy_fleet(**{"ai-rooted__claude": {"quota_groups": [group("team", 0.32)]}})
        routine = run(task(), fleet, pol=pol)[0]
        self.assertIn("premium_reserve_protected", codes(routine, "rooted/claude-opus"))
        complex_task = run(task(complexity="complex"), fleet, pol=pol)[0]
        self.assertEqual(complex_task["recommendation"]["worker_id"], "rooted/claude-opus")
        # With ample allowance, routine work still prefers non-premium resources.
        self.assertEqual(run(task())[0]["recommendation"]["worker_id"], "rooted/codex")

    def test_sponsor_is_hard_boundary_and_soft_preference(self):
        result = run(task(beneficiary="dank-mushrooms"))[0]
        self.assertIn("ineligible_beneficiary", codes(result, "rooted/codex"))
        self.assertEqual(result["recommendation"]["sponsor"], "dank")
        unknown = run(task(beneficiary=None))[0]
        self.assertIn("ineligible_beneficiary", codes(unknown, "rooted/codex"))
        # Shared beneficiary: eligible on both; sponsor preference only nudges.
        shared = run(task(beneficiary="rootedops-shared-rooted-psyche", preferred_sponsor="dank"))[0]
        terms = {t["term"] for t in shared["recommendation"]["score_terms"]}
        self.assertEqual(shared["recommendation"]["sponsor"], "dank")
        self.assertIn("sponsor_preference", terms)
        self.assertLess(policy()["scoring"]["sponsor_preference"],
                        policy()["scoring"]["cost_preference"]["free"] - policy()["scoring"]["cost_preference"]["subscription"])

    def test_urgency_weights_speed(self):
        health = {"dank/local-dell": {"healthy": True, "observed_at": at(1)}}
        normal = run(task(beneficiary="dank-mushrooms", context_tokens=8000), local_health=health)[0]
        urgent = run(task(beneficiary="dank-mushrooms", context_tokens=8000, urgency="high"),
                     local_health=health)[0]
        self.assertEqual(normal["recommendation"]["worker_id"], "dank/local-dell")
        self.assertEqual(urgent["recommendation"]["worker_id"], "dank/agy")

    def test_metered_resources_never_selected(self):
        pol = policy()
        pol["workers"][1]["cost_tier"] = "metered"
        self.assertIn("paid_resource_disallowed", codes(run(task(), pol=pol)[0], "rooted/codex"))

    def test_request_validation(self):
        for bad in ({"beneficiary": "x"}, task(complexity="huge"), task(context_tokens=0),
                    task(supervision="auto"), task(expected_minutes=True)):
            with self.subTest(bad=bad), self.assertRaises(routing.RoutingError):
                run(bad)


class FailureTests(unittest.TestCase):
    def failure(self, code, **kw):
        return routing.classify_failure(dict({"worker_id": "rooted/codex", "code": code,
                                              "occurred_at": NOW.isoformat()}, **kw), now=NOW)

    def test_context_limit_is_not_subscription_exhaustion(self):
        event = self.failure("context_length_exceeded", context_tokens=100000)
        self.assertEqual(event["category"], "context_limit")
        self.assertEqual(event["allowance_effect"], "none")
        result = run(task(context_tokens=120000), failures=[event])[0]
        self.assertIn("context_limit_observed", codes(result, "rooted/codex"))
        self.assertNotIn("allowance_exhausted", codes(result, "rooted/codex"))
        smaller = run(task(context_tokens=50000), failures=[event])[0]
        self.assertEqual(smaller["recommendation"]["worker_id"], "rooted/codex")

    def test_subscription_exhaustion_is_not_context_limit(self):
        event = self.failure("budget_exhausted", reset_at=(NOW - dt.timedelta(minutes=5)).isoformat())
        self.assertEqual(event["category"], "quota_exhausted")
        result = run(task(context_tokens=1000), failures=[event])[0]
        self.assertIn("allowance_exhausted", codes(result, "rooted/codex"))
        self.assertNotIn("context_limit_observed", codes(result, "rooted/codex"))
        # A passed reset hint is not proof; a newer probe is.
        fresh = healthy_fleet(**{"ai-rooted__codex": {"observed_at": at(0)}})
        later = run(task(), fresh, failures=[self.failure("usage_limit_reached", occurred_at=at(5))])[0]
        self.assertEqual(later["recommendation"]["worker_id"], "rooted/codex")
        # A probe stated within clock skew of the failure does not clear it.
        skewed = healthy_fleet(**{"ai-rooted__codex": {"observed_at": (NOW + dt.timedelta(seconds=100)).isoformat()}})
        blocked = run(task(), skewed, failures=[self.failure("usage_limit_reached")])[0]
        self.assertIn("allowance_exhausted", codes(blocked, "rooted/codex"))

    def test_exhaustion_applies_to_every_worker_on_the_shared_pool(self):
        event = routing.classify_failure({"worker_id": "dank/agy", "code": "rate_limit",
                                          "occurred_at": NOW.isoformat()}, now=NOW)
        result = run(task(beneficiary="rootedops-shared-rooted-psyche"), failures=[event])[0]
        self.assertIn("allowance_exhausted", codes(result, "rooted/agy"))
        self.assertIn("allowance_exhausted", codes(result, "dank/agy"))

    def test_rate_limit_cooldown_expires(self):
        event = self.failure("http_429")
        self.assertEqual(event["category"], "rate_limited")
        self.assertIn("cooldown_active", codes(run(task(), failures=[event])[0], "rooted/codex"))
        old = self.failure("http_429", occurred_at=at(10))
        self.assertEqual(run(task(), failures=[old])[0]["recommendation"]["worker_id"], "rooted/codex")

    def test_unstructured_text_is_ignored(self):
        event = routing.classify_failure({"worker_id": "rooted/codex", "code": "You exceeded your quota",
                                          "detail": "private diagnostic"}, now=NOW)
        self.assertEqual(event["category"], "unclassified")
        self.assertIsNone(event["code"])
        self.assertNotIn("private diagnostic", json.dumps(event))
        self.assertEqual(routing.classify_failure({"code": "transient_upstream_error"}, now=NOW)["category"],
                         "transient")


class RunnerObservationTests(unittest.TestCase):
    def test_reads_omnigent_host_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "config.yaml").write_text("host:\n  host_id: " + "c" * 32 + "\n  name: ai-rooted\nserver: x\n")
            self.assertEqual(routing.read_omnigent_host_identity(tmp),
                             {"omnigent_host_id": "c" * 32, "omnigent_host_name": "ai-rooted"})
            Path(tmp, "config.yaml").write_text("host:\n  name: ai-rooted\n")
            with self.assertRaises(routing.RoutingError):
                routing.read_omnigent_host_identity(tmp)

    def test_bound_observation_round_trips_through_ingest(self):
        snapshot = healthy_fleet()[0]["snapshot"]
        env = routing.bind_observation(snapshot, {"omnigent_host_id": "e" * 32, "omnigent_host_name": "ai-rooted"},
                                       "ai-rooted", PROBE, collected_at=NOW)
        state = routing.ingest([env], policy(), now=NOW, profiles=PROFILES)
        self.assertEqual(state["rejected"], [])
        self.assertEqual(len(state["resources"]), 3)


class ShippedPolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = routing.load_policy()
        registry = yaml.safe_load((ROOT / "docs/ai/resource-capability-registry.yaml").read_text())
        self.registry = {r["id"]: r for r in registry["resources"]}

    def test_policy_accepts_current_probe_revision(self):
        import hashlib
        digest = hashlib.sha256((ROOT / "scripts/ai_worker_inventory.py").read_bytes()).hexdigest()
        self.assertIn(digest, self.policy["accepted_probe_sha256"])

    def test_hosts_match_inventory_profiles(self):
        inventory = routing.load_inventory()
        self.assertEqual(sorted(h["linux_account"] for h in self.policy["hosts"]), sorted(inventory.PROFILES))
        for worker in self.policy["workers"]:
            if worker.get("status", "active") == "active":
                self.assertIn(worker["provider"], inventory.PROFILES[worker["host_name"]], worker["worker_id"])

    def test_native_acceptance_claims_are_backed_by_registry(self):
        for worker in self.policy["workers"]:
            accepted = [c for c, level in worker.get("capabilities", {}).items() if level == ACCEPTED]
            if not accepted:
                continue
            entry = self.registry.get(worker.get("registry_id"))
            self.assertIsNotNone(entry, worker["worker_id"])
            self.assertEqual(entry["qualification"], ACCEPTED, worker["worker_id"])
            for cap in accepted:
                self.assertIn(cap, entry["capabilities"], worker["worker_id"])

    def test_registry_references_exist(self):
        for worker in self.policy["workers"]:
            if worker.get("registry_id"):
                self.assertIn(worker["registry_id"], self.registry)

    def test_no_unattended_or_metered_activation(self):
        for worker in self.policy["workers"]:
            self.assertFalse(worker.get("unattended_qualified", False))
            self.assertNotEqual(worker["cost_tier"], "metered")
        self.assertNotIn("omnigent_host_id", json.dumps(self.policy["hosts"]))

    def test_claude_team_allowance_remains_unknown(self):
        claude = [w for w in self.policy["workers"] if w["provider"] == "claude"]
        self.assertTrue(claude)
        self.assertTrue(all(w["allowance"] == "undeclared" for w in claude))

    def test_cli_recommend_dry_run(self):
        import contextlib
        import hashlib
        import io
        digest = hashlib.sha256((ROOT / "scripts/ai_worker_inventory.py").read_bytes()).hexdigest()
        rows = [resource("ai-dank", "antigravity", domain=DOMAIN_GOOGLE, groups=[group("Gemini Models", 0.9)],
                         models=["gemini-4-hydrogen-high"]),
                resource("ai-dank", "codex", domain=DOMAIN_DANK_CODEX, groups=[group("codex", 0.9)])]
        env = envelope("ai-dank", "ai-dank", rows, probe=digest)
        with tempfile.TemporaryDirectory() as tmp:
            paths = {name: Path(tmp, name + ".json") for name in ("req", "obs", "hosts")}
            paths["req"].write_text(json.dumps([task(beneficiary="dank-mushrooms"),
                                                task(task_id="t2", beneficiary="rooted-psyche")]))
            paths["obs"].write_text(json.dumps(env))
            paths["hosts"].write_text(json.dumps({"ai-dank": "d" * 32}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = routing.main(["recommend", "--request", str(paths["req"]), "--observation",
                                     str(paths["obs"]), "--hosts-file", str(paths["hosts"]),
                                     "--now", NOW.isoformat()])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["ingestion"], {"rejected": [], "warnings": []})
        dank, rooted = payload["recommendations"]
        self.assertEqual(dank["recommendation"]["worker_id"], "ai-dank/antigravity-native/gemini-4-hydrogen-high")
        self.assertEqual(dank["recommendation"]["omnigent_session"]["host_id"], "d" * 32)
        self.assertFalse(dank["dispatch"]["authorized"])
        self.assertEqual(rooted["decision"], "no_eligible_worker")
        self.assertIn("ineligible_beneficiary", codes(rooted, "ai-dank/antigravity-native/gemini-4-hydrogen-high"))

    def test_malformed_pin_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "hosts.json").write_text(json.dumps({"ai-dank": ""}))
            with self.assertRaises(routing.RoutingError):
                routing.load_policy(hosts_override=Path(tmp, "hosts.json"))


class ReviewRegressionTests(unittest.TestCase):
    def test_empty_capabilities_rejected(self):
        with self.assertRaises(routing.RoutingError):
            run(task(capabilities=[]))

    def test_invalid_fractions_are_unknown(self):
        for bad in (float("nan"), "0.9", 5.0, True, -0.1):
            fleet = healthy_fleet(**{"ai-rooted__codex": {"quota_groups": [group("codex", 0.9, bad)]}})
            with self.subTest(bad=bad):
                result = run(task(), fleet)[0]
                self.assertIn("allowance_unknown", codes(result, "rooted/codex"))
                json.dumps(result, allow_nan=False)

    def test_malformed_groups_rejected_not_crashed(self):
        for groups in ([{"id": "codex", "windows": None}], [{"id": "codex", "windows": ["x"]}], ["junk"]):
            fleet = healthy_fleet(**{"ai-rooted__codex": {"quota_groups": groups}})
            with self.subTest(groups=groups):
                found = codes(run(task(), fleet)[0], "rooted/codex")
                self.assertTrue({"allowance_unknown", "quota_group_unobserved"} & set(found))

    def test_codex_unknown_ordinary_usage_rejected(self):
        fleet = healthy_fleet(**{"ai-rooted__codex": {"quota_state": "unknown"}})
        self.assertIn("allowance_unknown", codes(run(task(), fleet)[0], "rooted/codex"))

    def test_newest_reading_of_shared_pool_governs(self):
        fleet = healthy_fleet(**{"ai-rooted__antigravity": {"quota_groups": [group("Gemini Models", 0.06)]},
                                 "ai-dank__antigravity": {"quota_groups": [group("Gemini Models", 0.9)],
                                                          "observed_at": at(10)}})
        result = run(task(beneficiary="rootedops-shared-rooted-psyche"), fleet)[0]
        self.assertIn("allowance_insufficient_for_duration", codes(result, "dank/agy"))
        self.assertIn("allowance_insufficient_for_duration", codes(result, "rooted/agy"))

    def test_probe_from_another_host_clears_pool_failure(self):
        fleet = healthy_fleet(**{"ai-dank__antigravity": {"observed_at": at(10)},
                                 "ai-rooted__antigravity": {"observed_at": at(0)}})
        event = routing.classify_failure({"worker_id": "dank/agy", "code": "usage_limit_reached",
                                          "occurred_at": at(5)}, now=NOW)
        result = run(task(beneficiary="rootedops-shared-rooted-psyche"), fleet, failures=[event])[0]
        self.assertIsNone(codes(result, "rooted/agy"))

    def test_auth_failure_blocks_until_reprobe(self):
        event = routing.classify_failure({"worker_id": "rooted/codex", "code": "authentication_failed",
                                          "occurred_at": NOW.isoformat()}, now=NOW)
        self.assertIn("auth_failed_since_probe", codes(run(task(), failures=[event])[0], "rooted/codex"))
        old = dict(event, occurred_at=at(30))
        self.assertEqual(run(task(), failures=[old])[0]["recommendation"]["worker_id"], "rooted/codex")

    def test_identity_in_binding_or_values_refused(self):
        env = copy.deepcopy(healthy_fleet()[0])
        env["binding"]["Email"] = "x"
        env2 = copy.deepcopy(healthy_fleet()[0])
        env2["snapshot"]["resources"][0]["resource_id"] = "someone@example.org"
        env3 = copy.deepcopy(healthy_fleet()[0])
        env3["snapshot"]["resources"][0]["accountId"] = "opaque"
        for item in (env, env2, env3):
            state = routing.ingest([item], policy(), now=NOW, profiles=PROFILES)
            self.assertEqual(state["resources"], {})

    def test_output_limit_does_not_lower_context_ceiling(self):
        event = routing.classify_failure({"worker_id": "rooted/codex", "code": "max_output_tokens",
                                          "context_tokens": 1000, "occurred_at": NOW.isoformat()}, now=NOW)
        self.assertEqual(run(task(), failures=[event])[0]["recommendation"]["worker_id"], "rooted/codex")
        bool_tokens = routing.classify_failure({"code": "context_length_exceeded", "context_tokens": True}, now=NOW)
        self.assertIsNone(bool_tokens["context_tokens"])

    def test_future_local_health_and_negative_reservations_refused(self):
        health = {"dank/local-dell": {"healthy": True, "observed_at": (NOW + dt.timedelta(days=365)).isoformat()}}
        self.assertIn("observation_time_invalid",
                      codes(run(task(beneficiary="dank-mushrooms"), local_health=health)[0], "dank/local-dell"))
        with self.assertRaises(routing.RoutingError):
            run(task(), reservations={"codex:x:codex": -5})

    def test_duplicate_observations_independent_of_order(self):
        a = healthy_fleet()[0]
        b = copy.deepcopy(a)
        b["snapshot"]["resources"][1]["quota_groups"] = [group("codex", 0.01)]
        first = run(task(), [a, b, healthy_fleet()[1]])
        second = run(task(), [b, a, healthy_fleet()[1]])
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))

    def test_multi_group_reservation_not_double_counted(self):
        pol = policy()
        pol["workers"][1]["quota_groups"] = ["codex", "codex-weekly"]
        fleet = healthy_fleet(**{"ai-rooted__codex": {"quota_groups": [group("codex", 0.7), group("codex-weekly", 0.7)]}})
        reservations = {"codex:" + DOMAIN_ROOTED_CODEX + ":codex": 0.04,
                        "codex:" + DOMAIN_ROOTED_CODEX + ":codex-weekly": 0.04}
        allowance = run(task(), fleet, reservations=reservations, pol=pol)[0]["recommendation"]["allowance"]
        self.assertEqual(allowance["reserved_by_others"], 0.04)
        self.assertEqual(allowance["remaining_after"], 0.62)

    def test_non_list_quota_groups_rejected_at_ingest(self):
        env = copy.deepcopy(healthy_fleet()[0])
        env["snapshot"]["resources"][2]["quota_groups"] = 5
        state = routing.ingest([env, healthy_fleet()[1]], policy(), now=NOW, profiles=PROFILES)
        self.assertNotIn(("ai-rooted", "antigravity"), state["resources"])
        result = run(task(beneficiary="dank-mushrooms"), [env, healthy_fleet()[1]])[0]
        self.assertEqual(result["recommendation"]["worker_id"], "dank/agy")

    def test_untrustworthy_row_never_governs_shared_pool(self):
        fleet = healthy_fleet(**{"ai-rooted__antigravity": {"quota_groups": [group("Gemini Models", 0.9)],
                                                            "authenticated": False, "status": "probe_failed"},
                                 "ai-dank__antigravity": {"quota_groups": [group("Gemini Models", 0.06)],
                                                          "observed_at": at(5)}})
        result = run(task(beneficiary="rootedops-shared-rooted-psyche"), fleet)[0]
        self.assertIn("allowance_insufficient_for_duration", codes(result, "dank/agy"))

    def test_equal_timestamp_ties_fail_closed(self):
        fleet = healthy_fleet(**{"ai-rooted__antigravity": {"quota_groups": [group("Gemini Models", 0.9)]},
                                 "ai-dank__antigravity": {"quota_groups": [group("Gemini Models", None)]}})
        result = run(task(beneficiary="rootedops-shared-rooted-psyche"), fleet)[0]
        self.assertIn("allowance_unknown", codes(result, "dank/agy"))
        self.assertIn("allowance_unknown", codes(result, "rooted/agy"))
        a = healthy_fleet()[0]
        b = copy.deepcopy(a)
        b["snapshot"]["resources"][1]["quota_groups"] = [group("codex", 0.01)]
        for order in ([a, b], [b, a]):
            state = routing.ingest(order, policy(), now=NOW, profiles=PROFILES)
            self.assertEqual(routing.observed_minimum(state["resources"][("ai-rooted", "codex")]), 0.01)

    def test_model_ids_with_at_sign_are_catalog_data(self):
        fleet = healthy_fleet(**{"ai-rooted__antigravity": {"model_ids": ["gemini-high", "vertex/claude@2025.preview"]}})
        state = routing.ingest(fleet, policy(), now=NOW, profiles=PROFILES)
        self.assertEqual(state["rejected"], [])

    def test_sponsor_preference_cannot_outweigh_cost_tier_in_ranking(self):
        health = {"dank/local-dell": {"healthy": True, "observed_at": at(1)}}
        result = run(task(beneficiary="rootedops-shared-rooted-psyche", preferred_sponsor="rooted",
                          context_tokens=8000), local_health=health)[0]
        self.assertEqual(result["recommendation"]["worker_id"], "dank/local-dell")

    def test_policy_rejects_quota_pool_from_and_bad_qualification(self):
        for mutate in (lambda p: p["workers"][0].update(quota_pool_from="ai-dank"),
                       lambda p: p.update(required_qualification="excellent")):
            pol = copy.deepcopy(policy())
            mutate(pol)
            with self.assertRaises(routing.RoutingError):
                routing.validate_policy(pol)

    def test_fallback_host_parser_ignores_nested_keys(self):
        import builtins
        real_import = builtins.__import__

        def no_yaml(name, *args, **kwargs):
            if name == "yaml":
                raise ImportError
            return real_import(name, *args, **kwargs)
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "config.yaml").write_text("host:\n  host_id: " + "c" * 32 + "\n  name: ai-rooted\n"
                                                "  extra:\n    name: spoof\nother:\n  name: x\n")
            with unittest.mock.patch("builtins.__import__", no_yaml):
                identity = routing.read_omnigent_host_identity(tmp)
        self.assertEqual(identity["omnigent_host_name"], "ai-rooted")

if __name__ == "__main__":
    unittest.main()
