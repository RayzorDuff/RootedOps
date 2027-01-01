"""Integrated #216/#212 lifecycle: orchestration requests fulfilled by real provisioning.

Uses real git against a local bare remote and synthetic Omnigent capabilities
and sessions; nothing is dispatched and no network or provider is contacted.
"""

import datetime as dt
import importlib.util
import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ot = _load("orchestration_test_fixtures", ROOT / "tests" / "test_ai_worker_orchestration.py")
ws = _load("ai_workspace_cleanup_lifecycle", ROOT / "scripts" / "ai_workspace_cleanup.py")
orch, adapter, later, NOW = ot.orch, ot.adapter, ot.later, ot.NOW
REPO = ot.REPO
GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
           "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), env=GIT_ENV, capture_output=True, text=True,
                          check=True).stdout.strip()


def commit(repo, name, branch=None):
    (Path(repo) / name).write_text(name + "\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", name)
    if branch:
        git(repo, "push", "origin", f"HEAD:refs/heads/{branch}")
    return git(repo, "rev-parse", "HEAD")


class Worker:
    """One synthetic worker account: its own home, runner config and registry."""

    def __init__(self, root, account, host_name):
        self.account, self.host_name = account, host_name
        self.home = root / f"home-{account}"
        self.home.mkdir(mode=0o700)
        (self.home / ".omnigent").mkdir(mode=0o700)
        (self.home / ".omnigent" / "config.yaml").write_text(
            f"host:\n  host_id: {'e' * 32}\n  name: {host_name}\nserver: https://omnigent.invalid\n",
            encoding="utf-8")
        self.policy = ws.default_policy(account, str(self.home))
        self.registry = self.home / ".config" / "rootedops" / "workspace-registry.json"

    def provisioner(self, clone_url, **kw):
        def run(request):
            return ws.provision_task_workspace(request, account=self.account, home=str(self.home),
                                               expected_uid=os.geteuid(), policy=self.policy,
                                               registry_path=self.registry, clone_url=clone_url, **kw)
        return run


class LifecycleCase(ot.StoreCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.tmp.name).resolve()
        self.remote = self.root / "RayzorDuff" / "RootedOps.git"
        self.remote.mkdir(parents=True)
        git(self.remote, "init", "--bare", "-b", "main")
        self.url = "file://" + str(self.remote)
        self.seed = self.root / "seed"
        git(self.root, "clone", self.url, str(self.seed))
        git(self.seed, "checkout", "-B", "main")
        self.src = commit(self.seed, "README.md", "main")
        # main moves on after the task's source revision was chosen
        self.tip = commit(self.seed, "later.md", "main")
        self.rooted = Worker(self.root, "ai-rooted", "ai-rooted")
        self.dank = Worker(self.root, "ai-dank", "ai-dank")

    def approved(self, spec=None, worker="rooted/codex"):
        tid = self.recommended(spec or ot.repo_spec(source_revision=self.src))
        orch.reserve(self.store, tid, worker, ot.rstate(), now=NOW)
        orch.approve(self.store, tid, "issue-216#approval", now=NOW)
        return tid


class ProvisioningTests(LifecycleCase):
    def test_missing_base_checkout_is_cloned_and_worktree_starts_at_exact_sha(self):
        tid = self.approved()
        self.assertFalse((self.rooted.home / "omnigent-workspaces").exists())
        out = orch.provision(self.store, tid, self.rooted.provisioner(self.url), now=NOW)
        self.assertFalse(out["already_provisioned"])
        receipt = json.loads(self.store.active_attempt(tid)["workspace_receipt"])
        self.assertEqual(receipt["base_repo_status"], "cloned")
        self.assertEqual(receipt["head_rev"], self.src)
        self.assertNotEqual(receipt["head_rev"], self.tip)
        self.assertEqual(git(receipt["path"], "rev-parse", "HEAD"), self.src)
        self.assertEqual(git(receipt["path"], "symbolic-ref", "--short", "HEAD"), "feature/216-test")
        self.assertTrue(receipt["start_verified"])
        self.assertEqual(receipt["authorization"]["read"], "verified_fetch")
        registry = json.loads(self.rooted.registry.read_text())
        roles = sorted(e["role"] for e in registry["workspaces"].values())
        self.assertEqual(roles, ["base_repo", "worktree"])
        # Idempotent: a second call neither reprovisions nor changes the receipt.
        again = orch.provision(self.store, tid, self.rooted.provisioner(self.url), now=later(1))
        self.assertTrue(again["already_provisioned"])
        # The launch request uses the provisioned worktree and never the default tip.
        prep = orch.prepare_dispatch(self.store, tid, ot.capabilities(), now=NOW)
        body = prep["launch_request"]
        self.assertEqual(body["workspace"], receipt["path"])
        self.assertEqual(body["git"], {"branch_name": "feature/216-test", "existing_worktree": True,
                                       "existing_branch": False})
        self.assertEqual(prep["dispatch"], adapter.DISPATCH_DISABLED)

    def test_existing_stale_base_is_fetched_and_logical_project_is_shared(self):
        tid = self.approved()
        orch.provision(self.store, tid, self.rooted.provisioner(self.url), now=NOW)
        first = json.loads(self.store.active_attempt(tid)["workspace_receipt"])
        newer = commit(self.seed, "newer.md", "main")  # unknown to the existing base clone
        tid2 = self.approved(ot.repo_spec(source_revision=newer, task_branch="feature/216-second",
                                          objectives=["Second task"]))
        orch.provision(self.store, tid2, self.rooted.provisioner(self.url), now=NOW)
        second = json.loads(self.store.active_attempt(tid2)["workspace_receipt"])
        self.assertEqual(second["base_repo_status"], "existing_fetched")
        self.assertEqual(second["head_rev"], newer)
        self.assertEqual(first["base_repo_path"], second["base_repo_path"])
        self.assertEqual(first["project_id"], second["project_id"])
        # Another worker's clone derives the same logical project.
        other = ws.provision_workspace(account="ai-dank", home=str(self.dank.home), expected_uid=os.geteuid(),
                                       policy=self.dank.policy, registry_path=self.dank.registry,
                                       repository=REPO, clone_url=self.url)
        self.assertEqual(other["project_id"], first["project_id"])

    def test_wrong_host_or_account_is_refused_before_any_change(self):
        tid = self.approved()
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.provision(self.store, tid, self.dank.provisioner(self.url), now=NOW)
        self.assertEqual(ctx.exception.facts["cause"], "execution_identity_mismatch")
        wrong_host = Worker(self.root, "ai-rooted-elsewhere", "ai-dank")
        wrong_host.account = "ai-rooted"
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.provision(self.store, tid, wrong_host.provisioner(self.url), now=NOW)
        self.assertEqual(ctx.exception.facts["cause"], "host_identity_mismatch")
        self.assertFalse((wrong_host.home / "omnigent-workspaces").exists())
        events = [e["kind"] for e in orch.history(self.store, tid)]
        self.assertEqual(events.count("workspace_provision_failed"), 2)
        self.assertEqual(self.store.task(tid)["state"], "provisioning")

    def test_unknown_or_unpublished_start_sha_and_remote_branch_collision(self):
        local_only = self.root / "local-only"
        git(self.root, "clone", self.url, str(local_only))
        unpublished = commit(local_only, "unpushed.md")
        tid = self.approved(ot.repo_spec(source_revision=unpublished))
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.provision(self.store, tid, self.rooted.provisioner(self.url), now=NOW)
        self.assertEqual(ctx.exception.facts["cause"], "start_sha_unavailable")
        commit(self.seed, "collide.md", "feature/216-collide")
        tid2 = self.approved(ot.repo_spec(source_revision=self.src, task_branch="feature/216-collide",
                                          objectives=["Collide"]))
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.provision(self.store, tid2, self.rooted.provisioner(self.url), now=NOW)
        self.assertEqual(ctx.exception.facts["cause"], "branch_exists_on_remote")

    def test_tampered_request_is_refused(self):
        tid = self.approved()
        request = orch.workspace_request(self.store, tid)
        request["base_sha"] = self.tip
        with self.assertRaises(ws.ProvisionError) as ctx:
            self.rooted.provisioner(self.url)(request)
        self.assertEqual(ctx.exception.code, "workspace_request_tampered")

    def test_write_access_requires_verified_push_permission(self):
        request = {"schema_version": 1, "kind": ws.TASK_REQUEST_KIND, "task_id": "task-w",
                   "attempt_id": "att-w", "dispatch_key": "dk-w", "owner_linux_account": "ai-rooted",
                   "omnigent_host_name": "ai-rooted", "recommendation_id": None, "workspace_type": "repository",
                   "repository": REPO, "base_sha": self.src, "branch": "feature/216-write",
                   "existing_branch": False, "write_access": True}
        request["request_digest"] = ws.canonical_digest(request)
        receipt = self.rooted.provisioner(self.url)(request)
        self.assertEqual(receipt["authorization"]["write"], "verified_push_dry_run")
        self.assertEqual(git(self.remote, "branch", "--list", "feature/216-write"), "")  # nothing pushed
        # Same account without push permission (a read-only push URL) is refused.
        base = receipt["base_repo_path"]
        git(base, "remote", "set-url", "--push", "origin", str(self.root / "no-such-remote.git"))
        request2 = dict(request, task_id="task-w2", branch="feature/216-write2")
        request2.pop("request_digest")
        request2["request_digest"] = ws.canonical_digest(request2)
        with self.assertRaises(ws.ProvisionError) as ctx:
            self.rooted.provisioner(self.url)(request2)
        self.assertEqual(ctx.exception.code, "repository_write_unauthorized")

    def test_concurrent_provisioning_serializes_clone_and_registry(self):
        tids = [self.approved(ot.repo_spec(source_revision=self.src, task_branch=f"feature/216-c{i}",
                                           objectives=[f"Concurrent {i}"])) for i in range(4)]
        errors = []

        def run(tid):
            try:
                store = orch.Store(self.path, create=False)
                try:
                    orch.provision(store, tid, self.rooted.provisioner(self.url), now=NOW)
                finally:
                    store.close()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=run, args=(t,)) for t in tids]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(errors, [])
        registry = json.loads(self.rooted.registry.read_text())
        roles = sorted(e["role"] for e in registry["workspaces"].values())
        self.assertEqual(roles, ["base_repo"] + ["worktree"] * 4)  # one clone, no lost update
        paths = {json.loads(self.store.active_attempt(t)["workspace_receipt"])["path"] for t in tids}
        self.assertEqual(len(paths), 4)

    def test_scratch_workspace_for_task_without_repository(self):
        tid = self.approved(ot.text_spec(), worker="rooted/codex")
        request = orch.workspace_request(self.store, tid)
        self.assertEqual(request["workspace_type"], "scratch")
        orch.provision(self.store, tid, self.rooted.provisioner(None), now=NOW)
        receipt = json.loads(self.store.active_attempt(tid)["workspace_receipt"])
        self.assertTrue(Path(receipt["path"]).is_dir())
        self.assertEqual(oct(Path(receipt["path"]).stat().st_mode & 0o777), "0o700")
        prep = orch.prepare_dispatch(self.store, tid, ot.capabilities(), now=NOW)
        self.assertEqual(prep["launch_request"]["workspace"], receipt["path"])
        self.assertNotIn("git", prep["launch_request"])

    def test_text_task_cannot_launch_without_a_workspace(self):
        tid = self.approved(ot.text_spec())
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.prepare_dispatch(self.store, tid, ot.capabilities(), now=NOW)
        self.assertEqual(ctx.exception.code, "workspace_receipt_missing")


class HandoffProvisioningTests(LifecycleCase):
    def run_until_quota_failure(self):
        tid = self.approved()
        orch.provision(self.store, tid, self.rooted.provisioner(self.url), now=NOW)
        prep = orch.prepare_dispatch(self.store, tid, ot.capabilities(), now=NOW)
        key = prep["launch_request"]["labels"][adapter.LABEL_DISPATCH]
        orch.record_session(self.store, tid, ot.session(key), now=later(1))
        path = json.loads(self.store.active_attempt(tid)["workspace_receipt"])["path"]
        cp = commit(path, "work.md", "feature/216-test")  # the agent publishes its work
        orch.record_failure(self.store, tid, {"code": "usage_limit_reached", "occurred_at": later(2).isoformat()},
                            now=later(2))
        receipt = {"kind": orch.CHECKPOINT_RECEIPT_KIND, "repository": REPO, "branch": "feature/216-test",
                   "commit_sha": cp, "remote": "origin", "remote_verified_rev": cp, "dirty_count": 0,
                   "untracked_count": 0, "stash_count": 0, "unpublished_commits": 0,
                   "workspace_id": json.loads(self.store.active_attempt(tid)["workspace_receipt"])["workspace_id"]
                   if self.store.active_attempt(tid) else None, "verified_at": later(3).isoformat()}
        return tid, cp, path, receipt

    def test_quota_handoff_resumes_published_checkpoint_on_another_worker(self):
        tid, cp, path, receipt = self.run_until_quota_failure()
        receipt["workspace_id"] = json.loads(self._last_attempt(tid)["workspace_receipt"])["workspace_id"]
        orch.record_checkpoint(self.store, tid, {"receipt": receipt, "satisfied_criteria": []}, now=later(3),
                               remote_check=git(self.remote, "rev-parse", "refs/heads/feature/216-test"))
        record = orch.prepare_handoff(self.store, tid, "quota_exhausted", now=later(3),
                                      routing_state=ot.rstate(minutes=3))
        self.assertTrue(record["authorizable"], record["blockers"])
        orch.authorize_handoff(self.store, tid, record["handoff_id"], "dank/agy", ot.rstate(minutes=3), now=later(3))
        orch.approve(self.store, tid, "issue-216#handoff", now=later(4))
        request = orch.workspace_request(self.store, tid)
        self.assertTrue(request["existing_branch"])
        self.assertEqual(request["base_sha"], cp)
        orch.provision(self.store, tid, self.dank.provisioner(self.url), now=later(4))
        new = json.loads(self.store.active_attempt(tid)["workspace_receipt"])
        self.assertEqual(new["base_repo_status"], "cloned")  # the replacement had no checkout
        self.assertEqual(git(new["path"], "rev-parse", "HEAD"), cp)
        self.assertEqual(git(new["path"], "rev-parse", "--abbrev-ref", "@{upstream}"), "origin/feature/216-test")
        # The original worker's workspace and unpublished-state evidence are untouched.
        self.assertTrue(Path(path).is_dir())
        self.assertEqual(git(path, "rev-parse", "HEAD"), cp)

    def test_handoff_refused_when_branch_moved_after_checkpoint(self):
        tid, cp, path, receipt = self.run_until_quota_failure()
        receipt["workspace_id"] = json.loads(self._last_attempt(tid)["workspace_receipt"])["workspace_id"]
        orch.record_checkpoint(self.store, tid, {"receipt": receipt, "satisfied_criteria": []}, now=later(3))
        record = orch.prepare_handoff(self.store, tid, "quota_exhausted", now=later(3),
                                      routing_state=ot.rstate(minutes=3))
        orch.authorize_handoff(self.store, tid, record["handoff_id"], "dank/agy", ot.rstate(minutes=3), now=later(3))
        orch.approve(self.store, tid, "issue-216#handoff", now=later(4))
        commit(path, "late.md", "feature/216-test")  # someone pushed after verification
        with self.assertRaises(orch.OrchestrationError) as ctx:
            orch.provision(self.store, tid, self.dank.provisioner(self.url), now=later(4))
        self.assertEqual(ctx.exception.facts["cause"], "handoff_branch_moved")

    def _last_attempt(self, tid):
        return self.store.db.execute("SELECT * FROM attempts WHERE task_id=? ORDER BY number DESC LIMIT 1",
                                     (tid,)).fetchone()


def lc_source():
    return (ROOT / "scripts" / "ai_workspace_cleanup.py").read_bytes()


class CliTests(LifecycleCase):
    def test_provision_task_cli_reports_structured_refusal(self):
        request = {"kind": "rootedops.workspace_request", "schema_version": 1}
        env = {**os.environ, "HOME": str(self.rooted.home)}
        proc = subprocess.run(["python3", str(ROOT / "scripts" / "ai_workspace_cleanup.py"), "provision-task",
                               "--request-json", json.dumps(request)], capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(json.loads(proc.stdout)["error"], "workspace_request_tampered")

    def test_invoke_worker_provision_maps_refusals_and_checks_identity(self):
        class Proc:
            def __init__(self, rc, out):
                self.returncode, self.stdout = rc, json.dumps(out).encode()

        calls = []

        def runner(cmd, **kw):
            calls.append(cmd)
            return Proc(2, {"error": "handoff_branch_moved", "detail": "moved", "facts": {"branch": "b"}})

        with self.assertRaises(ws.ProvisionError) as ctx:
            ws.invoke_worker_provision("ai-dank", {"kind": "x"}, runner=runner)
        self.assertEqual(ctx.exception.code, "handoff_branch_moved")
        self.assertEqual(calls[0][:6], ["sudo", "-n", "-H", "-u", "ai-dank", "--"])
        with self.assertRaises(ws.ProvisionError) as ctx:
            ws.invoke_worker_provision("ai-dank", {}, runner=lambda c, **k: Proc(0, {"linux_account": "ai-rooted"}))
        self.assertEqual(ctx.exception.code, "execution_identity_mismatch")
        sent = {}

        def echo(cmd, **kw):
            sent["digest"] = cmd[cmd.index("--source-digest") + 1]
            return Proc(0, {"linux_account": "ai-dank", "provisioner": {"revision": sent["digest"]}})

        self.assertEqual(ws.invoke_worker_provision("ai-dank", {}, runner=echo)["provisioner"]["revision"],
                         "sha256:" + __import__("hashlib").sha256(lc_source()).hexdigest())
        with self.assertRaises(ws.ProvisionError) as ctx:
            ws.invoke_worker_provision("ai-dank", {}, runner=lambda c, **k: Proc(
                0, {"linux_account": "ai-dank", "provisioner": {"revision": "sha256:" + "0" * 64}}))
        self.assertEqual(ctx.exception.code, "provisioner_mismatch")

    def test_adopted_legacy_base_keeps_task_worktrees_under_managed_root(self):
        legacy = self.rooted.home / "GitHub" / "RootedOps"
        legacy.parent.mkdir(mode=0o700)
        git(self.root, "clone", self.url, str(legacy))
        ws.adopt_workspaces([str(legacy)], "base_repo", account="ai-rooted", home=str(self.rooted.home),
                            expected_uid=os.geteuid(), registry_path=self.rooted.registry,
                            policy=self.rooted.policy)
        tid = self.approved()
        orch.provision(self.store, tid, self.rooted.provisioner(self.url), now=NOW)
        receipt = json.loads(self.store.active_attempt(tid)["workspace_receipt"])
        self.assertEqual(receipt["base_repo_path"], str(legacy))
        self.assertTrue(receipt["path"].startswith(str(self.rooted.home / "omnigent-workspaces" / "worktrees")))


if __name__ == "__main__":
    unittest.main()
