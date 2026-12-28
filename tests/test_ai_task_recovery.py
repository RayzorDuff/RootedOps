"""Regression tests for interrupted-task recovery and reassignment (#216).

Every test uses disposable Git repositories with a local bare origin and a
temporary orchestration store. The scenario mirrors the #195 incident: a
native worker exhausted its allowance mid-implementation with committed,
staged, unstaged and untracked work that had never been published.
"""

import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


rec = _load("ai_task_recovery", ROOT / "scripts" / "ai_task_recovery.py")
orch = rec.orch
routing = rec.routing
ofx = _load("orchestration_fixtures", ROOT / "tests" / "test_ai_worker_orchestration.py")
_load("billing_fixtures", ROOT / "tests" / "billing_fixtures.py").install(orch)
fx = ofx.fx
NOW = ofx.NOW
REPO = ofx.REPO
BRANCH = "feature/216-test"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@invalid"}


def later(minutes):
    return NOW + dt.timedelta(minutes=minutes)


def sh(cwd, *args):
    env = dict(os.environ, **GIT_ENV)
    env.pop("GIT_DIR", None)
    return subprocess.run(["git", "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false", *args], cwd=cwd,
                          env=env, check=True, capture_output=True, text=True).stdout.strip()


def authorization(tid, account="ai-rooted", actions=("publish", "handoff", "provision"), minutes=60):
    return {"kind": rec.AUTHORIZATION_KIND, "authorization_id": "auth-1", "operator": "operator",
            "approval_ref": "issue-216#recovery", "task_id": tid, "linux_account": account,
            "actions": list(actions), "expires_at": later(minutes).isoformat()}


ENDED = {"status": "quota_exhausted", "active_turn": False}
QUOTA = {"code": "usage_limit_reached", "occurred_at": later(2).isoformat()}


@unittest.skipUnless(shutil.which("git"), "git required")
class RecoveryCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.origin = self.tmp / "remotes" / "RayzorDuff" / "RootedOps.git"
        seed = self.tmp / "seed"
        seed.mkdir()
        sh(seed, "init", "-q")
        (seed / "README.md").write_text("seed\n")
        (seed / ".gitignore").write_text("__pycache__/\n")
        (seed / "app.py").write_text("print('v1')\n")
        sh(seed, "add", "-A")
        sh(seed, "commit", "-q", "-m", "seed")
        self.src = sh(seed, "rev-parse", "HEAD")
        self.origin.parent.mkdir(parents=True)
        sh(self.tmp, "clone", "-q", "--bare", str(seed), str(self.origin))
        self.ws = self.tmp / "worker" / "omnigent-workspaces" / "t1"
        sh(self.tmp, "clone", "-q", str(self.origin), str(self.ws))
        sh(self.ws, "checkout", "-q", "-b", BRANCH)
        self.store = orch.Store(self.tmp / "state" / "orch.sqlite3")
        self.root = self.tmp / "recovery"

    def tearDown(self):
        self.store.close()
        for p in self.tmp.rglob("*"):
            with __import__("contextlib").suppress(OSError):
                os.chmod(p, 0o700) if p.is_dir() else None
        shutil.rmtree(self.tmp)

    # ---- fixtures

    def running(self, worker="rooted/codex", spec_kw=None):
        spec = ofx.repo_spec(source_revision=self.src, task_branch=BRANCH, **(spec_kw or {}))
        tid = orch.submit(self.store, spec, now=NOW)["task_id"]
        orch.recommend(self.store, tid, self.rstate(), now=NOW)
        orch.reserve(self.store, tid, worker, self.rstate(), now=NOW)
        orch.approve(self.store, tid, "issue-216#approval", now=NOW)
        req = orch.workspace_request(self.store, tid)
        orch.record_workspace(self.store, tid, ofx.receipt_for(req, path=str(self.ws)), now=NOW)
        prep = orch.prepare_dispatch(self.store, tid, ofx.capabilities(), now=NOW)
        key = prep["launch_request"]["labels"][orch.adapter.LABEL_DISPATCH]
        orch.record_session(self.store, tid, ofx.session(key, sid="conv_agy_1"), now=NOW)
        return tid

    def rstate(self, minutes=0, envelopes=None, pol=None):
        return ofx.rstate(pol=pol or ofx.fleet_policy(probe=True), envelopes=envelopes, minutes=minutes)

    def interrupted_work(self):
        """The #195 shape: a local commit, then staged, unstaged and untracked edits."""
        (self.ws / "app.py").write_text("print('v2')\n")
        sh(self.ws, "commit", "-q", "-am", "local commit never pushed")
        (self.ws / "staged.py").write_text("STAGED = 1\n")
        sh(self.ws, "add", "staged.py")
        (self.ws / "README.md").write_text("seed\nunstaged edit\n")
        (self.ws / "new_module.py").write_text("def provider():\n    return 'free'\n")
        (self.ws / "__pycache__").mkdir()
        (self.ws / "__pycache__" / "x.pyc").write_bytes(b"\0")

    def recover(self, tid, minutes=3, **kw):
        kw.setdefault("failure_event", QUOTA)
        kw.setdefault("session", ENDED)
        kw.setdefault("authorization", authorization(tid))
        return rec.recover(self.store, tid, recovery_root=self.root, routing_state=self.rstate(minutes),
                           now=later(minutes), min_idle_seconds=0, process_refs=[], **kw)

    def remote_head(self):
        out = sh(self.tmp, "ls-remote", "--heads", str(self.origin), f"refs/heads/{BRANCH}")
        return out.split()[0] if out else None

    def status(self):
        return sh(self.ws, "status", "--porcelain=v1", "--untracked-files=all"), \
            sh(self.ws, "diff", "--cached", "--name-only")

    def assertRefused(self, code, fn, *a, **kw):
        with self.assertRaises(orch.OrchestrationError) as ctx:
            fn(*a, **kw)
        self.assertEqual(ctx.exception.code, code, ctx.exception.as_dict())
        return ctx.exception


class GitProbeLeftoverTests(unittest.TestCase):
    def test_only_a_running_probe_is_waited_for(self):
        with tempfile.TemporaryDirectory() as tmp:
            for argv, waits in ((["git", "update-index", "--test-untracked-cache"], True), (["sleep", "30"], False)):
                # A sleeping interpreter whose command line reads like the program being stood in for.
                stand_in = subprocess.Popen([argv[0], "-c", "import time; time.sleep(30)", *argv[1:]],
                                            executable=sys.executable, cwd=tmp)
                time.sleep(0.2)
                naps = []

                def nap(seconds, process=stand_in):
                    naps.append(seconds)
                    process.kill()
                    process.wait()

                try:
                    rec._wait_for_git_probes(tmp, os.getuid(), timeout=5, sleep=nap)
                    self.assertEqual(bool(naps), waits, argv)
                finally:
                    stand_in.kill()
                    stand_in.wait()

    def test_only_the_probe_files_git_leaves_behind_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            for name, text in (("mtime-test-Ab3xY9/newfile", "data"), ("mtime-test-Ab3xY9/new-dir/new", ""),
                               ("mtime-test-Ab3xY9/notes.md", ""), ("mtime-test-Zz9zZ9/newfile", "real work " * 9),
                               ("new-dir/new", "")):
                (Path(tmp) / name).parent.mkdir(parents=True, exist_ok=True)
                (Path(tmp) / name).write_text(text)
            self.assertEqual(sorted(n for _, _, n in rec._status_entries(tmp)),
                             ["mtime-test-Ab3xY9/notes.md", "mtime-test-Zz9zZ9/newfile", "new-dir/new"])


class InterruptedWorkTests(RecoveryCase):
    def test_allowance_exhaustion_before_publication_preserves_everything(self):
        tid = self.running()
        self.interrupted_work()
        before = self.status()
        out = self.recover(tid)
        # The original workspace and its index are untouched.
        self.assertEqual(self.status(), before)
        snap = out["snapshot"]["snapshot_commit"]
        self.assertEqual(self.remote_head(), snap)
        tree = sh(self.ws, "ls-tree", "-r", "--name-only", snap).splitlines()
        self.assertTrue({"app.py", "staged.py", "README.md", "new_module.py"} <= set(tree))
        self.assertNotIn("__pycache__/x.pyc", tree)
        self.assertEqual(sh(self.ws, "show", f"{snap}:README.md"), "seed\nunstaged edit")
        log = sh(self.ws, "log", "--format=%s", f"{self.src}..{snap}").splitlines()
        self.assertIn("local commit never pushed", log)
        # Restricted preservation outside Git.
        rdir = Path(out["snapshot"]["restricted_dir"])
        self.assertEqual(rdir.stat().st_mode & 0o777, 0o700)
        self.assertIn("staged.py", (rdir / "staged.patch").read_text())
        self.assertTrue((rdir / "untracked.tar").exists() and (rdir / "SHA256SUMS").exists())
        self.assertIn(out["snapshot"]["snapshot_ref"], sh(self.ws, "for-each-ref", "--format=%(refname)"))
        # Durable state: checkpoint verified, attempt ended, reservation consumed, handoff ready.
        self.assertTrue(out["checkpoint"]["verified"])
        self.assertEqual(out["task_state"], "awaiting_handoff")
        self.assertTrue(out["handoff"]["authorizable"], out["handoff"]["blockers"])
        self.assertIn("rooted/codex", out["handoff"]["exclusions"]["workers"])
        attempt = self.store.attempt(out["previous"]["attempt_id"])
        self.assertEqual(attempt["state"], "ended")
        self.assertFalse(self.store.db.execute(
            "SELECT 1 FROM reservations WHERE task_id=? AND state='active'", (tid,)).fetchone())
        # Session history and the attempt relationship are kept; the conversation is not transferred.
        self.assertEqual(out["previous"]["session_id"], "conv_agy_1")
        cont = out["continuation"]
        self.assertFalse(cont["conversation_transfer"])
        self.assertEqual(cont["start_from"], snap)
        self.assertEqual(cont["history"]["previous_session_id"], "conv_agy_1")
        self.assertTrue((rdir / "continuation.md").read_text().startswith(f"# Continuation of {tid}"))
        self.assertTrue(orch.status(self.store, tid)["history_intact"])

    def test_committed_but_unpublished_only(self):
        tid = self.running()
        (self.ws / "app.py").write_text("print('v3')\n")
        sh(self.ws, "commit", "-q", "-am", "only a commit")
        plan = rec.plan(self.store, tid, session=ENDED, remote_branch_sha=None, process_refs=[], now=later(3))
        self.assertEqual(plan["inventory"]["unpublished_commits"], 1)
        self.assertEqual(plan["inventory"]["staged"] + plan["inventory"]["untracked"], [])
        out = self.recover(tid)
        self.assertEqual(sh(self.ws, "show", f"{out['snapshot']['snapshot_commit']}:app.py"), "print('v3')")

    def test_untracked_sensitive_files_are_withheld_and_block_until_acknowledged(self):
        tid = self.running()
        (self.ws / "provider.py").write_text("X = 1\n")
        (self.ws / ".env").write_text("GROQ_API_KEY=placeholder\n")
        (self.ws / "leak.txt").write_text("key = gsk_" + "A" * 48 + "\n")
        out = self.recover(tid)
        tree = sh(self.ws, "ls-tree", "-r", "--name-only", out["snapshot"]["snapshot_commit"]).splitlines()
        self.assertIn("provider.py", tree)
        self.assertNotIn(".env", tree)
        self.assertNotIn("leak.txt", tree)
        self.assertEqual(sorted(p["path"] for p in out["inventory"]["sensitive_paths"]), [".env", "leak.txt"])
        self.assertNotIn("gsk_", json.dumps(out))  # contents are never reported
        self.assertFalse(out["checkpoint"]["verified"])  # withheld state counts as unpublished
        self.assertFalse(out["handoff"]["authorizable"])
        with open(Path(out["snapshot"]["restricted_dir"]) / "untracked.tar", "rb") as fh:
            self.assertIn(b".env", fh.read())  # preserved in the restricted copy


class RefusalTests(RecoveryCase):
    def test_missing_and_inaccessible_workspaces(self):
        tid = self.running()
        moved = self.tmp / "moved"
        self.ws.rename(moved)
        self.assertRefused("workspace_missing", self.recover, tid)
        moved.rename(self.ws)
        os.chmod(self.ws, 0)
        try:
            if os.access(self.ws, os.R_OK):
                self.skipTest("running with privileges that bypass permissions")
            self.assertRefused("workspace_inaccessible", self.recover, tid)
        finally:
            os.chmod(self.ws, 0o755)
        self.assertIsNone(self.remote_head())
        self.assertEqual(self.store.task(tid)["state"], "running")  # nothing recorded on refusal

    def test_uncertain_session_needs_operator_attestation(self):
        tid = self.running()
        self.interrupted_work()
        self.assertRefused("session_state_uncertain", self.recover, tid, session={"status": "unknown"})
        self.assertRefused("session_active", self.recover, tid, session={"status": "running"})
        self.assertIsNone(self.remote_head())
        out = self.recover(tid, session={"status": "unknown"},
                           authorization=authorization(tid, actions=("publish", "attest_quiescent")))
        self.assertIn("operator attestation auth-1", out["quiescence"]["basis"])

    def test_live_process_recent_writes_and_changing_state(self):
        tid = self.running()
        self.interrupted_work()
        inv = rec.inventory_workspace(str(self.ws), base_sha=self.src, process_refs=[4242])
        q = rec.assess_quiescence(inv, inv, ENDED, now=later(3), min_idle_seconds=0)
        self.assertIn("workspace_in_use", [b["code"] for b in q["blockers"]])
        q = rec.assess_quiescence(inv, inv, ENDED, now=dt.datetime.now(dt.timezone.utc), min_idle_seconds=600)
        self.assertIn("recent_writes", [b["code"] for b in q["blockers"]])
        (self.ws / "new_module.py").write_text("changed\n")
        inv2 = rec.inventory_workspace(str(self.ws), base_sha=self.src, process_refs=[])
        q = rec.assess_quiescence(inv, inv2, ENDED, now=later(3), min_idle_seconds=0)
        self.assertIn("workspace_changing", [b["code"] for b in q["blockers"]])

    def test_wrong_repository_branch_or_revision(self):
        tid = self.running()
        sh(self.ws, "checkout", "-q", "-b", "other-branch")
        self.assertRefused("checkout_mismatch", self.recover, tid)
        sh(self.ws, "checkout", "-q", BRANCH)
        sh(self.ws, "remote", "set-url", "origin", str(self.tmp / "remotes" / "Someone" / "Else.git"))
        self.assertRefused("repository_mismatch", self.recover, tid)
        sh(self.ws, "remote", "set-url", "origin", str(self.origin))
        sh(self.ws, "checkout", "-q", "--orphan", "tmp")
        sh(self.ws, "commit", "-q", "-m", "unrelated")
        sh(self.ws, "branch", "-q", "-D", BRANCH)
        sh(self.ws, "branch", "-q", "-m", BRANCH)
        self.assertRefused("checkout_mismatch", self.recover, tid)
        self.assertIsNone(self.remote_head())

    def test_workspace_other_than_recorded_is_refused(self):
        tid = self.running()
        other = self.tmp / "other"
        sh(self.tmp, "clone", "-q", str(self.origin), str(other))
        self.assertRefused("workspace_mismatch", self.recover, tid, workspace=str(other))

    def test_cross_account_boundaries(self):
        tid = self.running()
        self.interrupted_work()
        exc = self.assertRefused("cross_account_refused", rec.recover, self.store, tid, recovery_root=self.root,
                                 routing_state=self.rstate(3), now=later(3), failure_event=QUOTA, session=ENDED,
                                 authorization=authorization(tid), current_uid=os.getuid() + 1, process_refs=[],
                                 min_idle_seconds=0)
        self.assertIn("worker-side", json.dumps(exc.as_dict()))
        self.assertRefused("recovery_authorization_scope", self.recover, tid,
                           authorization=authorization(tid, account="ai-dank"))
        self.assertRefused("recovery_authorization_scope", self.recover, tid,
                           authorization=dict(authorization(tid), task_id="tsk-other"))
        self.assertRefused("recovery_authorization_expired", self.recover, tid,
                           authorization=authorization(tid, minutes=-1))
        self.assertRefused("recovery_authorization_required", self.recover, tid, authorization=None)
        self.assertIsNone(self.remote_head())

    def test_rate_limit_does_not_end_the_attempt(self):
        tid = self.running()
        self.interrupted_work()
        self.assertRefused("attempt_active", self.recover, tid,
                           failure_event={"code": "rate_limited", "occurred_at": later(2).isoformat()})
        self.assertIsNone(self.remote_head())

    def test_diverged_remote_is_never_forced(self):
        tid = self.running()
        self.interrupted_work()
        other = self.tmp / "other"
        sh(self.tmp, "clone", "-q", str(self.origin), str(other))
        sh(other, "checkout", "-q", "-b", BRANCH)
        (other / "x").write_text("x")
        sh(other, "add", "x")
        sh(other, "commit", "-q", "-m", "someone else")
        sh(other, "push", "-q", "origin", BRANCH)
        theirs = self.remote_head()
        self.assertRefused("remote_diverged", self.recover, tid)
        self.assertEqual(self.remote_head(), theirs)

    def test_settle_interval_detects_a_still_writing_worker(self):
        tid = self.running()
        self.interrupted_work()

        def worker_still_writing(seconds):
            (self.ws / "new_module.py").write_text("still writing\n")

        self.assertRefused("workspace_changing", self.recover, tid, settle_seconds=5, sleep=worker_still_writing)
        self.assertIsNone(self.remote_head())

    def test_stash_must_be_exported_by_hand(self):
        tid = self.running()
        (self.ws / "app.py").write_text("stashed\n")
        sh(self.ws, "stash", "-q")
        self.assertRefused("stash_present", self.recover, tid)

    def test_dry_run_writes_nothing(self):
        tid = self.running()
        self.interrupted_work()
        events = self.store.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        plan = rec.plan(self.store, tid, session=ENDED, process_refs=[], now=later(3))
        self.assertEqual(plan["kind"], rec.PLAN_KIND)
        self.assertTrue(plan["attempt_must_end"])
        self.assertTrue(plan["inventory"]["has_unpublished_work"])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], events)
        self.assertNotIn("refs/rootedops", sh(self.ws, "for-each-ref"))
        self.assertFalse(self.root.exists())


class EffectsAndIdempotencyTests(RecoveryCase):
    def test_interrupted_external_effects_block_replacement_and_are_never_replayed(self):
        tid = self.running()
        self.interrupted_work()
        effects = [{"kind": "github_comment", "idempotency_key": "issue-195-comment-1",
                    "detail": "comment may have been posted"}]
        out = self.recover(tid, effects=effects)
        self.assertTrue(out["uncertain_effects"])
        self.assertFalse(out["handoff"]["authorizable"])
        self.assertIn("effects_unresolved", [b["code"] for b in out["handoff"]["blockers"]])
        self.assertEqual(out["continuation"]["uncertain_effects"], out["uncertain_effects"])
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.authorize_handoff(self.store, tid, out["handoff"]["handoff_id"], "dank/agy", self.rstate(4),
                                   now=later(4))
        self.assertIn("effects_unresolved", json.dumps(ctx.exception.as_dict()))

    def test_repeated_recovery_returns_the_same_receipt(self):
        tid = self.running()
        self.interrupted_work()
        first = self.recover(tid)
        again = self.recover(tid, minutes=4, failure_event=None)
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["recovery_id"], first["recovery_id"])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM checkpoints WHERE task_id=?",
                                               (tid,)).fetchone()[0], 1)

    def test_concurrent_recovery_is_refused(self):
        tid = self.running()
        self.interrupted_work()
        rec._ensure_schema(self.store)
        other = orch.Store(self.tmp / "state" / "orch.sqlite3")
        with other.transaction() as db:
            db.execute("INSERT INTO recoveries VALUES (?,?,?,?,?,?,?)",
                       ("rec-other", tid, None, "in_progress", "{}", NOW.isoformat(), NOW.isoformat()))
        other.close()
        self.assertRefused("recovery_in_progress", self.recover, tid)
        self.assertIsNone(self.remote_head())

    def test_failed_recovery_can_be_retried(self):
        tid = self.running()
        self.interrupted_work()
        real = rec.publish
        rec.publish = lambda *a, **k: (_ for _ in ()).throw(orch.OrchestrationError("publication_failed", "x"))
        try:
            self.assertRefused("publication_failed", self.recover, tid)
        finally:
            rec.publish = real
        row = self.store.db.execute("SELECT state FROM recoveries WHERE task_id=?", (tid,)).fetchone()
        self.assertEqual(row["state"], "failed")
        out = self.recover(tid, minutes=4, failure_event=None)
        self.assertTrue(out["checkpoint"]["verified"])


class ReplacementTests(RecoveryCase):
    def test_free_resources_preferred_and_no_paid_fallback(self):
        pol = ofx.fleet_policy(probe=True)
        raw = json.loads(json.dumps(pol))
        metered = dict(next(w for w in raw["workers"] if w["worker_id"] == "dank/opencode-free"),
                       worker_id="dank/paid-api", cost_tier="metered")
        metered.pop("bounded_probe", None)
        raw["workers"].append(metered)
        pol = routing.validate_policy(raw)
        tid = self.running(spec_kw={"allow_bounded_probe": True})
        self.interrupted_work()
        out = rec.recover(self.store, tid, recovery_root=self.root, now=later(3), failure_event=QUOTA,
                          session=ENDED, authorization=authorization(tid), process_refs=[], min_idle_seconds=0,
                          routing_state=self.rstate(3, pol=pol))
        proposal = out["handoff"]["proposed_replacement"]
        self.assertIsNotNone(proposal["worker_id"], proposal)
        tier = next(w["cost_tier"] for w in pol["workers"] if w["worker_id"] == proposal["worker_id"])
        self.assertIn(tier, ("free", "local"), proposal)
        paid = next(r for r in proposal["rejected"] if r["worker_id"] == "dank/paid-api")
        self.assertIn("paid_resource_disallowed", [x["code"] for x in paid["reasons"]])

    def test_no_eligible_replacement(self):
        tid = self.running()
        self.interrupted_work()
        out = rec.recover(self.store, tid, recovery_root=self.root, now=later(3), failure_event=QUOTA,
                          session=ENDED, authorization=authorization(tid), process_refs=[], min_idle_seconds=0,
                          routing_state=self.rstate(3, envelopes=[]))
        self.assertFalse(out["handoff"]["authorizable"])
        self.assertIn("no_replacement_worker", [b["code"] for b in out["handoff"]["blockers"]])
        self.assertTrue(out["checkpoint"]["verified"])  # preservation does not depend on a replacement
        self.assertEqual(out["task_state"], "awaiting_handoff")

    def test_replacement_provisioned_at_recovered_commit_then_exhausts_too(self):
        tid = self.running()
        self.interrupted_work()
        seen = {}

        def provisioner(request):
            seen.update(request)
            return ofx.receipt_for(request, workspace_id="ws-" + "b" * 16, path=str(self.tmp / "replacement"))

        out = self.recover(tid, replacement="dank/agy", provisioner=provisioner)
        snap = out["snapshot"]["snapshot_commit"]
        self.assertEqual((seen["owner_linux_account"], seen["base_sha"], seen["existing_branch"]),
                         ("ai-dank", snap, True))
        self.assertEqual(out["task_state"], "provisioning")
        # The replacement continues from the exact checkpoint in its own workspace ...
        repl = self.tmp / "replacement"
        sh(self.tmp, "clone", "-q", "-b", BRANCH, str(self.origin), str(repl))
        self.assertEqual(sh(repl, "rev-parse", "HEAD"), snap)
        prep = orch.prepare_dispatch(self.store, tid, ofx.capabilities("ai-dank", "d" * 32), now=later(5),
                                     accept_first_turn_model_check=True)
        key = prep["launch_request"]["labels"][orch.adapter.LABEL_DISPATCH]
        orch.record_session(self.store, tid, ofx.session(key, sid="conv_agy_2"), now=later(5))
        (repl / "more.py").write_text("MORE = 2\n")
        # ... and exhausts its own allowance before publishing.
        out2 = rec.recover(self.store, tid, recovery_root=self.root, routing_state=self.rstate(8), now=later(8),
                           failure_event={"code": "usage_limit_reached", "occurred_at": later(7).isoformat()},
                           session=ENDED, authorization=dict(authorization(tid, account="ai-dank"), minutes=None),
                           process_refs=[], min_idle_seconds=0)
        snap2 = out2["snapshot"]["snapshot_commit"]
        self.assertEqual(sh(repl, "merge-base", snap, snap2), snap)  # completed work preserved and extended
        self.assertIn("more.py", out2["snapshot"]["files_in_commit"])
        self.assertEqual(out2["previous"]["session_id"], "conv_agy_2")
        self.assertIn("dank/agy", out2["handoff"]["exclusions"]["workers"])
        rejected = {r["worker_id"]: [x["code"] for x in r["reasons"]]
                    for r in out2["handoff"]["proposed_replacement"]["rejected"]}
        self.assertIn("rooted/codex", rejected)  # the first worker's exhaustion is remembered
        attempts = self.store.db.execute("SELECT attempt_id, session_id FROM attempts WHERE task_id=? "
                                         "ORDER BY number", (tid,)).fetchall()
        self.assertEqual([a["session_id"] for a in attempts], ["conv_agy_1", "conv_agy_2"])


if __name__ == "__main__":
    unittest.main()
