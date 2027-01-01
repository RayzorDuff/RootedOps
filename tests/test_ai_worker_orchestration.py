import copy
import datetime as dt
import importlib.util
import io
import json
import os
import re
from pathlib import Path
import contextlib
import stat
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


orch = _load("orchestration", ROOT / "scripts" / "ai_worker_orchestration.py")
billing_fixtures = _load("billing_fixtures", ROOT / "tests" / "billing_fixtures.py")
billing_fixtures.install(orch)  # legacy lifecycle tests supply a satisfying billing authorization implicitly
fx = _load("routing_fixtures", ROOT / "tests" / "test_ai_worker_routing.py")
routing = orch.routing
adapter = orch.adapter

NOW = fx.NOW
SRC = "1" * 40
CP1 = "c" * 40
CP2 = "d" * 40
REPO = "RayzorDuff/RootedOps"
CODEX_MODEL = "gpt-5.5-codex"


def later(minutes):
    return NOW + dt.timedelta(minutes=minutes)


def fleet_policy(probe=False):
    """Phase 1 fixture policy with ai-dank also authorized and pinned (cross-host handoff)."""
    raw = copy.deepcopy(fx.policy())
    for host in raw["hosts"]:
        if host["host_name"] == "ai-dank":
            host["omnigent_host_id"] = "d" * 32
            host["authorized_repositories"] = {REPO: "write"}
    for worker in raw["workers"]:
        if worker["worker_id"] == "rooted/codex":
            worker["model"] = CODEX_MODEL  # launch requires an exact model identifier
        if worker["worker_id"] == "dank/opencode-free" and probe:
            worker["bounded_probe"] = {"approval": "issue-216#probe", "max_minutes": 30,
                                       "max_context_tokens": 16000}
    return routing.validate_policy(raw)


def rstate(pol=None, envelopes=None, minutes=0):
    pol = pol or fleet_policy()
    envelopes = envelopes if envelopes is not None else fx.healthy_fleet()
    now = later(minutes)
    state = routing.ingest(envelopes, pol, now=now, profiles=fx.PROFILES, transport=fx.attested(envelopes))
    state["local_health"] = {}
    return {"policy": pol, "state": state, "failures": []}


def text_spec(**kw):
    spec = {"objectives": ["Summarize the routing policy"], "acceptance_criteria": ["Summary reviewed"],
            "beneficiary": "rooted-psyche", "capabilities": ["text"], "complexity": "routine",
            "expected_minutes": 120, "context_tokens": 16000}
    spec.update(kw)
    return spec


def repo_spec(**kw):
    spec = {"repository": REPO, "issue": 216, "objectives": ["Implement durable orchestration"],
            "acceptance_criteria": ["Tests pass", "Docs updated"], "source_revision": SRC,
            "task_branch": "feature/216-test", "beneficiary": "rooted-psyche", "capabilities": ["text"],
            "complexity": "routine", "expected_minutes": 30, "context_tokens": 16000, "priority": "high"}
    spec.update(kw)
    return spec


def capabilities(host="ai-rooted", host_id="e" * 32, **prereq):
    return {"kind": adapter.CAPABILITIES_KIND, "omnigent_version": "0.24.0", "host_id": host_id,
            "discovered_at": NOW.isoformat(),
            "host_name": host, "host_online": True, "prerequisites": prereq,
            "harnesses": {
                "codex-native": {"readiness": True, "agent_id": "agent_codex_native",
                                 "permission_modes": list(adapter.PERMISSION_MODES["codex-native"]),
                                 "elicitation": "jsonrpc", "resume": "warm_reattach", "fork_history": "rebuild",
                                 "model_catalog": [CODEX_MODEL]},
                "antigravity-native": {"readiness": True, "agent_id": "agent_agy_native",
                                       "permission_modes": ["default", "skip"], "elicitation": "none",
                                       "resume": "warm_reattach", "fork_history": "none",
                                       "model_catalog": ["gemini-high"]},
                "opencode-native": {"readiness": True, "agent_id": "agent_opencode", "permission_modes": [],
                                    "elicitation": "sse_permission", "resume": "warm_reattach",
                                    "fork_history": "preamble", "model_catalog": ["opencode/free"]},
            }}


def receipt_for(request, **kw):
    """A receipt as ai_workspace_cleanup.provision_task_workspace emits it."""
    receipt = {"kind": orch.WORKSPACE_RECEIPT_KIND, "request_digest": request["request_digest"],
               "workspace_type": request["workspace_type"], "task_id": request["task_id"],
               "attempt_id": request["attempt_id"], "dispatch_key": request["dispatch_key"],
               "workspace_id": "ws-" + "a" * 16, "linux_account": request["owner_linux_account"],
               "omnigent_host_name": request["omnigent_host_name"],
               "path": f"/home/{request['owner_linux_account']}/omnigent-workspaces/t1",
               "dirty_count": 0, "untracked_count": 0, "stash_count": 0, "unpublished_commits": 0,
               "provisioner": {"name": "rootedops.ai_workspace_cleanup", "revision": "sha256:" + "0" * 64}}
    if request["workspace_type"] == "repository":
        receipt.update({"repository": request["repository"], "branch": request["branch"],
                        "base_rev": request["base_sha"], "head_rev": request["base_sha"], "start_verified": True,
                        "authorization": {"read": "verified_fetch", "write": "verified_push_dry_run"
                                          if request["write_access"] else "not_required"}})
    receipt.update(kw)
    return receipt


def checkpoint(sha=CP1, remote=None, satisfied=(), minutes=0, **counts):
    receipt = {"kind": orch.CHECKPOINT_RECEIPT_KIND, "repository": REPO, "branch": "feature/216-test",
               "commit_sha": sha, "remote": "origin", "remote_verified_rev": sha if remote is None else remote,
               "dirty_count": 0, "untracked_count": 0, "stash_count": 0, "unpublished_commits": 0,
               "workspace_id": "ws-" + "a" * 16, "verified_at": later(minutes).isoformat()}
    receipt.update(counts)
    return {"receipt": receipt, "completed": ["store and lifecycle"],
            "tests": [{"command": "python3 -m unittest tests/test_x.py", "result": "passed"}],
            "outstanding": ["CLI docs"], "known_failures": [], "dependencies": ["#212 receipts"],
            "satisfied_criteria": list(satisfied)}


def session(dispatch_key, status="running", sid="conv_1", **extra):
    snap = {"id": sid, "status": status, "labels": {adapter.LABEL_DISPATCH: dispatch_key},
            "host_online": True, "runner_online": True, "pending_elicitations": []}
    snap.update(extra)
    return snap


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "state" / "orch.sqlite3"
        self.store = orch.Store(self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def submit(self, spec, minutes=0):
        return orch.submit(self.store, spec, now=later(minutes))["task_id"]

    def recommended(self, spec, minutes=0, rs=None):
        tid = self.submit(spec, minutes)
        orch.recommend(self.store, tid, rs or rstate(minutes=minutes), now=later(minutes))
        return tid

    def running(self, spec=None, worker="rooted/codex", minutes=0, sid="conv_1"):
        """Drive a repository task to running on ``worker`` (synthetic session)."""
        tid = self.recommended(spec or repo_spec(), minutes)
        orch.reserve(self.store, tid, worker, rstate(minutes=minutes), now=later(minutes))
        orch.approve(self.store, tid, "issue-216#approval", now=later(minutes))
        req = orch.workspace_request(self.store, tid)
        orch.record_workspace(self.store, tid, receipt_for(req), now=later(minutes))
        prep = orch.prepare_dispatch(self.store, tid, capabilities(), now=later(minutes))
        key = prep["launch_request"]["labels"][adapter.LABEL_DISPATCH]
        orch.record_session(self.store, tid, session(key, sid=sid), now=later(minutes))
        return tid, key

    def state(self, tid):
        return self.store.task(tid)["state"]


class SubmissionTests(StoreCase):
    def test_duplicate_submission_is_idempotent_and_deterministic(self):
        first = orch.submit(self.store, repo_spec(), now=NOW)
        again = orch.submit(self.store, repo_spec(), now=later(5))
        self.assertFalse(first["duplicate"])
        self.assertTrue(again["duplicate"])
        self.assertEqual(first["task_id"], again["task_id"])
        with tempfile.TemporaryDirectory() as other:
            s2 = orch.Store(Path(other) / "x.sqlite3")
            self.assertEqual(orch.submit(s2, repo_spec(), now=NOW)["task_id"], first["task_id"])
            s2.close()
        self.assertEqual(len(orch.queue(self.store)), 1)

    def test_idempotency_key_conflict_is_refused(self):
        orch.submit(self.store, repo_spec(idempotency_key="k1"), now=NOW)
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.submit(self.store, repo_spec(idempotency_key="k1", objectives=["Other"]), now=NOW)
        self.assertEqual(ctx.exception.code, "submission_conflict")

    def test_repository_task_needs_exact_revision_and_branch(self):
        for bad in ({"source_revision": "main"}, {"source_revision": "abc123"}, {"task_branch": "bad..branch"},
                    {"repository": "not a repo"}, {"objectives": []}, {"priority": "whenever"},
                    {"deadline": "tomorrow"}):
            with self.assertRaises(orch.OrchestrationError, msg=bad):
                orch.submit(self.store, repo_spec(**bad), now=NOW)
        with self.assertRaises(routing.RoutingError):
            orch.submit(self.store, repo_spec(complexity="huge"), now=NOW)

    def test_record_fields_and_queue_order(self):
        low = self.submit(text_spec(objectives=["a"], priority="low"))
        urgent = self.submit(text_spec(objectives=["b"], priority="urgent", deadline=later(60).isoformat()))
        high = self.submit(repo_spec())
        self.assertEqual([t["task_id"] for t in orch.queue(self.store)], [urgent, high, low])
        task = self.store.task(high)
        for field in ("repository", "issue", "objectives", "acceptance_criteria", "priority", "source_revision",
                      "task_branch", "routing_request"):
            self.assertIn(field, task)
        self.assertEqual(task["routing_request"]["task_id"], high)
        self.assertEqual(task["acceptance_criteria"][0], {"id": "ac-1", "text": "Tests pass", "status": "open"})

    def test_database_is_private(self):
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode) & 0o077, 0)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)


class LifecycleTests(StoreCase):
    def test_invalid_transitions_rejected(self):
        tid = self.submit(text_spec())
        for target in ("running", "completed", "checkpointed"):
            with self.assertRaises(orch.OrchestrationError) as ctx:
                with self.store.transaction():
                    self.store.transition(tid, target, NOW, actor="t")
            self.assertEqual(ctx.exception.code, "invalid_transition")
        with self.assertRaises(orch.OrchestrationError):
            orch.set_state(self.store, tid, "running", now=NOW)
        with self.assertRaises(orch.OrchestrationError):
            orch.approve(self.store, tid, "x", now=NOW)
        orch.cancel(self.store, tid, now=NOW)
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.recommend(self.store, tid, rstate(), now=NOW)
        self.assertEqual(ctx.exception.code, "invalid_transition")
        with self.assertRaises(orch.OrchestrationError) as ctx:
            with self.store.transaction():
                self.store.transition(tid, "submitted", NOW, actor="t")
        self.assertEqual(ctx.exception.code, "task_terminal")

    def test_every_listed_transition_targets_a_known_state(self):
        self.assertEqual(set(orch.TRANSITIONS), set(orch.STATES))
        for targets in orch.TRANSITIONS.values():
            self.assertTrue(targets <= set(orch.STATES))
        for terminal in orch.TERMINAL:
            self.assertFalse(orch.TRANSITIONS[terminal])

    def test_stale_version_is_a_conflict(self):
        tid = self.submit(text_spec())
        version = self.store.task(tid)["version"]
        orch.recommend(self.store, tid, rstate(), now=NOW)
        with self.assertRaises(orch.OrchestrationError) as ctx:
            with self.store.transaction():
                self.store.transition(tid, "cancelled", NOW, actor="t", expect_version=version)
        self.assertEqual(ctx.exception.code, "version_conflict")

    def test_full_repository_lifecycle_and_completion_guards(self):
        tid, key = self.running()
        self.assertEqual(self.state(tid), "running")
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.complete(self.store, tid, now=later(1))
        self.assertEqual(ctx.exception.code, "acceptance_outstanding")
        result = orch.record_checkpoint(self.store, tid, checkpoint(satisfied=["ac-1", "ac-2"], minutes=2),
                                        now=later(2))
        self.assertTrue(result["verified"])
        self.assertEqual(self.state(tid), "checkpointed")
        orch.complete(self.store, tid, now=later(3))
        status = orch.status(self.store, tid)
        self.assertEqual(status["task"]["state"], "completed")
        self.assertEqual(status["assignment"]["worker_id"], "rooted/codex")
        self.assertEqual(status["attempts"][0]["session_id"], "conv_1")
        self.assertEqual(status["attempts"][0]["workspace_id"], "ws-" + "a" * 16)
        self.assertEqual(status["reservations"][0]["state"], "consumed")
        self.assertTrue(status["history_intact"])
        kinds = [e["to"] for e in orch.history(self.store, tid) if e["to"]]
        self.assertEqual(kinds, ["submitted", "recommended", "awaiting_approval", "provisioning", "running",
                                 "checkpointed", "completed"])

    def test_history_tampering_is_detected(self):
        tid = self.recommended(text_spec())
        self.assertIsNone(self.store.verify_history(tid))
        self.store.db.execute("UPDATE events SET payload='{}' WHERE task_id=? AND seq=2", (tid,))
        self.assertEqual(self.store.verify_history(tid), 2)


class ReservationTests(StoreCase):
    # Gemini pool shared by rooted/agy and dank/agy: 0.5 remaining; each
    # 120-minute subscription task estimates 0.16; floor 0.05.

    def test_shared_pool_cannot_be_reserved_twice(self):
        tasks = [self.recommended(text_spec(objectives=[f"task {i}"])) for i in range(3)]
        rs = rstate()
        orch.reserve(self.store, tasks[0], "rooted/agy", rs, now=NOW)
        orch.reserve(self.store, tasks[1], "dank/agy", rs, now=NOW)  # other host, same pool
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.reserve(self.store, tasks[2], "rooted/agy", rs, now=NOW)
        self.assertEqual(ctx.exception.code, "reservation_conflict")
        self.assertIn("allowance_insufficient_for_duration", [r["code"] for r in ctx.exception.facts["reasons"]])
        self.assertEqual(self.state(tasks[2]), "recommended")
        # No fallback: the refused task holds nothing and got no other worker.
        self.assertIsNone(self.store.active_attempt(tasks[2]))
        ledger = orch.active_ledger(self.store)
        self.assertEqual(list(ledger.values()), [0.32])

    def test_concurrent_workers_serialize_on_the_shared_pool(self):
        tasks = [self.recommended(text_spec(objectives=[f"c{i}"])) for i in range(6)]
        rs = rstate()
        results, barrier = {}, threading.Barrier(len(tasks))

        def worker(tid, wid):
            store = orch.Store(self.path)
            barrier.wait()
            try:
                orch.reserve(store, tid, wid, rs, now=NOW)
                results[tid] = "ok"
            except orch.OrchestrationError as exc:
                results[tid] = exc.code
            finally:
                store.close()

        threads = [threading.Thread(target=worker, args=(t, "rooted/agy" if i % 2 else "dank/agy"))
                   for i, t in enumerate(tasks)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results.values()).count("ok"), 2)
        self.assertEqual(set(results.values()), {"ok", "reservation_conflict"})
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM reservations WHERE state='active'")
                         .fetchone()[0], 2)

    def test_one_active_reservation_and_attempt_per_task(self):
        tid = self.recommended(text_spec())
        orch.reserve(self.store, tid, "rooted/agy", rstate(), now=NOW)
        with self.store.transaction():
            self.store.transition(tid, "recommended", NOW, actor="t")
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.reserve(self.store, tid, "rooted/codex", rstate(), now=NOW)
        self.assertEqual(ctx.exception.code, "reservation_exists")

    def test_expiry_and_release_return_allowance(self):
        a, b, c = (self.recommended(text_spec(objectives=[x])) for x in "abc")
        rs = rstate()
        orch.reserve(self.store, a, "rooted/agy", rs, now=NOW)
        orch.reserve(self.store, b, "rooted/agy", rs, now=NOW)
        orch.release_reservation(self.store, b, now=later(1))
        orch.reserve(self.store, c, "rooted/agy", rs, now=later(1))  # released allowance reusable
        # The unapproved hold lapses (bounded by observation freshness); approval then fails.
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.approve(self.store, a, "late", now=later(20))
        self.assertEqual(ctx.exception.code, "reservation_missing")
        rows = {r["task_id"]: r["state"] for r in self.store.db.execute("SELECT task_id, state FROM reservations")}
        self.assertEqual(rows[a], "expired")
        self.assertIn("reservation_expired", [e["kind"] for e in orch.history(self.store, a)])

    def test_approval_requires_fresh_observation(self):
        tid = self.recommended(text_spec())
        res = orch.reserve(self.store, tid, "rooted/agy", rstate(), now=NOW, approval_hold_seconds=3600)
        # Observation 1 minute old, 900 s freshness: hold is capped at freshness.
        self.assertLessEqual(orch.parse_time(res["expires_at"]), later(14))
        orch.approve(self.store, tid, "ok", now=later(5))
        self.assertEqual(self.state(tid), "provisioning")

    def test_maintenance_hold_stops_new_work_and_reports_what_is_active(self):
        first = self.recommended(text_spec())
        orch.reserve(self.store, first, "rooted/agy", rstate(), now=NOW)
        orch.approve(self.store, first, "ok", now=NOW)
        second = self.recommended(text_spec(objectives=["Summarize the held policy"]))
        with self.assertRaisesRegex(orch.OrchestrationError, "reason_required"):
            orch.set_maintenance_hold(self.store, " ", now=NOW)
        orch.set_maintenance_hold(self.store, "upgrade", now=NOW)
        with self.assertRaisesRegex(orch.OrchestrationError, "maintenance_hold"):
            orch.reserve(self.store, second, "rooted/agy", rstate(), now=NOW)
        report = orch.drain_status(self.store)
        self.assertEqual([a["task_id"] for a in report["active"]], [first])
        self.assertEqual((report["drained"], report["unpreserved"]), (False, [first]))
        self.assertTrue(orch.clear_maintenance_hold(self.store)["cleared"])
        orch.reserve(self.store, second, "rooted/agy", rstate(), now=NOW)

    def test_hold_stops_approval_and_cancel_does_not_claim_the_session_stopped(self):
        tid = self.recommended(text_spec())
        orch.reserve(self.store, tid, "rooted/agy", rstate(), now=NOW)
        orch.set_maintenance_hold(self.store, "upgrade", now=NOW)
        with self.assertRaisesRegex(orch.OrchestrationError, "maintenance_hold"):
            orch.approve(self.store, tid, "ok", now=NOW)
        with self.assertRaisesRegex(orch.OrchestrationError, "maintenance_hold"):
            orch.prepare_dispatch(self.store, tid, {}, now=NOW)
        orch.clear_maintenance_hold(self.store)
        orch.approve(self.store, tid, "ok", now=NOW)
        # As if a launch request had been prepared and may have been sent.
        self.store.db.execute("UPDATE attempts SET state='dispatch_uncertain' WHERE task_id=?", (tid,))
        orch.cancel(self.store, tid, now=NOW)
        report = orch.drain_status(self.store)
        self.assertEqual((report["drained"], report["active"][0]["state"]), (False, "cancelled_unconfirmed"))
        self.assertIn("execution_may_still_run",
                      [i["issue"] for i in orch.reconcile(self.store, now=NOW)["operator_required"]])
        with self.assertRaisesRegex(orch.OrchestrationError, "evidence_required"):
            orch.confirm_stopped(self.store, tid, " ", now=NOW)
        orch.confirm_stopped(self.store, tid, "session stopped in the UI", now=NOW)
        self.assertTrue(orch.drain_status(self.store)["drained"])

    def test_stale_observation_cannot_reserve(self):
        tid = self.recommended(text_spec())
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.reserve(self.store, tid, "rooted/agy", rstate(), now=later(30))
        self.assertEqual(ctx.exception.code, "worker_ineligible")
        self.assertIn("observation_stale", [r["code"] for r in ctx.exception.facts["reasons"]])

    def test_unknown_allowance_stays_unknown_except_bounded_manual(self):
        tid = self.recommended(text_spec(expected_minutes=30))
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.reserve(self.store, tid, "dank/opencode-free", rstate(), now=NOW)
        self.assertIn("allowance_unknown", [r["code"] for r in ctx.exception.facts["reasons"]])
        for bad in ({"approval": "", "max_minutes": 30}, {"approval": "ok", "max_minutes": 61},
                    {"approval": "ok", "max_minutes": 10}):
            with self.assertRaises(orch.OrchestrationError):
                orch.reserve(self.store, tid, "dank/opencode-free", rstate(), now=NOW, bounded_manual=bad)
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.reserve(self.store, tid, "rooted/agy", rstate(), now=NOW,
                         bounded_manual={"approval": "ok", "max_minutes": 30})
        self.assertEqual(ctx.exception.code, "bounded_manual_not_applicable")
        res = orch.reserve(self.store, tid, "dank/opencode-free", rstate(), now=NOW,
                           bounded_manual={"approval": "issue-216#manual", "max_minutes": 45})
        self.assertEqual((res["kind"], res["fraction"], res["allowance"]), ("bounded_manual", None, "unknown"))
        other = self.recommended(text_spec(objectives=["other"], expected_minutes=30))
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.reserve(self.store, other, "dank/opencode-free", rstate(), now=NOW,
                         bounded_manual={"approval": "again", "max_minutes": 45})
        self.assertEqual(ctx.exception.code, "bounded_manual_active")

    def test_bounded_manual_does_not_override_hard_boundaries(self):
        # ai-dank holds no repository authorization in the Phase 1 fixture policy.
        rs = rstate(pol=fx.policy())
        tid = self.recommended(repo_spec(), rs=rs)
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.reserve(self.store, tid, "dank/opencode-free", rs, now=NOW,
                         bounded_manual={"approval": "ok", "max_minutes": 45})
        self.assertEqual(ctx.exception.code, "worker_ineligible")
        self.assertIn("repository_not_authorized", ctx.exception.facts["reasons"])

    def test_sponsorship_never_restricts_reservation(self):
        # A rooted-psyche task can reserve a dank-hosted worker.
        tid = self.recommended(text_spec())
        res = orch.reserve(self.store, tid, "dank/agy", rstate(), now=NOW)
        self.assertEqual(res["worker_id"], "dank/agy")

    def test_reconciliation_consumes_reservation_of_ended_attempt(self):
        tid, _ = self.running()
        orch.record_failure(self.store, tid, {"code": "usage_limit_reached", "occurred_at": later(1).isoformat()},
                            now=later(1))
        self.assertEqual(orch.status(self.store, tid)["reservations"][0]["state"], "consumed")
        self.assertEqual(orch.active_ledger(self.store), {})


class DispatchTests(StoreCase):
    def test_launch_request_is_valid_and_never_sent(self):
        tid = self.recommended(repo_spec())
        orch.reserve(self.store, tid, "rooted/codex", rstate(), now=NOW)
        orch.approve(self.store, tid, "ok", now=NOW)
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.prepare_dispatch(self.store, tid, capabilities(), now=NOW)
        self.assertEqual(ctx.exception.code, "workspace_receipt_missing")
        req = orch.workspace_request(self.store, tid)
        self.assertEqual((req["kind"], req["base_sha"], req["owner_linux_account"]),
                         (orch.WORKSPACE_REQUEST_KIND, SRC, "ai-rooted"))
        orch.record_workspace(self.store, tid, receipt_for(req), now=NOW)
        out = orch.prepare_dispatch(self.store, tid, capabilities(), now=NOW, permission_mode="ask-for-approval")
        body = out["launch_request"]
        self.assertEqual(out["dispatch"]["sent"], False)
        self.assertNotIn("harness_override", body)
        self.assertEqual(body["agent_id"], "agent_codex_native")
        self.assertEqual(body["host_id"], "e" * 32)
        self.assertEqual(body["workspace"], "/home/ai-rooted/omnigent-workspaces/t1")
        self.assertEqual(body["permission_mode"], "ask-for-approval")
        self.assertEqual(body["model_override"], CODEX_MODEL)
        self.assertEqual(body["labels"][adapter.LABEL_TASK], tid)
        self.assertEqual(body["labels"][adapter.LABEL_ATTEMPT], f"{tid}-a1")
        again = orch.prepare_dispatch(self.store, tid, capabilities(), now=later(1), permission_mode="ask-for-approval")
        self.assertTrue(again["already_prepared"])
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.prepare_dispatch(self.store, tid, capabilities(), now=later(1), permission_mode="read-only")
        self.assertEqual(ctx.exception.code, "duplicate_dispatch")

    def test_mismatched_or_dirty_workspace_receipt_rejected(self):
        tid = self.recommended(repo_spec())
        orch.reserve(self.store, tid, "rooted/codex", rstate(), now=NOW)
        orch.approve(self.store, tid, "ok", now=NOW)
        req = orch.workspace_request(self.store, tid)
        for bad in ({"linux_account": "ai-dank"}, {"base_rev": CP1}, {"dirty_count": 2},
                    {"request_digest": "0" * 64}, {"workspace_id": "nope"}, {"path": "relative/path"}):
            with self.assertRaises(orch.OrchestrationError, msg=bad) as ctx:
                orch.record_workspace(self.store, tid, receipt_for(req, **bad), now=NOW)
            self.assertEqual(ctx.exception.code, "workspace_receipt_rejected")

    def test_duplicate_dispatch_prevented(self):
        tid, key = self.running()
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.prepare_dispatch(self.store, tid, capabilities(), now=later(1))
        self.assertEqual(ctx.exception.code, "invalid_transition")
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.record_session(self.store, tid, session(key, sid="conv_2"), now=later(1))
        self.assertEqual(ctx.exception.code, "duplicate_dispatch")
        self.assertEqual(self.store.active_attempt(tid)["state"], "dispatch_uncertain")
        with self.assertRaises(orch.OrchestrationError):
            orch.record_session(self.store, tid, session("other-key"), now=later(1))

    def test_approval_blocked_session(self):
        tid, key = self.running()
        orch.record_session(self.store, tid, session(key, pending_elicitations=[{"elicitation_id": "e1"}]),
                            now=later(1))
        self.assertEqual(self.state(tid), "approval_blocked")
        orch.record_session(self.store, tid, session(key), now=later(2))
        self.assertEqual(self.state(tid), "running")

    def test_failed_session_classified_from_structured_code(self):
        tid, key = self.running()
        orch.record_session(self.store, tid, session(key, status="failed",
                                                     last_task_error={"code": "context_length_exceeded",
                                                                      "message": "ignored text"}), now=later(1))
        self.assertEqual(self.state(tid), "awaiting_handoff")
        self.assertEqual(self.store.task(tid)["handoff_reason"], "context_exhausted")


class FailureAndHandoffTests(StoreCase):
    def test_quota_exhaustion_cross_host_cross_harness_handoff(self):
        tid, _ = self.running()
        orch.record_checkpoint(self.store, tid, checkpoint(satisfied=["ac-1"], minutes=1), now=later(1))
        out = orch.record_failure(self.store, tid, {"code": "usage_limit_reached",
                                                    "occurred_at": later(2).isoformat()}, now=later(2))
        self.assertEqual(out["state"], "quota_blocked")
        self.assertEqual(out["failure"]["category"], "quota_exhausted")
        # The checkpoint predates the failure: work after it may be unpublished.
        record = orch.prepare_handoff(self.store, tid, "quota_exhausted", now=later(3), routing_state=rstate(minutes=3))
        self.assertFalse(record["authorizable"])
        self.assertIn("unpublished_state_unknown", [b["code"] for b in record["blockers"]])
        # A #212 inventory after the failure shows a clean workspace at a newer published commit.
        orch.record_checkpoint(self.store, tid, checkpoint(sha=CP2, minutes=4), now=later(4))
        record = orch.prepare_handoff(self.store, tid, "quota_exhausted", now=later(4), routing_state=rstate(minutes=4))
        self.assertTrue(record["authorizable"], record["blockers"])
        self.assertEqual(record["transfer"], "task")
        self.assertFalse(record["conversation_transfer"])
        self.assertEqual(record["checkpoint"]["commit_sha"], CP2)
        self.assertEqual(record["workspace_requirements"]["base_sha"], CP2)
        self.assertFalse(record["workspace_requirements"]["previous_workspace_reusable"])
        self.assertEqual(record["outstanding_acceptance"], ["ac-2"])
        self.assertEqual(record["previous"]["worker"]["worker_id"], "rooted/codex")
        self.assertEqual(record["previous"]["session_id"], "conv_1")
        self.assertIn("rooted/codex", record["exclusions"]["workers"])
        self.assertTrue(record["tests"])
        self.assertIn("quota_exhausted", [f["category"] for f in record["known_failures"] if "category" in f])
        stale = record["handoff_id"]
        record = orch.prepare_handoff(self.store, tid, "quota_exhausted", now=later(5), routing_state=rstate(minutes=5))
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.authorize_handoff(self.store, tid, record["handoff_id"], "rooted/codex", rstate(minutes=5),
                                   now=later(5))
        self.assertEqual(ctx.exception.code, "replacement_excluded")
        with self.assertRaises(orch.OrchestrationError) as ctx:  # superseded record
            orch.authorize_handoff(self.store, tid, stale, "dank/agy", rstate(minutes=5), now=later(5))
        self.assertEqual(ctx.exception.code, "handoff_not_prepared")
        record = orch.prepare_handoff(self.store, tid, "quota_exhausted", now=later(5), routing_state=rstate(minutes=5))
        out = orch.authorize_handoff(self.store, tid, record["handoff_id"], "dank/agy", rstate(minutes=5),
                                     now=later(5))
        self.assertEqual((out["replacement"], out["state"]), ("dank/agy", "awaiting_approval"))
        orch.approve(self.store, tid, "ok", now=later(6))
        req = orch.workspace_request(self.store, tid)
        self.assertEqual((req["owner_linux_account"], req["base_sha"], req["existing_branch"]),
                         ("ai-dank", CP2, True))
        orch.record_workspace(self.store, tid, receipt_for(req), now=later(6))
        with self.assertRaises(adapter.AdapterError) as ctx:  # agy cannot report its model before a turn
            orch.prepare_dispatch(self.store, tid, capabilities("ai-dank", "d" * 32), now=later(6))
        self.assertIn("model_unverifiable_before_turn", [r["code"] for r in ctx.exception.facts["reasons"]])
        prep = orch.prepare_dispatch(self.store, tid, capabilities("ai-dank", "d" * 32), now=later(6),
                                     accept_first_turn_model_check=True)
        body = prep["launch_request"]
        self.assertEqual((body["agent_id"], body["host_id"], body["model_override"]),
                         ("agent_agy_native", "d" * 32, "gemini-high"))
        self.assertEqual(body["labels"][adapter.LABEL_ATTEMPT], f"{tid}-a2")
        self.assertTrue(orch.status(self.store, tid)["history_intact"])

    def test_failed_publication_blocks_handoff(self):
        tid, _ = self.running()
        orch.record_failure(self.store, tid, {"code": "worker_disconnected"}, now=later(1))
        self.assertEqual(self.state(tid), "awaiting_handoff")
        bad = orch.record_checkpoint(self.store, tid, checkpoint(remote="e" * 40, minutes=2), now=later(2))
        self.assertFalse(bad["verified"])
        self.assertIn("publication_unverified", [r["code"] for r in bad["reasons"]])
        record = orch.prepare_handoff(self.store, tid, "worker_disconnected", now=later(2))
        self.assertIn("checkpoint_unverified", [b["code"] for b in record["blockers"]])
        # An independent ls-remote that disagrees also fails verification.
        out = orch.record_checkpoint(self.store, tid, checkpoint(minutes=3), now=later(3), remote_check="e" * 40)
        self.assertFalse(out["verified"])

    def test_unpublished_changes_block_handoff(self):
        tid, _ = self.running()
        orch.record_checkpoint(self.store, tid, checkpoint(minutes=1), now=later(1))
        orch.record_failure(self.store, tid, {"code": "authentication_failed"}, now=later(2))
        dirty = orch.record_checkpoint(self.store, tid, checkpoint(minutes=3, dirty_count=3, stash_count=1),
                                       now=later(3))
        self.assertEqual({r["code"] for r in dirty["reasons"]}, {"unpublished_changes"})
        record = orch.prepare_handoff(self.store, tid, "auth_failed", now=later(3))
        self.assertFalse(record["authorizable"])
        self.assertIn("checkpoint_unverified", [b["code"] for b in record["blockers"]])
        # auth failure never rotates to another identity of the same provider on that host.
        self.assertEqual(record["exclusions"]["host_providers"], [["ai-rooted", "codex"]])

    def test_wrong_harness_excludes_that_harness(self):
        tid, _ = self.running()
        orch.record_failure(self.store, tid, {"code": "wrong_harness_selected"}, now=later(1))
        orch.record_checkpoint(self.store, tid, checkpoint(minutes=2), now=later(2))
        record = orch.prepare_handoff(self.store, tid, "wrong_harness", now=later(2), routing_state=rstate(minutes=2))
        self.assertEqual(record["exclusions"]["harnesses"], ["codex-native"])
        rejected = {r["worker_id"] for r in record["proposed_replacement"]["rejected"]}
        self.assertNotIn("rooted/codex", rejected)  # excluded entirely, not merely rejected
        self.assertNotEqual(record["proposed_replacement"]["worker_id"], "rooted/codex")

    def test_context_exhaustion_does_not_block_allowance(self):
        tid, _ = self.running()
        out = orch.record_failure(self.store, tid, {"code": "context_length_exceeded", "context_tokens": 90000},
                                  now=later(1))
        self.assertEqual(out["state"], "awaiting_handoff")
        self.assertEqual(out["failure"]["allowance_effect"], "none")
        self.assertEqual(self.store.task(tid)["handoff_reason"], "context_exhausted")

    def test_rate_limit_keeps_attempt_and_duplicate_failure_is_idempotent(self):
        tid, _ = self.running()
        event = {"code": "http_429", "occurred_at": later(1).isoformat()}
        first = orch.record_failure(self.store, tid, event, now=later(1))
        second = orch.record_failure(self.store, tid, event, now=later(1))
        self.assertEqual(first["state"], "quota_blocked")
        self.assertTrue(second["duplicate"])
        self.assertEqual(self.store.active_attempt(tid)["state"], "dispatched")

    def test_uncertain_external_effects_are_never_replayed(self):
        tid, _ = self.running()
        eff = orch.record_effect(self.store, tid, {"kind": "git_push", "idempotency_key": "push-1"}, now=later(1))
        dup = orch.record_effect(self.store, tid, {"kind": "git_push", "idempotency_key": "push-1"}, now=later(1))
        self.assertTrue(dup["duplicate"])
        orch.record_failure(self.store, tid, {"code": "worker_disconnected", "external_effects": "uncertain"},
                            now=later(2))
        orch.record_checkpoint(self.store, tid, checkpoint(minutes=3), now=later(3))
        record = orch.prepare_handoff(self.store, tid, "worker_disconnected", now=later(3))
        self.assertEqual(record["replay"], "forbidden_until_resolved")
        self.assertEqual(len(record["uncertain_effects"]), 2)
        self.assertIn("effects_unresolved", [b["code"] for b in record["blockers"]])
        with self.assertRaises(orch.OrchestrationError):
            orch.resolve_effect(self.store, tid, eff["effect_id"], "confirmed", now=later(4))  # no longer intended
        for effect_id in record["uncertain_effects"]:
            orch.resolve_effect(self.store, tid, effect_id, "applied", now=later(4), evidence="remote shows push")
        record = orch.prepare_handoff(self.store, tid, "worker_disconnected", now=later(4))
        self.assertTrue(record["authorizable"], record["blockers"])
        self.assertEqual(record["replay"], "none_pending")

    def test_handoff_refused_while_dispatch_may_have_launched(self):
        tid = self.recommended(repo_spec())
        orch.reserve(self.store, tid, "rooted/codex", rstate(), now=NOW)
        orch.approve(self.store, tid, "ok", now=NOW)
        orch.record_workspace(self.store, tid, receipt_for(orch.workspace_request(self.store, tid)), now=NOW)
        orch.prepare_dispatch(self.store, tid, capabilities(), now=NOW)
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.prepare_handoff(self.store, tid, "operator_request", now=later(1))
        self.assertEqual(ctx.exception.code, "session_active")

    def test_never_started_task_hands_off_from_source_revision(self):
        tid = self.recommended(repo_spec())
        orch.reserve(self.store, tid, "rooted/codex", rstate(), now=NOW)
        record = orch.prepare_handoff(self.store, tid, "operator_request", now=later(1))
        self.assertEqual(record["preservation"], "not_started")
        self.assertTrue(record["authorizable"])
        self.assertEqual(record["workspace_requirements"]["base_sha"], SRC)


class RestartRecoveryTests(StoreCase):
    def prepared(self):
        tid = self.recommended(repo_spec())
        orch.reserve(self.store, tid, "rooted/codex", rstate(), now=NOW)
        orch.approve(self.store, tid, "ok", now=NOW)
        orch.record_workspace(self.store, tid, receipt_for(orch.workspace_request(self.store, tid)), now=NOW)
        prep = orch.prepare_dispatch(self.store, tid, capabilities(), now=NOW)
        return tid, prep["launch_request"]["labels"][adapter.LABEL_DISPATCH]

    def reopen(self):
        self.store.close()
        self.store = orch.Store(self.path, create=False)

    def test_interrupted_dispatch_becomes_uncertain_and_is_not_relaunched(self):
        tid, key = self.prepared()
        self.reopen()  # simulated crash between prepare and confirmation
        report = orch.reconcile(self.store, now=later(1))
        self.assertEqual(report["operator_required"], [])  # within the grace period
        report = orch.reconcile(self.store, now=later(10))
        self.assertEqual([i["issue"] for i in report["operator_required"]], ["dispatch_uncertain"])
        self.assertEqual(report["operator_required"][0]["evidence"], "no_listing")
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.prepare_dispatch(self.store, tid, capabilities(), now=later(10))
        self.assertEqual(ctx.exception.code, "duplicate_dispatch")
        with self.assertRaises(orch.OrchestrationError):
            orch.resolve_dispatch(self.store, tid, "not_dispatched", now=later(11), evidence="")
        orch.resolve_dispatch(self.store, tid, "not_dispatched", now=later(11), evidence="listing paged: none")
        again = orch.prepare_dispatch(self.store, tid, capabilities(), now=later(12))
        self.assertFalse(again["already_prepared"])
        self.assertEqual(again["launch_request"]["labels"][adapter.LABEL_DISPATCH], key)

    def test_reconcile_finds_launched_session_by_label(self):
        tid, key = self.prepared()
        self.reopen()
        unrelated = session("someone-else", sid="conv_x")
        report = orch.reconcile(self.store, now=later(10), sessions=[unrelated, session(key, sid="conv_9")])
        self.assertIn("session_found", [a["action"] for a in report["actions"]])
        self.assertEqual(self.state(tid), "running")
        self.assertEqual(self.store.active_attempt(tid)["session_id"], "conv_9")

    def test_reconcile_detects_duplicate_sessions(self):
        tid, key = self.prepared()
        report = orch.reconcile(self.store, now=later(10), sessions=[session(key, sid="a"), session(key, sid="b")])
        self.assertEqual([i["issue"] for i in report["operator_required"]], ["duplicate_sessions"])
        self.assertEqual(self.store.active_attempt(tid)["state"], "dispatch_uncertain")

    def test_disconnected_worker_after_restart(self):
        tid, key = self.running()
        self.reopen()
        report = orch.reconcile(self.store, now=later(5), sessions=[session(key, host_online=False,
                                                                            host_resumable=True)])
        self.assertEqual(self.state(tid), "paused")  # resumable: wait, do not hand off
        report = orch.reconcile(self.store, now=later(6), sessions=[])
        self.assertEqual(self.state(tid), "awaiting_handoff")
        self.assertEqual(self.store.task(tid)["handoff_reason"], "worker_disconnected")
        record = orch.prepare_handoff(self.store, tid, "worker_disconnected", now=later(7))
        self.assertIn(record["preservation"], ("unverified", "unknown"))
        self.assertFalse(record["authorizable"])
        self.assertTrue(report["expired_reservations"] == [] or isinstance(report["expired_reservations"], list))

    def test_reconcile_expires_reservations_and_flags_uncertain_effects(self):
        tid, key = self.running()
        orch.record_effect(self.store, tid, {"kind": "github_comment", "idempotency_key": "c1"}, now=later(1))
        report = orch.reconcile(self.store, now=later(200), sessions=[])
        self.assertTrue(report["expired_reservations"])
        self.assertIn("effect_uncertain", [i["issue"] for i in report["operator_required"]])

    def test_reconcile_without_listing_does_not_guess(self):
        tid, key = self.running()
        report = orch.reconcile(self.store, now=later(1))
        self.assertEqual([i["issue"] for i in report["operator_required"]], ["session_status_unavailable"])
        self.assertEqual(self.state(tid), "running")


class ReviewRegressionTests(StoreCase):
    """Independent review findings: no path may bypass the replacement gate."""

    def disconnect_with_uncertain_effect(self):
        tid, _ = self.running()
        orch.record_failure(self.store, tid, {"code": "worker_disconnected", "external_effects": "uncertain"},
                            now=later(1))
        return tid

    def test_reserve_enforces_handoff_blockers_and_exclusions(self):
        tid = self.disconnect_with_uncertain_effect()
        record = orch.prepare_handoff(self.store, tid, "worker_disconnected", now=later(2))
        self.assertFalse(record["authorizable"])
        for worker in ("rooted/codex", "dank/agy"):
            with self.assertRaises(orch.OrchestrationError, msg=worker) as ctx:
                orch.reserve(self.store, tid, worker, rstate(minutes=2), now=later(2))
            self.assertEqual(ctx.exception.code, "handoff_blocked")
        for effect_id in record["uncertain_effects"]:
            orch.resolve_effect(self.store, tid, effect_id, "not_applied", now=later(3), evidence="no remote change")
        orch.record_checkpoint(self.store, tid, checkpoint(minutes=3), now=later(3))
        orch.prepare_handoff(self.store, tid, "worker_disconnected", now=later(3))
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.reserve(self.store, tid, "rooted/codex", rstate(minutes=3), now=later(3))
        self.assertEqual(ctx.exception.code, "replacement_excluded")
        orch.reserve(self.store, tid, "dank/agy", rstate(minutes=3), now=later(3))
        self.assertEqual(self.state(tid), "awaiting_approval")

    def test_recommend_then_reserve_cannot_skip_preservation(self):
        tid, _ = self.running()
        orch.record_failure(self.store, tid, {"code": "usage_limit_reached", "external_effects": "uncertain"},
                            now=later(1))
        self.assertEqual(self.state(tid), "quota_blocked")
        result = orch.recommend(self.store, tid, rstate(minutes=1), now=later(1))
        self.assertNotEqual((result["recommendation"] or {}).get("worker_id"), "rooted/codex")
        self.assertIn("rooted/codex", self.store.task(tid)["recommendation"]["exclusions"]["workers"])
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.reserve(self.store, tid, "dank/agy", rstate(minutes=1), now=later(1))
        self.assertEqual(ctx.exception.code, "handoff_blocked")
        codes = [b["code"] for b in ctx.exception.facts["blockers"]]
        self.assertIn("effects_unresolved", codes)
        self.assertIn("checkpoint_unverified", codes)

    def test_session_close_after_mid_run_checkpoint_needs_new_receipt(self):
        tid, key = self.running()
        orch.record_checkpoint(self.store, tid, checkpoint(minutes=1), now=later(1))
        orch.record_session(self.store, tid, session(key, archived=True), now=later(2))
        self.assertEqual(self.state(tid), "awaiting_handoff")
        self.assertEqual(self.store.task(tid)["handoff_reason"], "session_ended")

    def test_recommend_refused_while_attempt_is_live(self):
        tid, _ = self.running()
        orch.record_checkpoint(self.store, tid, checkpoint(minutes=1), now=later(1))
        self.assertEqual(self.state(tid), "checkpointed")
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.recommend(self.store, tid, rstate(minutes=1), now=later(1))
        self.assertEqual(ctx.exception.code, "attempt_active")
        other, _ = self.running(repo_spec(objectives=["rate limited"]), sid="conv_rl")
        orch.record_failure(self.store, other, {"code": "http_429"}, now=later(1))
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.recommend(self.store, other, rstate(minutes=1), now=later(1))
        self.assertEqual(ctx.exception.code, "attempt_active")

    def test_bounded_probe_cannot_be_reserved_twice_for_one_worker(self):
        rs = rstate(pol=fleet_policy(probe=True))
        tasks = [self.recommended(text_spec(objectives=[f"p{i}"], expected_minutes=20,
                                            routing={"allow_bounded_probe": True}), rs=rs) for i in range(2)]
        self.assertTrue(self.store.task(tasks[0])["routing_request"]["allow_bounded_probe"])
        first = orch.reserve(self.store, tasks[0], "dank/opencode-free", rs, now=NOW)
        self.assertEqual((first["kind"], first["fraction"]), ("bounded_probe", None))
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.reserve(self.store, tasks[1], "dank/opencode-free", rs, now=NOW)
        self.assertEqual(ctx.exception.code, "bounded_probe_active")
        top_level = orch.submit(self.store, text_spec(objectives=["top"], allow_bounded_probe=True), now=NOW)
        self.assertTrue(top_level["task"]["routing_request"]["allow_bounded_probe"])

    def test_receipt_must_describe_previous_workspace_after_it_ended(self):
        tid, _ = self.running()
        orch.record_failure(self.store, tid, {"code": "worker_disconnected"}, now=later(4))
        stale = checkpoint(minutes=1)  # verified before the attempt ended, delivered late
        orch.record_checkpoint(self.store, tid, stale, now=later(5))
        record = orch.prepare_handoff(self.store, tid, "worker_disconnected", now=later(5))
        self.assertIn("unpublished_state_unknown", [b["code"] for b in record["blockers"]])
        other = checkpoint(minutes=5)
        other["receipt"]["workspace_id"] = "ws-" + "b" * 16  # some other clean checkout
        orch.record_checkpoint(self.store, tid, other, now=later(5))
        record = orch.prepare_handoff(self.store, tid, "worker_disconnected", now=later(5))
        self.assertIn("checkpoint_workspace_mismatch", [b["code"] for b in record["blockers"]])
        orch.record_checkpoint(self.store, tid, checkpoint(minutes=6), now=later(6))
        self.assertTrue(orch.prepare_handoff(self.store, tid, "worker_disconnected", now=later(6))["authorizable"])

    def test_lapsed_approval_hold_can_be_released_and_retried(self):
        tid = self.recommended(text_spec())
        orch.reserve(self.store, tid, "rooted/agy", rstate(), now=NOW, approval_hold_seconds=60)
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.approve(self.store, tid, "late", now=later(2))
        self.assertEqual(ctx.exception.code, "reservation_missing")
        out = orch.release_reservation(self.store, tid, now=later(2), reason="hold_lapsed")
        self.assertEqual(out["state"], "recommended")
        self.assertIsNone(self.store.active_attempt(tid))
        orch.reserve(self.store, tid, "rooted/agy", rstate(minutes=2), now=later(2))
        self.assertEqual(orch.status(self.store, tid)["attempts"][0]["state"], "ended")

    def test_release_refused_after_dispatch_prepared(self):
        tid = self.recommended(repo_spec())
        orch.reserve(self.store, tid, "rooted/codex", rstate(), now=NOW)
        orch.approve(self.store, tid, "ok", now=NOW)
        orch.record_workspace(self.store, tid, receipt_for(orch.workspace_request(self.store, tid)), now=NOW)
        orch.prepare_dispatch(self.store, tid, capabilities(), now=NOW)
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.release_reservation(self.store, tid, now=later(1))
        self.assertEqual(ctx.exception.code, "attempt_active")

    def test_reconcile_skips_attempts_changed_after_snapshot(self):
        tid = self.recommended(repo_spec())
        orch.reserve(self.store, tid, "rooted/codex", rstate(), now=NOW)
        orch.approve(self.store, tid, "ok", now=NOW)
        orch.record_workspace(self.store, tid, receipt_for(orch.workspace_request(self.store, tid)), now=NOW)
        key = orch.prepare_dispatch(self.store, tid, capabilities(), now=NOW)["launch_request"]["labels"][
            adapter.LABEL_DISPATCH]
        original, calls = self.store.transaction, []

        def interfering():
            calls.append(1)
            if len(calls) == 3:  # after the snapshot, before the per-attempt transaction
                other = orch.Store(self.path)
                orch.cancel(other, tid, now=later(9))
                other.close()
            return original()

        self.store.transaction = interfering
        report = orch.reconcile(self.store, now=later(10), sessions=[session(key, sid="a"), session(key, sid="b")])
        self.store.transaction = original
        self.assertIn("skipped_changed_concurrently", [a["action"] for a in report["actions"]])
        self.assertEqual(self.state(tid), "cancelled")
        self.assertIsNone(self.store.active_attempt(tid))

    def test_handoff_refused_while_session_runs(self):
        tid, _ = self.running()
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.prepare_handoff(self.store, tid, "operator_request", now=later(1))
        self.assertEqual(ctx.exception.code, "session_active")

    def test_duplicate_sessions_have_an_operator_resolution(self):
        tid, key = self.running()
        with self.assertRaises(orch.OrchestrationError):
            orch.record_session(self.store, tid, session(key, sid="conv_2"), now=later(1))
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.resolve_dispatch(self.store, tid, "not_dispatched", now=later(2), evidence="x")
        self.assertEqual(ctx.exception.code, "invalid_resolution")
        out = orch.resolve_dispatch(self.store, tid, "dispatched", session=session(key, sid="conv_1"),
                                    now=later(2), evidence="conv_2 stopped in Omnigent")
        self.assertEqual(out["state"], "running")
        self.assertEqual(self.store.active_attempt(tid)["state"], "dispatched")


class CommandLineTests(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = orch.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_submit_queue_status_history_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "o.sqlite3")
            spec = Path(tmp) / "spec.json"
            spec.write_text(json.dumps(repo_spec()))
            code, out, _ = self.run_cli("--db", db, "--now", NOW.isoformat(), "submit", str(spec))
            self.assertEqual(code, 0)
            tid = json.loads(out)["task_id"]
            code, out, _ = self.run_cli("--db", db, "--now", NOW.isoformat(), "submit", str(spec))
            self.assertTrue(json.loads(out)["duplicate"])
            code, out, _ = self.run_cli("--db", db, "queue")
            self.assertEqual([t["task_id"] for t in json.loads(out)], [tid])
            code, out, _ = self.run_cli("--db", db, "status", tid)
            self.assertEqual(json.loads(out)["task"]["state"], "submitted")
            code, out, _ = self.run_cli("--db", db, "history", tid)
            self.assertEqual(json.loads(out)[-1]["kind"], "duplicate_submission")
            code, _, err = self.run_cli("--db", db, "approve", tid, "--approval", "x")
            self.assertEqual((code, json.loads(err)["error"]), (3, "invalid_transition"))
            code, _, err = self.run_cli("--db", str(Path(tmp) / "missing.sqlite3"), "queue")
            self.assertEqual((code, json.loads(err)["error"]), (3, "store_missing"))

    def test_every_documented_operation_has_a_command(self):
        names = set(orch.build_parser()._subparsers._group_actions[0].choices)
        for required in ("submit", "queue", "recommend", "reserve", "record-checkpoint", "record-failure",
                         "prepare-handoff", "status", "history", "reconcile"):
            self.assertIn(required, names)
        doc = (ROOT / "docs" / "operations" / "omnigent.md").read_text()
        for name in names:
            self.assertRegex(doc, rf"[\s`]{re.escape(name)}\b", name)


if __name__ == "__main__":
    unittest.main()
