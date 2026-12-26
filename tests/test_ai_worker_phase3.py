"""#216 Phase 3 acceptance: discovery, model gate, shared resources and the synthetic lifecycle.

Synthetic workers, a fake Omnigent server behind an injected opener and real
git provisioning against a local bare remote. Nothing is dispatched; no
network, provider or production service is contacted.
"""

import copy
import importlib.util
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lc = _load("lifecycle_fixtures", ROOT / "tests" / "test_ai_worker_lifecycle.py")
ot, fx = lc.ot, lc.ot.fx
orch, adapter, routing, ws = ot.orch, ot.adapter, ot.routing, lc.ws
client_mod = _load("ai_worker_omnigent_client", ROOT / "scripts" / "ai_worker_omnigent_client.py")
probe_mod = _load("ai_dell_availability_probe", ROOT / "scripts" / "ai_dell_availability_probe.py")
NOW, later = ot.NOW, ot.later
billing_fixtures = ot.billing_fixtures
SERVER = "https://omnigent.invalid"


class FakeServer:
    """Path -> JSON map; records every request and refuses non-GET methods."""

    def __init__(self, routes, fail=()):
        self.routes, self.fail, self.seen = routes, set(fail), []

    def __call__(self, request, timeout=None):
        assert request.get_method() == "GET", request.get_method()
        parts = urllib.parse.urlsplit(request.full_url)
        query = dict(urllib.parse.parse_qsl(parts.query))
        self.seen.append((parts.path, query, request.get_header("Authorization")))
        if parts.path in self.fail:
            raise urllib.error.HTTPError(request.full_url, 502, "bad gateway", {}, None)
        route = self.routes.get(parts.path)
        if route is None:
            raise urllib.error.HTTPError(request.full_url, 404, "not found", {}, None)
        body = route(query) if callable(route) else route
        return io.BytesIO(json.dumps(body).encode())


def paged(items, size=2):
    def page(query):
        start = 0
        if query.get("after"):
            start = next(i for i, x in enumerate(items) if x["id"] == query["after"]) + 1
        chunk = items[start:start + size]
        return {"object": "list", "data": chunk, "last_id": chunk[-1]["id"] if chunk else None,
                "has_more": start + size < len(items)}
    return page


def omnigent_routes(sessions=(), host_status="online"):
    host = {"host_id": "e" * 32, "name": "ai-rooted", "status": host_status,
            "configured_harnesses": {"codex-native": True, "antigravity-native": True,
                                     "opencode-native": True}}
    dank = {"host_id": "d" * 32, "name": "ai-dank", "status": "online",
            "configured_harnesses": {"antigravity-native": True, "opencode-native": True}}
    agents = [{"id": "agent_codex_native", "harness": "codex-native", "builtin": True},
              {"id": "agent_agy_native", "harness": "antigravity-native", "builtin": True},
              {"id": "agent_opencode", "harness": "opencode-native", "builtin": True},
              {"id": "user_agent", "harness": "codex-native", "builtin": False}]
    routes = {"/api/version": {"version": "0.24.0"}, "/v1/hosts": {"hosts": [host, dank]},
              "/v1/runners": {"data": [{"runner_id": "r1", "online": True}]},
              "/v1/agents": paged(agents),
              f"/v1/hosts/{'e' * 32}/harnesses/codex-native/model-options":
                  {"models": [{"id": ot.CODEX_MODEL}], "error": None},
              "/v1/sessions/projects": [{"id": "proj-1", "name": "RootedOps"}],
              "/v1/sessions": paged([{"id": s["id"], "labels": s.get("labels", {})} for s in sessions])}
    for s in sessions:
        routes[f"/v1/sessions/{s['id']}"] = s
    return routes


def client(routes, fail=(), token="tok"):
    server = FakeServer(routes, fail)
    return client_mod.ReadOnlyClient(SERVER, token, opener=server), server


class DiscoveryClientTests(unittest.TestCase):
    def test_discovery_snapshot_from_supported_read_endpoints(self):
        c, server = client(omnigent_routes())
        snap = client_mod.discover(c, now=NOW)
        self.assertEqual(snap["omnigent_version"], "0.24.0")
        self.assertEqual({h["name"] for h in snap["hosts"]}, {"ai-rooted", "ai-dank"})
        # Native wrapper agents are the builtin ones; user agents never shadow them.
        self.assertEqual(snap["native_agents"]["codex-native"], "agent_codex_native")
        ro = snap["model_options"]["e" * 32]
        self.assertEqual(ro["codex-native"]["models"], [{"id": ot.CODEX_MODEL}])
        # Unsupported upstream catalogs are recorded, not requested.
        self.assertEqual(ro["opencode-native"]["error"], "unsupported_upstream")
        self.assertFalse(any("opencode-native/model-options" in p for p, _, _ in server.seen))
        self.assertTrue(snap["sessions_complete"])
        version_call = next(x for x in server.seen if x[0] == "/api/version")
        self.assertIsNone(version_call[2])  # version is never sent a token
        self.assertTrue(all(a == "Bearer tok" for p, _, a in server.seen if p != "/api/version"))
        caps = client_mod.host_capabilities(snap, "e" * 32)
        self.assertEqual(caps["harnesses"]["codex-native"]["model_catalog"], [ot.CODEX_MODEL])
        self.assertIsNone(caps["harnesses"]["opencode-native"]["model_catalog"])

    def test_client_is_get_only_and_allowlisted(self):
        c, _ = client(omnigent_routes())
        with self.assertRaises(client_mod.ClientError) as ctx:
            c.get("sessions_create")
        self.assertEqual(ctx.exception.code, "endpoint_not_allowed")
        self.assertFalse(hasattr(c, "post"))
        with self.assertRaises(client_mod.ClientError) as ctx:
            client_mod.ReadOnlyClient("http://omnigent.example.org", "tok")
        self.assertEqual(ctx.exception.code, "server_url_insecure")
        client_mod.ReadOnlyClient("http://127.0.0.1:18080", "tok")  # loopback is allowed

    def test_version_mismatch_refused(self):
        routes = omnigent_routes()
        routes["/api/version"] = {"version": "0.25.0"}
        c, _ = client(routes)
        with self.assertRaises(client_mod.ClientError) as ctx:
            client_mod.discover(c, now=NOW)
        self.assertEqual(ctx.exception.code, "omnigent_version_unsupported")

    def test_token_file_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".omnigent").mkdir(mode=0o700)
            store = home / ".omnigent" / "auth_tokens.json"
            store.write_text("x")
            os.chmod(store, 0o600)
            with self.assertRaises(client_mod.ClientError) as ctx:
                client_mod.load_token(store, home=home)
            self.assertEqual(ctx.exception.code, "token_source_refused")
            loose = home / "token"
            loose.write_text("abc\n")
            os.chmod(loose, 0o644)
            with self.assertRaises(client_mod.ClientError) as ctx:
                client_mod.load_token(loose, home=home)
            self.assertEqual(ctx.exception.code, "token_file_unsafe")
            os.chmod(loose, 0o600)
            self.assertEqual(client_mod.load_token(loose, home=home), "abc")
            link = home / "link"
            link.symlink_to(loose)
            with self.assertRaises(client_mod.ClientError):
                client_mod.load_token(link, home=home)

    def test_incomplete_session_listing_is_none_never_partial(self):
        sessions = [{"id": f"s{i}", "labels": {adapter.LABEL_DISPATCH: f"k{i}"}, "status": "running"}
                    for i in range(5)]
        routes = omnigent_routes(sessions)
        c, _ = client(routes, fail={"/v1/sessions/s3"})
        self.assertIsNone(client_mod.rootedops_sessions(c))
        c, _ = client(routes)
        self.assertEqual(len(client_mod.rootedops_sessions(c)), 5)  # all pages followed

    def test_incorrect_host_binding_detected(self):
        c, _ = client(omnigent_routes())
        snap = client_mod.discover(c, now=NOW)
        pol = copy.deepcopy(ot.fleet_policy())
        for host in pol["hosts"]:
            if host["host_name"] == "ai-dank":
                host["omnigent_host_id"] = "e" * 32  # pinned to ai-rooted's runner
        status = {b["host_name"]: b["status"] for b in client_mod.verify_host_bindings(snap, pol)}
        self.assertEqual(status["ai-dank"], "name_mismatch")
        self.assertEqual(status["ai-rooted"], "online")
        with self.assertRaises(client_mod.ClientError) as ctx:
            client_mod.host_capabilities(snap, "f" * 32)
        self.assertEqual(ctx.exception.code, "host_not_registered")


class ModelGateTests(unittest.TestCase):
    def worker(self, harness, model):
        return {"worker_id": "w", "harness": harness, "model": model, "host_name": "ai-rooted",
                "linux_account": "ai-rooted", "omnigent_host_id": "e" * 32, "provider": "p",
                "context_window": 32768}

    def caps(self):
        caps = ot.capabilities()
        caps["harnesses"]["opencode-native"]["model_catalog"] = None  # upstream: no pre-launch catalog
        return caps

    def build(self, worker, **kw):
        receipt = {"workspace_type": "scratch", "workspace_id": "ws-" + "a" * 16, "path": "/home/ai-rooted/s",
                   "linux_account": "ai-rooted", "omnigent_host_name": "ai-rooted"}
        return adapter.build_launch_request(task={"task_id": "t"}, attempt={"attempt_id": "a", "dispatch_key": "k",
                                                                          "number": 1},
                                            worker=worker, workspace_receipt=receipt, capabilities=self.caps(),
                                            now=NOW, **kw)

    def test_opencode_needs_provider_prefix_like_the_dell_pin(self):
        with self.assertRaises(adapter.AdapterError) as ctx:
            self.build(self.worker("opencode-native", "gpt-oss-mac-ai:32k"))
        self.assertIn("model_provider_prefix_required", [r["code"] for r in ctx.exception.facts["reasons"]])
        body = self.build(self.worker("opencode-native", "ollama-dell/gpt-oss-mac-ai:32k"))
        self.assertEqual(body["labels"][adapter.LABEL_ASSURANCE], "session_catalog")
        self.assertNotIn("initial_items", body)

    def test_session_catalog_verification(self):
        body = self.build(self.worker("opencode-native", "opencode/free"))
        v = adapter.verify_session_model
        self.assertEqual(v({"model_override": "opencode/free"}, body)["status"], "pending")
        self.assertEqual(v({"model_override": "opencode/free", "model_options": {"models": [{"id": "opencode/free"}]}},
                           body)["status"], "verified")
        # A gateway or user default that replaced the model is caught.
        self.assertEqual(v({"model_override": "opencode/free", "model_options": {"models": [{"id": "x/paid"}]}},
                           body)["status"], "mismatch")
        self.assertEqual(v({"model_override": "opencode/free", "llm_model": "x/paid",
                            "model_options": {"models": [{"id": "opencode/free"}]}}, body)["status"], "mismatch")
        self.assertEqual(v({"model_override": "other/model"}, body)["status"], "mismatch")

    def test_unknown_harness_or_missing_context_limit_refused(self):
        w = self.worker("codex-native", ot.CODEX_MODEL)
        w["context_window"] = None
        with self.assertRaises(adapter.AdapterError) as ctx:
            self.build(w)
        self.assertIn("context_limit_unknown", [r["code"] for r in ctx.exception.facts["reasons"]])


class SharedResourceRoutingTests(unittest.TestCase):
    def policy(self, quals=None):
        raw = copy.deepcopy(fx.policy())
        raw["shared_resources"] = [{"resource_id": "dell-ollama", "max_concurrent_sessions": 1,
                                    "qualifications": quals or {"text": "passed", "workspace-write": "failed"}}]
        dell = next(w for w in raw["workers"] if w["worker_id"] == "dank/local-dell")
        dell["shared_resource"] = "dell-ollama"
        raw["hosts"][0]["omnigent_host_id"] = "e" * 32
        twin = dict(dell, worker_id="rooted/local-dell", host_name="ai-rooted")
        raw["workers"].append(twin)
        return routing.validate_policy(raw)

    def run_(self, task, health=..., reservations=None, quals=None, minutes_ago=1):
        if health is ...:
            health = {"dell-ollama": {"observed_at": fx.at(minutes_ago), "healthy": True,
                                      "models": ["gpt-oss:32k"], "loaded_models": []}}
        return fx.run(task, local_health=health, reservations=reservations, pol=self.policy(quals))[0]

    def test_dell_is_one_resource_across_accounts(self):
        result = self.run_(fx.task())
        self.assertEqual(result["recommendation"]["worker_id"].split("/")[1], "local-dell")  # local first
        held = self.run_(fx.task(), reservations={"shared:dell-ollama": 1.0})
        for wid in ("dank/local-dell", "rooted/local-dell"):
            self.assertIn("shared_resource_busy", fx.codes(held, wid))
        self.assertNotIn("local-dell", held["recommendation"]["worker_id"])

    def test_failed_coding_qualification_is_never_automatic(self):
        result = self.run_(fx.task(capabilities=["text", "workspace-write"],
                                   repository="RayzorDuff/RootedOps"))
        self.assertIn("shared_resource_unqualified", fx.codes(result, "dank/local-dell"))
        pending = self.run_(fx.task(), quals={"text": "pending"})
        self.assertIn("shared_resource_unqualified", fx.codes(pending, "dank/local-dell"))

    def test_unknown_stale_or_wrong_model_availability(self):
        self.assertIn("no_observation", fx.codes(self.run_(fx.task(), health={}), "dank/local-dell"))
        self.assertIn("observation_stale", fx.codes(self.run_(fx.task(), minutes_ago=20), "dank/local-dell"))
        health = {"dell-ollama": {"observed_at": fx.at(1), "healthy": True, "models": ["other:7b"]}}
        self.assertIn("local_model_absent", fx.codes(self.run_(fx.task(), health=health), "dank/local-dell"))

    def test_model_group_specific_exhaustion(self):
        raw = copy.deepcopy(fx.policy())
        raw["workers"].append(dict(next(w for w in raw["workers"] if w["worker_id"] == "rooted/agy"),
                                   worker_id="rooted/agy-claude", model="claude-sonnet",
                                   quota_groups=["Claude Models"]))
        pol = routing.validate_policy(raw)
        fleet = fx.healthy_fleet(**{"ai-rooted__antigravity": {
            "quota_groups": [fx.group("Gemini Models", 0.9, 0), fx.group("Claude Models", 0.8)],
            "model_ids": ["gemini-high", "claude-sonnet"]}})
        result = fx.run(fx.task(), fleet, pol=pol)[0]
        self.assertIn("allowance_exhausted", fx.codes(result, "rooted/agy"))
        self.assertNotIn("allowance_exhausted", fx.codes(result, "rooted/agy-claude") or [])

    def test_exhausted_providers_never_fall_back_to_paid(self):
        raw = copy.deepcopy(fx.policy())
        raw["workers"] = [w for w in raw["workers"] if w["worker_id"] in ("rooted/codex",)]
        raw["workers"].append({"worker_id": "rooted/api", "host_name": "ai-rooted", "provider": "claude",
                               "harness": "claude-native", "model": "opus", "cost_tier": "metered",
                               "allowance": "local", "strength": 4, "speed": 3, "context_window": 200000,
                               "capabilities": {"text": fx.ACCEPTED}})
        pol = routing.validate_policy(raw)
        fleet = fx.healthy_fleet(**{"ai-rooted__codex": {"quota_groups": [fx.group("codex", 0)]}})
        result = fx.run(fx.task(), fleet, pol=pol, local_health={"rooted/api": {"observed_at": fx.at(1),
                                                                                  "healthy": True}})[0]
        self.assertIsNone(result["recommendation"])
        self.assertIn("paid_resource_disallowed", fx.codes(result, "rooted/api"))

    def test_policy_rejects_bad_shared_resources(self):
        raw = copy.deepcopy(fx.policy())
        raw["shared_resources"] = [{"resource_id": "dell", "max_concurrent_sessions": 0}]
        with self.assertRaises(routing.RoutingError):
            routing.validate_policy(raw)
        raw["shared_resources"] = []
        raw["workers"][0]["shared_resource"] = "nope"
        with self.assertRaises(routing.RoutingError):
            routing.validate_policy(raw)

    def test_shipped_policy_keeps_dell_shared_planned_and_unqualified_for_code(self):
        pol = routing.load_policy()
        res = {r["resource_id"]: r for r in pol["shared_resources"]}["dell-ollama"]
        self.assertEqual(res["qualifications"]["supervised-workspace-write"], "failed")
        dell = [w for w in pol["workers"] if w.get("shared_resource") == "dell-ollama"]
        self.assertTrue(dell and all(w["status"] != "active" for w in dell))


class DellProbeTests(unittest.TestCase):
    def resolver(self, address):
        return lambda host, port: [(None, None, None, None, (address, port))]

    def test_lists_models_only_over_private_network(self):
        server = FakeServer({"/api/tags": {"models": [{"name": "gpt-oss-mac-ai:32k"}]},
                             "/api/ps": {"models": []}})
        obs = probe_mod.probe("http://dell.lan:11434", opener=server, resolver=self.resolver("192.168.1.20"),
                              now=NOW)
        self.assertTrue(obs["healthy"])
        self.assertEqual(obs["models"], ["gpt-oss-mac-ai:32k"])
        self.assertEqual({p for p, _, _ in server.seen}, {"/api/tags", "/api/ps"})
        state = probe_mod.as_routing_state(obs)
        self.assertEqual(state["dell-ollama"]["healthy"], True)
        public = probe_mod.probe("http://dell.example:11434", opener=server, resolver=self.resolver("8.8.8.8"))
        self.assertEqual((public["healthy"], public["error"]), (False, "endpoint_not_private"))
        down = probe_mod.probe("http://dell.lan:11434", opener=FakeServer({}), resolver=self.resolver("10.0.0.5"))
        self.assertFalse(down["healthy"])
        with self.assertRaises(probe_mod.ProbeError):
            probe_mod._get("http://10.0.0.5", "/api/generate", server, 1)


class ClassificationTests(unittest.TestCase):
    def test_inferred_fields_are_explained_and_explicit_fields_win(self):
        spec = {"repository": ot.REPO, "source_revision": ot.SRC, "task_branch": "feature/216-x",
                "objectives": ["Implement discovery"], "acceptance_criteria": ["Tests pass", "Docs"],
                "beneficiary": "rooted-psyche", "deadline": later(60 * 12).isoformat()}
        out = orch.classify(spec, now=NOW)
        sub = out["submission"]
        self.assertEqual(sub["capabilities"], ["text", "supervised-workspace-write"])
        self.assertEqual((sub["priority"], sub["urgency"], sub["supervision"]), ("urgent", "high", "supervised"))
        self.assertIn("capabilities", {i["field"] for i in out["inferred"]})
        review = orch.classify(dict(spec, objectives=["Review the routing policy"], priority="low"), now=NOW)
        self.assertEqual(review["submission"]["capabilities"], ["text", "read-only-development"])
        self.assertEqual(review["submission"]["priority"], "low")  # explicit wins
        self.assertEqual(orch.classify({"objectives": ["Summarize"]}, now=NOW)["submission"]["capabilities"],
                         ["text"])

    def test_unattended_supervision_refused(self):
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.classify({"objectives": ["x"], "supervision": "unattended"}, now=NOW)
        self.assertEqual(ctx.exception.code, "unattended_dispatch_disabled")


class ConcurrencyRegressionTests(unittest.TestCase):
    def test_private_directory_creation_tolerates_concurrent_creators(self):
        for _ in range(25):
            with tempfile.TemporaryDirectory() as tmp:
                target, errors = Path(tmp) / "a" / "b" / "c", []
                barrier = threading.Barrier(8)

                def create():
                    barrier.wait()
                    try:
                        ws.safe_private_dir(target, os.geteuid())
                    except Exception as exc:  # noqa: BLE001
                        errors.append(exc)

                threads = [threading.Thread(target=create) for _ in range(8)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
                self.assertEqual(errors, [])


class SyntheticLifecycleTests(lc.LifecycleCase):
    """Submit -> classify -> recommend -> approve -> provision -> launch plan -> verify -> prompt."""

    def dispatched(self):
        spec = {"repository": ot.REPO, "issue": 216, "source_revision": self.src, "task_branch": "feature/216-test",
                "objectives": ["Implement Phase 3"], "acceptance_criteria": ["Tests pass"],
                "beneficiary": "rooted-psyche", "capabilities": ["text"], "context_tokens": 16000}
        tid = orch.submit(self.store, orch.classify(spec, now=NOW)["submission"], now=NOW)["task_id"]
        rec = orch.recommend(self.store, tid, ot.rstate(), now=NOW)
        self.assertTrue(rec["recommendation"])
        orch.reserve(self.store, tid, "rooted/codex", ot.rstate(), now=NOW)  # operator choice within policy
        orch.approve(self.store, tid, "issue-216#approval", now=NOW)
        orch.provision(self.store, tid, self.rooted.provisioner(self.url), now=NOW)
        c, _ = client(omnigent_routes())
        caps = client_mod.host_capabilities(client_mod.discover(c, host_ids={"e" * 32}, now=NOW), "e" * 32)
        prep = orch.prepare_dispatch(self.store, tid, caps, now=NOW)
        body = prep["launch_request"]
        self.assertEqual((body["host_id"], body["model_override"], body["agent_id"]),
                         ("e" * 32, ot.CODEX_MODEL, "agent_codex_native"))
        self.assertEqual(body["labels"][adapter.LABEL_CONTEXT], "128000")
        session = {"id": "conv_9", "status": "idle", "labels": body["labels"], "host_online": True,
                   "runner_online": True, "pending_elicitations": [], "model_override": ot.CODEX_MODEL}
        return tid, body, session

    # ------------------------------------------------ billing enforcement (launch and prompt release)
    def provisioned(self):
        spec = {"repository": ot.REPO, "issue": 299, "source_revision": self.src, "task_branch": "feature/299-test",
                "objectives": ["Billing check"], "acceptance_criteria": ["Refused or verified"],
                "beneficiary": "rooted-psyche", "capabilities": ["text"], "context_tokens": 16000}
        tid = orch.submit(self.store, orch.classify(spec, now=NOW)["submission"], now=NOW)["task_id"]
        orch.recommend(self.store, tid, ot.rstate(), now=NOW)
        orch.reserve(self.store, tid, "rooted/codex", ot.rstate(), now=NOW)
        orch.approve(self.store, tid, "issue-299#approval", now=NOW)
        orch.provision(self.store, tid, self.rooted.provisioner(self.url), now=NOW)
        c, _ = client(omnigent_routes())
        caps = client_mod.host_capabilities(client_mod.discover(c, host_ids={"e" * 32}, now=NOW), "e" * 32)
        return tid, caps

    def events(self, tid, kind):
        rows = self.store.db.execute("SELECT payload FROM events WHERE task_id=? AND kind=? ORDER BY seq",
                                     (tid, kind)).fetchall()
        return [json.loads(r["payload"]) if r["payload"] else {} for r in rows]

    def refuse(self, tid, caps, billing, code, **kw):
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.prepare_dispatch(self.store, tid, caps, now=NOW, billing=billing, **kw)
        self.assertEqual(ctx.exception.code, "billing_refused")
        self.assertIn(code, [r["code"] for r in ctx.exception.facts["reasons"]])
        attempt = self.store.active_attempt(tid)
        self.assertEqual(attempt["state"], "planned")          # no launch request was prepared
        self.assertIsNone(attempt["launch_request_digest"])
        return ctx.exception

    def test_a_legacy_worktree_receipt_is_refused_by_default_with_no_fallback(self):
        tid, caps = self.provisioned()
        good = billing_fixtures.billing_for(self.store, tid, now=NOW)
        with self.assertRaises(adapter.AdapterError) as ctx:
            orch.production_prepare_dispatch(self.store, tid, caps, now=NOW, billing=good)  # production defaults
        self.assertEqual(ctx.exception.code, "launch_request_invalid")
        self.assertIn("session", json.dumps(ctx.exception.facts, default=str).lower())
        attempt = self.store.active_attempt(tid)
        self.assertEqual(attempt["state"], "planned")
        self.assertIsNone(attempt["launch_request_digest"])
        # only an explicit, deliberate opt-out reaches the legacy path
        orch.production_prepare_dispatch(self.store, tid, caps, now=NOW, billing=good,
                                         require_session_workspace=False)

    def test_launch_without_billing_authorization_is_refused_and_recorded(self):
        tid, caps = self.provisioned()
        self.refuse(tid, caps, None, "billing_authorization_missing")
        self.assertEqual(len(self.events(tid, "billing_refused")), 1)

    def record_with(self, tid, mutate=None, *, now=NOW):
        return billing_fixtures.billing_for(self.store, tid, now=now, mutate=mutate)

    def test_caller_supplied_evidence_is_not_accepted(self):
        tid, caps = self.provisioned()
        good = self.record_with(tid)
        for key in ("environment_names", "billing_evidence", "qualified_models", "quota", "cost_tier"):
            with self.assertRaises(orch.OrchestrationError) as ctx:
                orch.prepare_dispatch(self.store, tid, caps, now=NOW, billing=dict(good, **{key: []}))
            self.assertEqual(ctx.exception.code, "billing_input_invalid")
        self.refuse(tid, caps, {"authorization_id": "auth-" + "0" * 24}, "workspace_not_provisioned")

    def test_records_for_another_account_host_directory_or_route_refuse_the_launch(self):
        tid, caps = self.provisioned()
        route = lambda r: r["routes"][0]  # noqa: E731
        cases = [
            (lambda r: r.update(linux_account="someone-else"), "host_not_eligible"),
            (lambda r: r["host"].update(host_name="other-host"), "host_not_eligible"),
            (lambda r: r.update(workspace="/somewhere/else"), "workspace_not_provisioned"),
            (lambda r: r.update(state="revoked"), "authorization_revoked"),
            (lambda r: r.update(expires_at="2000-01-01T00:00:00Z"), "authorization_expired"),
            (lambda r: r.update(issued_at="2999-01-01T00:00:00Z"), "authorization_expired"),
            (lambda r: r.update(environment={"status": "unavailable"}), "unexpected_metered_credential"),
            (lambda r: route(r).update(model="other-model"), "model_not_qualified"),
            (lambda r: route(r).update(qualified=False), "model_not_qualified"),
            (lambda r: route(r).update(billing_status="paid"), "model_not_qualified"),
            (lambda r: route(r).update(billing_observed_at="2000-01-01T00:00:00Z"), "billing_stale"),
            (lambda r: route(r).update(provider="other-provider"), "billing_stale"),
            (lambda r: r.update(quota={"state": "exhausted"}), "quota_exhausted"),
            (lambda r: r.update(quota={"state": "unknown"}), "quota_unknown"),
        ]
        for mutate, code in cases:
            with self.subTest(code=code):
                self.refuse(tid, caps, self.record_with(tid, mutate), code)
        out = orch.prepare_dispatch(self.store, tid, caps, now=NOW, billing=self.record_with(tid))
        self.assertEqual(out["dispatch"], adapter.DISPATCH_DISABLED)
        self.assertEqual(self.events(tid, "dispatch_prepared")[-1]["billing_authorized"], True)

    def test_a_tampered_or_caller_writable_registry_is_not_evidence(self):
        tid, caps = self.provisioned()
        good = self.record_with(tid)
        path = Path(os.environ["ROOTEDOPS_AUTHZ_REGISTRY"]) / f"{good['authorization_id']}.json"
        record = json.loads(path.read_text())
        record["routes"][0]["billing_status"] = "verified_free"          # edited without re-sealing
        path.write_text(json.dumps(record))
        self.refuse(tid, caps, good, "registry_untrusted")
        good = self.record_with(tid)
        os.chmod(path, 0o666)
        self.addCleanup(lambda: path.exists() and os.chmod(path, 0o644))
        self.refuse(tid, caps, good, "registry_untrusted")
        os.chmod(path, 0o644)
        os.environ["ROOTEDOPS_AUTHZ_ISSUER_UIDS"] = "0"                   # files owned by the caller, not the issuer
        self.addCleanup(os.environ.__setitem__, "ROOTEDOPS_AUTHZ_ISSUER_UIDS", str(os.getuid()))
        if os.getuid() != 0:
            self.refuse(tid, caps, good, "registry_untrusted")

    def test_prompt_release_reverifies_billing_and_never_sends_after_a_refusal(self):
        tid, body, session = self.dispatched()
        orch.record_session(self.store, tid, session, now=later(1))
        self.assertEqual(orch.verify_model(self.store, tid, session, now=later(1))["status"], "verified")
        for mutate, code in ((None, "billing_authorization_missing"),
                             (lambda r: r.update(state="revoked"), "authorization_revoked"),
                             (lambda r: r.update(quota={"state": "exhausted"}), "quota_exhausted")):
            ref = None if mutate is None else self.record_with(tid, mutate, now=later(2))
            with self.assertRaises(orch.OrchestrationError) as ctx:
                orch.release_prompt(self.store, tid, now=later(2), billing=ref)
            self.assertEqual(ctx.exception.code, "billing_refused")
            self.assertIn(code, [r["code"] for r in ctx.exception.facts["reasons"]])
            self.assertEqual(self.events(tid, "prompt_released"), [])   # nothing was released
        out = orch.release_prompt(self.store, tid, now=later(2), billing=self.record_with(tid, now=later(2)))
        self.assertIn("Implement Phase 3", out["message"])

    def test_a_dispatch_prepared_before_billing_enforcement_cannot_release_a_prompt(self):
        tid, body, session = self.dispatched()
        orch.record_session(self.store, tid, session, now=later(1))
        orch.verify_model(self.store, tid, session, now=later(1))
        with self.store.transaction() as db:   # simulate a legacy prepared record without the billing marker
            for row in db.execute("SELECT seq, payload FROM events WHERE kind='dispatch_prepared'").fetchall():
                payload = json.loads(row["payload"])
                payload.pop("billing_authorized", None)
                db.execute("UPDATE events SET payload=? WHERE seq=?", (json.dumps(payload), row["seq"]))
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.release_prompt(self.store, tid, now=later(2))
        self.assertEqual(ctx.exception.code, "billing_not_authorized")

    def test_full_synthetic_lifecycle_with_discovered_session(self):
        tid, body, session = self.dispatched()
        c, _ = client(omnigent_routes([session]))
        listed = client_mod.rootedops_sessions(c)
        orch.record_session(self.store, tid, listed[0], now=later(1))
        with self.assertRaises(orch.OrchestrationError) as ctx:  # nothing verified yet
            orch.release_prompt(self.store, tid, now=later(1))
        self.assertEqual(ctx.exception.code, "model_unverified")
        self.assertEqual(orch.verify_model(self.store, tid, listed[0], now=later(1))["status"], "verified")
        out = orch.release_prompt(self.store, tid, now=later(2))
        self.assertIn("Implement Phase 3", out["message"])
        self.assertIn("effective context limit 128000", out["message"])
        self.assertEqual(out["send"], adapter.DISPATCH_DISABLED)
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.release_prompt(self.store, tid, now=later(3))
        self.assertEqual(ctx.exception.code, "prompt_already_released")

    def test_wrong_model_ends_attempt_without_prompt_and_awaits_handoff(self):
        tid, body, session = self.dispatched()
        orch.record_session(self.store, tid, session, now=later(1))
        result = orch.verify_model(self.store, tid, dict(session, llm_model="gpt-4o-paid"), now=later(1))
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual(self.store.task(tid)["state"], "awaiting_handoff")
        self.assertEqual(self.store.task(tid)["handoff_reason"], "wrong_model")
        with self.assertRaises(orch.OrchestrationError):
            orch.release_prompt(self.store, tid, now=later(2))

    def test_restart_reconciliation_from_discovery_never_duplicates(self):
        tid, body, session = self.dispatched()
        self.store.close()
        self.store = orch.Store(self.path, create=False)  # crash after prepare, before confirmation
        c, _ = client(omnigent_routes([dict(session, status="running")]))
        report = orch.reconcile(self.store, now=later(10), sessions=client_mod.rootedops_sessions(c))
        self.assertEqual(report["operator_required"], [])
        self.assertEqual(self.store.active_attempt(tid)["session_id"], "conv_9")
        self.assertEqual(self.store.task(tid)["state"], "running")  # adopted, not relaunched
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.prepare_dispatch(self.store, tid, ot.capabilities(), now=later(11))
        self.assertEqual(ctx.exception.code, "invalid_transition")
        # A listing that cannot be completed is not evidence of absence.
        c, _ = client(omnigent_routes([session]), fail={"/v1/sessions/conv_9"})
        self.assertIsNone(client_mod.rootedops_sessions(c))

    def test_interrupted_publication_blocks_handoff_until_verified(self):
        tid, body, session = self.dispatched()
        orch.record_session(self.store, tid, session, now=later(1))
        path = json.loads(self.store.active_attempt(tid)["workspace_receipt"])["path"]
        (Path(path) / "wip.md").write_text("unpublished\n")
        lc.git(path, "add", ".")
        lc.git(path, "commit", "-m", "wip")  # committed but never pushed: publication interrupted
        orch.record_failure(self.store, tid, {"code": "usage_limit_reached", "occurred_at": later(2).isoformat()},
                            now=later(2))
        record = orch.prepare_handoff(self.store, tid, "quota_exhausted", now=later(3),
                                      routing_state=ot.rstate(minutes=3))
        self.assertFalse(record["authorizable"])
        lc.git(path, "push", "origin", "HEAD:refs/heads/feature/216-test")  # operator completes publication
        cp = lc.git(path, "rev-parse", "HEAD")
        ws_id = json.loads(self.store.db.execute("SELECT workspace_receipt FROM attempts WHERE task_id=?",
                                                 (tid,)).fetchone()[0])["workspace_id"]
        receipt = {"kind": orch.CHECKPOINT_RECEIPT_KIND, "repository": ot.REPO, "branch": "feature/216-test",
                   "commit_sha": cp, "remote": "origin", "remote_verified_rev": cp, "dirty_count": 0,
                   "untracked_count": 0, "stash_count": 0, "unpublished_commits": 0, "workspace_id": ws_id,
                   "verified_at": later(4).isoformat()}
        orch.record_checkpoint(self.store, tid, {"receipt": receipt}, now=later(4),
                               remote_check=lc.git(self.remote, "rev-parse", "refs/heads/feature/216-test"))
        record = orch.prepare_handoff(self.store, tid, "quota_exhausted", now=later(4),
                                      routing_state=ot.rstate(minutes=4))
        self.assertTrue(record["authorizable"], record["blockers"])
        self.assertEqual(record["workspace_requirements"]["base_sha"], cp)


if __name__ == "__main__":
    unittest.main()
