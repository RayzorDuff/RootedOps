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
            "speed": {"low": 0, "normal": 4, "high": 20}, "sponsor_affinity": 0,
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
             "omnigent_host_id": "e" * 32,
             "authorized_repositories": {"RayzorDuff/RootedOps": "write", "RayzorDuff/Docs": "read"}},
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


def attested(envelopes):
    """Operator retrieved each observation over its own channel to the bound account."""
    return [{"method": "operator_attested_transport", "linux_account": e.get("binding", {}).get("linux_account")}
            if isinstance(e, dict) and isinstance(e.get("binding"), dict) else None for e in envelopes]


def run(tasks, envelopes=None, *, local_health=None, failures=(), reservations=None, pol=None,
        transport=None, premium_reserve=None):
    pol = pol or policy()
    envelopes = envelopes if envelopes is not None else healthy_fleet()
    state = routing.ingest(envelopes, pol, now=NOW, profiles=PROFILES,
                           transport=attested(envelopes) if transport is None else transport)
    state["local_health"] = local_health or {}
    return routing.recommend(tasks if isinstance(tasks, list) else [tasks], pol, state,
                             failures=failures, reservations=reservations, now=NOW,
                             premium_reserve_override=premium_reserve)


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
        self.assertNotEqual(result["recommendation"]["worker_id"], "dank/local-dell")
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

    def test_sponsorship_is_metadata_not_eligibility(self):
        # Operator decision: no sponsor-based filtering, zero preference weight.
        result = run(task(beneficiary="dank-mushrooms"))[0]
        self.assertEqual(result["recommendation"]["worker_id"], "rooted/codex")
        self.assertEqual(result["sponsorship"], {"associated_sponsor": "dank", "routing_status": "deferred",
                                                 "eligibility_filter": False, "weight": 0})
        all_codes = {r["code"] for item in result["rejected"] for r in item["reasons"]}
        self.assertFalse({"ineligible_beneficiary", "beneficiary_not_authorized"} & all_codes)
        self.assertEqual(run(task(beneficiary=None))[0]["recommendation"]["worker_id"], "rooted/codex")
        terms = {t["term"] for t in result["recommendation"]["score_terms"]}
        self.assertNotIn("sponsor_affinity", terms)

    def test_sponsor_filtering_cannot_be_enabled_before_acceptance(self):
        pol = copy.deepcopy(policy())
        pol["sponsorship_routing"] = {"status": "accepted", "eligibility_filter": True}
        with self.assertRaises(routing.RoutingError):
            routing.validate_policy(pol)

    def test_affinity_weight_if_later_accepted_stays_below_cost_tier_gap(self):
        pol = copy.deepcopy(policy())
        pol["scoring"]["sponsor_affinity"] = 12  # equals the free/subscription gap
        with self.assertRaises(routing.RoutingError):
            routing.validate_policy(pol)
        pol["scoring"]["sponsor_affinity"] = 3
        routing.validate_policy(pol)
        health = {"dank/local-dell": {"healthy": True, "observed_at": at(1)}}
        result = run(task(preferred_sponsor="rooted", context_tokens=8000), local_health=health, pol=pol)[0]
        self.assertEqual(result["recommendation"]["worker_id"], "dank/local-dell")
        codex = next(a for a in result["alternatives"] if a["worker_id"] == "rooted/codex")
        self.assertLess(codex["score"], result["recommendation"]["score"])

    def test_provider_entitlement_is_enforced(self):
        pol = copy.deepcopy(policy())
        pol["workers"][1]["entitled_beneficiaries"] = ["rooted-psyche"]
        result = run(task(beneficiary="dank-mushrooms"), pol=pol)[0]
        self.assertIn("beneficiary_not_entitled", codes(result, "rooted/codex"))
        self.assertEqual(run(task(), pol=pol)[0]["recommendation"]["worker_id"], "rooted/codex")

    def test_urgency_weights_speed(self):
        health = {"dank/local-dell": {"healthy": True, "observed_at": at(1)}}
        pol = copy.deepcopy(policy())
        next(w for w in pol["workers"] if w["worker_id"] == "dank/agy")["speed"] = 3
        normal = run(task(beneficiary="dank-mushrooms", context_tokens=8000), local_health=health, pol=pol)[0]
        urgent = run(task(beneficiary="dank-mushrooms", context_tokens=8000, urgency="high"),
                     local_health=health, pol=pol)[0]
        self.assertEqual(normal["recommendation"]["worker_id"], "dank/local-dell")
        self.assertEqual(urgent["recommendation"]["worker_id"], "dank/agy")
        terms = {t["term"]: t["value"] for t in urgent["recommendation"]["score_terms"]}
        self.assertEqual(terms["cost_preference"], 6.0)  # subscription preference damped by urgency
        self.assertEqual(terms["urgency_speed"], 20)

    def test_metered_resources_never_selected(self):
        pol = policy()
        pol["workers"][1]["cost_tier"] = "metered"
        self.assertIn("paid_resource_disallowed", codes(run(task(), pol=pol)[0], "rooted/codex"))

    def test_request_validation(self):
        for bad in ({"beneficiary": "x"}, task(complexity="huge"), task(context_tokens=0),
                    task(supervision="auto"), task(expected_minutes=True)):
            with self.subTest(bad=bad), self.assertRaises(routing.RoutingError):
                run(bad)


class HostCapacityTests(unittest.TestCase):
    """#216: accounts on one physical host share its room."""

    def capacity(self, rooted=1, dank=1, age=0, problems=()):
        room = lambda n: {"development": n}  # noqa: E731
        return {"observed_at": (NOW - dt.timedelta(seconds=age)).isoformat(), "telemetry_problems": list(problems),
                "admissible_now": {"ai-rooted": room(rooted), "ai-dank": room(dank)}}

    def recommend(self, tasks, report):
        pol = policy()
        for host in pol["hosts"]:
            host["machine"] = "one-linode"
        envelopes = healthy_fleet()
        state = routing.ingest(envelopes, pol, now=NOW, profiles=PROFILES, transport=attested(envelopes))
        state.update(local_health={}, host_capacity=report)
        return routing.recommend(tasks, pol, state, now=NOW)

    def test_one_machine_is_counted_once_across_accounts(self):
        first, second = self.recommend([task(), task(task_id="t2")], self.capacity())
        self.assertEqual(first["decision"], "recommended")
        self.assertEqual(second["decision"], "no_eligible_worker")
        self.assertIn("host_capacity_deferred", codes(second, "rooted/codex"))
        self.assertIn("host_capacity_deferred", codes(second, "dank/agy"))

    def test_stale_or_incomplete_capacity_is_not_room(self):
        for report in (self.capacity(5, 5, age=600), self.capacity(5, 5, problems=[{"code": "telemetry_stale"}])):
            result = self.recommend([task()], report)[0]
            self.assertIn("host_capacity_unknown", codes(result, "rooted/codex"))


class FailureTests(unittest.TestCase):
    def failure(self, code, **kw):
        return routing.classify_failure(dict({"worker_id": "rooted/codex", "code": code,
                                              "occurred_at": NOW.isoformat()}, **kw), now=NOW)

    def test_a_stated_retry_time_lengthens_the_cooldown_within_a_bound(self):
        after = lambda **kw: routing.parse_time(self.failure("http_429", **kw)["retry_not_before"]) - NOW  # noqa: E731
        self.assertEqual(after(), dt.timedelta(seconds=300))
        self.assertEqual(after(retry_after_seconds=3600), dt.timedelta(hours=1))
        self.assertEqual(after(retry_after_seconds=5), dt.timedelta(seconds=300))
        self.assertEqual(after(retry_after_seconds=True), dt.timedelta(seconds=300))
        self.assertEqual(after(reset_at=(NOW + dt.timedelta(days=30)).isoformat()), dt.timedelta(days=7))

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
        agy = "ai-dank/antigravity-native/gemini-4-hydrogen-high"

        def cli(*observation_args):
            with tempfile.TemporaryDirectory() as tmp:
                paths = {name: Path(tmp, name + ".json") for name in ("req", "obs", "hosts")}
                paths["req"].write_text(json.dumps([task(beneficiary="dank-mushrooms"),
                                                    task(task_id="t2", beneficiary="rooted-psyche",
                                                         repository="RayzorDuff/RootedOps")]))
                paths["obs"].write_text(json.dumps(env))
                paths["hosts"].write_text(json.dumps({"ai-dank": "d" * 32}))
                args = [a.replace("OBS", str(paths["obs"])) for a in observation_args]
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = routing.main(["recommend", "--request", str(paths["req"]), *args,
                                         "--hosts-file", str(paths["hosts"]), "--now", NOW.isoformat(),
                                         "--premium-reserve", "0.5"])
            self.assertEqual(code, 0)
            return json.loads(out.getvalue())

        payload = cli("--attested-observation", "ai-dank=OBS")
        self.assertEqual(payload["ingestion"], {"rejected": [], "warnings": []})
        dank, repo = payload["recommendations"]
        self.assertEqual(dank["recommendation"]["worker_id"], agy)
        self.assertEqual(dank["recommendation"]["observation_provenance"], "operator_attested_transport")
        self.assertEqual(dank["recommendation"]["omnigent_session"]["host_id"], "d" * 32)
        self.assertFalse(dank["dispatch"]["authorized"])
        self.assertIn("context_window", dank["recommendation"]["provisional_inputs"])
        # ai-dank holds no recorded authorization for the repository.
        self.assertEqual(repo["decision"], "no_eligible_worker")
        self.assertIn("repository_not_authorized", codes(repo, agy))
        # The same file without an operator-attested channel is self-reported only.
        self_reported = cli("--observation", "OBS")["recommendations"][0]
        self.assertIn("observation_provenance_insufficient", codes(self_reported, agy))
        mismatch = cli("--attested-observation", "ai-rooted=OBS")
        self.assertEqual(mismatch["ingestion"]["rejected"][0]["reasons"][0]["code"], "transport_binding_mismatch")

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
        self.assertIn("no_observation", codes(result, "rooted/agy"))
        self.assertEqual(result["decision"], "recommended")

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


class PolicyCorrectionTests(unittest.TestCase):
    """#216 policy corrections: provenance, identifiers, probes, reserve, calibration, boundaries."""

    def test_self_reported_binding_is_not_provenance(self):
        result = run(task(), transport=[])[0]
        self.assertEqual(result["decision"], "no_eligible_worker")
        self.assertIn("observation_provenance_insufficient", codes(result, "rooted/codex"))
        # A correct pinned host ID and accepted probe digest do not substitute for it.
        state = routing.ingest(healthy_fleet(), policy(), now=NOW, profiles=PROFILES)
        self.assertEqual(state["resources"][("ai-rooted", "codex")]["provenance"], "self_reported")

    def test_self_reported_reading_never_governs_shared_pool(self):
        fleet = healthy_fleet(**{"ai-rooted__antigravity": {"quota_groups": [group("Gemini Models", 0.9)],
                                                            "observed_at": at(0)},
                                 "ai-dank__antigravity": {"quota_groups": [group("Gemini Models", 0.06)],
                                                          "observed_at": at(5)}})
        result = run(task(beneficiary="dank-mushrooms"), fleet, transport=[None, attested(fleet)[1]])[0]
        self.assertIn("allowance_insufficient_for_duration", codes(result, "dank/agy"))

    def test_attested_observation_outranks_self_reported_duplicate(self):
        attested_env = healthy_fleet()[0]
        forged = copy.deepcopy(attested_env)
        forged["snapshot"]["resources"][1].update(observed_at=at(0), quota_groups=[group("codex", 1)])
        state = routing.ingest([attested_env, forged], policy(), now=NOW, profiles=PROFILES,
                               transport=attested([attested_env]) + [None])
        row = state["resources"][("ai-rooted", "codex")]
        self.assertEqual(row["provenance"], "operator_attested_transport")
        self.assertEqual(routing.observed_minimum(row), 0.6)

    def test_quota_domain_scheme_acceptance_and_mixed_migration(self):
        keyed = "hmac-sha256:" + "0" * 16
        fleet = healthy_fleet(**{"ai-dank__antigravity": {"quota_domain_scheme": keyed}})
        state = routing.ingest(fleet, policy(), now=NOW, profiles=PROFILES, transport=attested(fleet))
        found = [r["code"] for item in state["rejected"] for r in item["reasons"]]
        self.assertEqual(found, ["quota_domain_scheme_unaccepted"])
        pol = copy.deepcopy(policy())
        pol["accepted_quota_domain_schemes"] = ["sha256-unkeyed", keyed]
        routing.validate_policy(pol)
        # Mid-migration: one host keyed, one not. A shared pool cannot be correlated: fail closed.
        mixed = run(task(beneficiary="rootedops-shared-rooted-psyche"), fleet, pol=pol)[0]
        self.assertIn("quota_domain_scheme_mixed", codes(mixed, "dank/agy"))
        self.assertIn("quota_domain_scheme_mixed", codes(mixed, "rooted/agy"))
        # Every host migrated: correlation restored.
        done = healthy_fleet(**{f"{h}__antigravity": {"quota_domain_scheme": keyed} for h in ("ai-rooted", "ai-dank")})
        tasks = [task(task_id=f"s{i}", beneficiary="rootedops-shared-rooted-psyche") for i in range(2)]
        for w in pol["workers"]:
            if w["provider"] != "antigravity":
                w["status"] = "disabled"
        results = run(tasks, done, pol=pol)
        self.assertEqual(results[1]["recommendation"]["allowance"]["reserved_by_others"], 0.04)
        bad = copy.deepcopy(policy())
        bad["accepted_quota_domain_schemes"] = ["md5"]
        with self.assertRaises(routing.RoutingError):
            routing.validate_policy(bad)

    def probe_policy(self, **bounds):
        pol = copy.deepcopy(policy())
        free = next(w for w in pol["workers"] if w["worker_id"] == "dank/opencode-free")
        free["bounded_probe"] = dict({"approval": "operator approval reference", "max_minutes": 15,
                                      "max_context_tokens": 8000}, **bounds)
        for w in pol["workers"]:
            if w["worker_id"] != "dank/opencode-free":
                w["status"] = "disabled"
        return routing.validate_policy(pol)

    def test_unknown_allowance_only_runs_as_approved_bounded_supervised_probe(self):
        small = task(expected_minutes=10, context_tokens=4000, allow_bounded_probe=True)
        # No operator approval: rejected even when the request opts in.
        unapproved = run(small)[0]
        self.assertIn("allowance_unknown", codes(unapproved, "dank/opencode-free"))
        pol = self.probe_policy()
        result = run(small, pol=pol)[0]
        self.assertEqual(result["decision"], "recommended_bounded_probe")
        rec = result["recommendation"]
        self.assertEqual(rec["allowance"]["remaining"], "unknown")
        self.assertEqual(rec["allowance"]["bounded_probe"]["max_minutes"], 15)
        self.assertEqual(next(t for t in rec["score_terms"] if t["term"] == "allowance_headroom")["value"], 0)
        self.assertEqual(rec["omnigent_session"]["labels"]["rootedops.bounded_probe_minutes"], "15")
        self.assertFalse(result["dispatch"]["authorized"])
        for refused in (dict(small, allow_bounded_probe=False), dict(small, supervision="unattended"),
                        dict(small, expected_minutes=30), dict(small, context_tokens=9000)):
            with self.subTest(refused=refused):
                self.assertIn("allowance_unknown", codes(run(refused, pol=pol)[0], "dank/opencode-free"))
        batch = run([small, dict(small, task_id="t2")], pol=pol)
        self.assertEqual([r["decision"] for r in batch], ["recommended_bounded_probe", "no_eligible_worker"])

    def test_bounded_probe_policy_validation(self):
        for bounds in ({"max_minutes": 0}, {"max_minutes": 120}, {"approval": " "},
                       {"max_context_tokens": 10 ** 6}, {"max_per_batch": 3}):
            with self.subTest(bounds=bounds), self.assertRaises(routing.RoutingError):
                self.probe_policy(**bounds)
        pol = copy.deepcopy(policy())
        pol["workers"][1]["bounded_probe"] = {"approval": "x", "max_minutes": 5, "max_context_tokens": 100}
        with self.assertRaises(routing.RoutingError):  # observed telemetry exists: no probes
            routing.validate_policy(pol)

    def premium_only(self, remaining=0.45):
        pol = copy.deepcopy(policy())
        for w in pol["workers"]:
            if w["worker_id"] != "rooted/claude-opus":
                w["status"] = "disabled"
        fleet = healthy_fleet(**{"ai-rooted__claude": {"quota_groups": [group("team", remaining)]}})
        return pol, fleet

    def test_premium_reserve_is_configurable(self):
        pol, fleet = self.premium_only()
        default = run(task(), fleet, pol=pol)[0]
        self.assertEqual(default["recommendation"]["allowance"]["premium_reserve"],
                         {"fraction": 0.3, "source": "policy", "exempt_from_complexity": "complex"})
        raised = run(task(), fleet, pol=pol, premium_reserve=0.5)[0]
        self.assertIn("premium_reserve_protected", codes(raised, "rooted/claude-opus"))
        pol["workers"][0]["premium_reserve_fraction"] = 0.45
        worker_level = run(task(), fleet, pol=pol)[0]
        self.assertIn("premium_reserve_protected", codes(worker_level, "rooted/claude-opus"))
        pol["scoring"]["premium_reserve_exempt_complexity"] = "routine"
        self.assertEqual(run(task(), fleet, pol=pol)[0]["decision"], "recommended")
        for bad in (1.0, 0.01, float("nan")):
            with self.subTest(bad=bad), self.assertRaises(routing.RoutingError):
                run(task(), fleet, pol=pol, premium_reserve=bad)

    def test_provisional_values_are_reported_until_validated(self):
        rec = run(task())[0]
        self.assertEqual(rec["policy_calibration"], "provisional")
        self.assertEqual(rec["recommendation"]["provisional_inputs"],
                         ["context_window", "strength", "speed", "estimated_fraction_per_hour"])
        self.assertEqual(rec["recommendation"]["allowance"]["estimate_basis"], "provisional")
        pol = copy.deepcopy(policy())
        pol["workers"][1]["validated"] = {"context_window": "measured run reference",
                                          "estimated_fraction_per_hour": "measured run reference"}
        validated = run(task(), pol=pol)[0]["recommendation"]
        self.assertEqual(validated["provisional_inputs"], ["strength", "speed"])
        self.assertEqual(validated["allowance"]["estimate_basis"], "validated")
        pol["workers"][1]["validated"] = {"quota_state": "x"}
        with self.assertRaises(routing.RoutingError):
            routing.validate_policy(pol)

    def test_privacy_boundary(self):
        pol = copy.deepcopy(policy())
        next(w for w in pol["workers"] if w["worker_id"] == "rooted/codex")["max_data_classification"] = "public"
        result = run(task(), pol=pol)[0]
        self.assertIn("data_classification_not_permitted", codes(result, "rooted/codex"))
        self.assertEqual(run(task(data_classification="public"), pol=pol)[0]["recommendation"]["worker_id"],
                         "rooted/codex")
        confidential = run(task(data_classification="confidential"))[0]
        self.assertEqual(confidential["decision"], "no_eligible_worker")
        with self.assertRaises(routing.RoutingError):
            run(task(data_classification="secret"))

    def test_repository_authorization_boundary(self):
        read_only = run(task(repository="RayzorDuff/Docs", capabilities=["workspace-write"]))[0]
        self.assertIn("repository_write_not_authorized", codes(read_only, "rooted/codex"))
        self.assertEqual(run(task(repository="RayzorDuff/Docs"))[0]["recommendation"]["workspace_request"]
                         ["repository_authorization"], "read")
        unknown = run(task(repository="RayzorDuff/Other"))[0]
        self.assertEqual(unknown["decision"], "no_eligible_worker")
        self.assertIn("repository_not_authorized", codes(unknown, "rooted/codex"))
        write = run(task(repository="RayzorDuff/RootedOps", capabilities=["workspace-write"]))[0]
        self.assertTrue(write["recommendation"]["workspace_request"]["write_access"])

    def test_shipped_policy_corrections(self):
        shipped = routing.load_policy()
        self.assertEqual(shipped["sponsorship_routing"]["eligibility_filter"], False)
        self.assertEqual(shipped["scoring"]["sponsor_affinity"], 0)
        self.assertEqual(shipped["required_observation_provenance"], "operator_attested_transport")
        self.assertEqual(shipped["calibration"]["status"], "provisional")
        self.assertFalse(any("bounded_probe" in w for w in shipped["workers"]))
        self.assertFalse(any("entitled_beneficiaries" in w for w in shipped["workers"]))
        hosted_free = [w for w in shipped["workers"] if w["cost_tier"] == "free"]
        self.assertTrue(hosted_free)
        self.assertTrue(all(w.get("max_data_classification") == "public" for w in hosted_free))


if __name__ == "__main__":
    unittest.main()
