"""The session workspace manager as the orchestration provisioner, and its binding into the Omnigent launch body.

Uses synthetic local Git remotes only; nothing here contacts a network, a provider or an Omnigent server.
"""
import copy
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ai_session_workspace as base  # noqa: E402  (shared synthetic-remote helpers)
import test_ai_worker_omnigent_adapter as adapter_tests  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sw = base.sw
adapter = adapter_tests.adapter
spec = importlib.util.spec_from_file_location("orchestration_for_launch_test",
                                              ROOT / "scripts" / "ai_worker_orchestration.py")
orch = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = orch
spec.loader.exec_module(orch)

HOST = "ai-rooted"


class LaunchBase(base.Base):
    def setUp(self):
        super().setUp()
        self.policy["repositories"]["Alpha"]["slug"] = "RayzorDuff/Alpha"
        self.mgr = self.manager("worker-root", self.policy)
        self.account = self.mgr.account

    def request(self, attempt="task-abc-a1", *, branch="feature/p0-launch", write=False, **over):
        req = {"schema_version": 1, "kind": orch.WORKSPACE_REQUEST_KIND, "task_id": "task-abc",
               "attempt_id": attempt, "dispatch_key": hashlib.sha256(attempt.encode()).hexdigest()[:32],
               "owner_linux_account": self.account, "omnigent_host_name": HOST, "recommendation_id": None,
               "workspace_type": "repository", "repository": "RayzorDuff/Alpha", "base_sha": self.a1,
               "branch": branch, "existing_branch": False, "write_access": write}
        req.update(over)
        req["request_digest"] = orch.digest({k: v for k, v in req.items() if k != "request_digest"})
        return req

    def receipt(self, req=None, **kw):
        return self.mgr.provision_task(req or self.request(), observed_host_name=HOST, **kw)


class ProvisionTaskTests(LaunchBase):
    def test_receipt_satisfies_the_orchestration_contract_and_is_an_independent_clone(self):
        req = self.request(write=True)
        receipt = self.receipt(req)
        self.assertEqual(orch.validate_workspace_receipt(receipt, req), [])
        self.assertEqual(receipt["authorization"], {"read": "verified_fetch", "write": "verified_push_dry_run"})
        path = Path(receipt["path"])
        self.assertTrue(receipt["path"].startswith(receipt["session_workspace"] + "/repositories/"))
        self.assertTrue((path / ".git").is_dir() and not (path / ".git" / "objects" / "info" / "alternates").exists())
        self.assertEqual(base.sh(path, "git", "rev-parse", "HEAD"), self.a1)  # the exact requested commit
        self.assertEqual(base.sh(path, "git", "branch", "--show-current"), "feature/p0-launch")
        self.assertNotEqual(os.path.realpath(path), os.path.realpath(self.shared))
        self.assertTrue(receipt["independent_clone"])

    def test_reprovisioning_the_same_attempt_is_idempotent_and_reports_dirt(self):
        req = self.request()
        first = self.receipt(req)
        (Path(first["path"]) / "work.txt").write_text("in progress\n")
        again = self.receipt(req)
        self.assertEqual((again["path"], again["workspace_id"]), (first["path"], first["workspace_id"]))
        self.assertEqual(again["worktree_status"], "already_exists")
        self.assertEqual(again["untracked_count"], 1)
        reasons = [r["code"] for r in orch.validate_workspace_receipt(again, req)]
        self.assertIn("workspace_not_clean", reasons)  # a launch never silently reuses a dirty directory

    def test_concurrent_attempts_get_separate_isolated_workspaces(self):
        one = self.receipt(self.request("task-abc-a1", branch="feature/one"))
        two = self.receipt(self.request("task-abc-a2", branch="feature/two"))
        self.assertNotEqual(one["path"], two["path"])
        (Path(one["path"]) / "only-in-one.txt").write_text("x\n")
        self.assertFalse((Path(two["path"]) / "only-in-one.txt").exists())
        base.sh(one["path"], "git", "add", "-A")
        base.sh(one["path"], "git", "commit", "-qm", "work in one")
        self.assertEqual(base.sh(two["path"], "git", "rev-parse", "HEAD"), self.a1)

    def test_what_the_manager_cannot_guarantee_is_refused(self):
        cases = [
            (dict(owner_linux_account="someone-else"), "execution_identity_mismatch"),
            (dict(workspace_type="scratch"), "scratch_unsupported"),
            (dict(existing_branch=True), "checkpoint_resume_unsupported"),
            (dict(repository="RayzorDuff/Unlisted"), "repository_not_authorized"),
            (dict(base_sha="main"), "request_invalid"),
        ]
        for over, code in cases:
            with self.subTest(code):
                with self.assertRaises(sw.SessionWorkspaceError) as ctx:
                    self.receipt(self.request(**over))
                self.assertEqual(ctx.exception.code, code)
        with self.assertRaises(sw.SessionWorkspaceError) as ctx:
            self.mgr.provision_task(self.request(), observed_host_name=None)
        self.assertEqual(ctx.exception.code, "host_identity_unverified")
        with self.assertRaises(sw.SessionWorkspaceError) as ctx:
            self.mgr.provision_task(self.request(), observed_host_name="another-host")
        self.assertEqual(ctx.exception.code, "host_identity_mismatch")
        self.assertEqual(list((self.mgr.root / "sessions").iterdir()), [])  # nothing was created by a refusal

    def test_unauthorized_write_is_refused_before_a_workspace_exists(self):
        self.policy["repositories"]["Alpha"]["url"] = str(Path(self.tmp) / "missing-remote")
        with self.assertRaises(sw.SessionWorkspaceError):
            self.receipt(self.request(write=True))
        self.assertEqual(list((self.mgr.root / "sessions").iterdir()), [])

    def test_cli_prints_the_receipt(self):
        req = self.request()
        env = {**os.environ, **base.IDENT, "PYTHONPATH": ""}
        policy = Path(self.tmp) / "policy.json"
        policy.write_text(json.dumps(self.policy, default=str))
        out = subprocess.run([sys.executable, str(ROOT / "scripts" / "ai_session_workspace.py"),
                              "--root", str(Path(self.tmp) / "cli-root"), "--policy", str(policy),
                              "provision-task", "--observed-host-name", HOST, "--request-json", json.dumps(req)],
                             capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 0, out.stderr + out.stdout)
        receipt = json.loads(out.stdout)
        self.assertEqual(orch.validate_workspace_receipt(receipt, req), [])


class LaunchBindingTests(LaunchBase):
    def build(self, receipt, **kw):
        task = dict(adapter_tests.TASK, repository="RayzorDuff/Alpha", task_branch="feature/p0-launch")
        w = adapter_tests.worker()
        args = dict(task=task, attempt=adapter_tests.ATTEMPT, worker=w, workspace_receipt=receipt,
                    capabilities=adapter_tests.discovered(), now=adapter_tests.NOW,
                    accept_first_turn_model_check=True)
        args.update(kw)
        return adapter.build_launch_request(**args)

    def managed_receipt(self):
        receipt = copy.deepcopy(self.receipt())
        receipt.update(linux_account="ai-rooted", omnigent_host_name="ai-rooted", repository="RayzorDuff/Alpha")
        return receipt

    def test_launch_binds_the_absolute_directory_without_a_git_option(self):
        receipt = self.managed_receipt()
        body = self.build(receipt, require_session_workspace=True)
        self.assertEqual(body["workspace"], receipt["path"])
        self.assertNotIn("git", body)  # no worktree is created from, or adopted into, anything shared
        self.assertEqual(body["labels"][adapter.LABEL_WORKSPACE_MANAGER], "session-workspace")
        self.assertNotIn("initial_items", body)

    def test_a_legacy_worktree_or_shared_checkout_is_refused_when_independence_is_required(self):
        legacy = dict(adapter_tests.RECEIPT, repository="RayzorDuff/Alpha")
        with self.assertRaises(adapter.AdapterError) as ctx:
            self.build(legacy, require_session_workspace=True)
        self.assertIn("session_workspace_required", [r["code"] for r in ctx.exception.facts["reasons"]])
        forged = self.managed_receipt()
        forged["path"] = str(self.shared)  # a shared project checkout presented as a session workspace
        with self.assertRaises(adapter.AdapterError) as ctx:
            self.build(forged, require_session_workspace=True)
        self.assertIn("workspace_path_invalid", [r["code"] for r in ctx.exception.facts["reasons"]])
        lying = self.managed_receipt()
        lying["independent_clone"] = False
        with self.assertRaises(adapter.AdapterError) as ctx:
            self.build(lying, require_session_workspace=True)
        self.assertIn("workspace_not_independent", [r["code"] for r in ctx.exception.facts["reasons"]])

    def test_runner_cwd_is_verified_before_the_prompt(self):
        receipt = self.managed_receipt()
        body = self.build(receipt)
        ok = adapter.verify_session_workspace({"workspace": receipt["path"]}, body, receipt)
        self.assertEqual(ok["status"], "verified")
        self.assertEqual(adapter.verify_session_workspace({}, body, receipt)["status"], "pending")
        wrong = adapter.verify_session_workspace({"cwd": str(self.shared)}, body, receipt)
        self.assertEqual(wrong["status"], "mismatch")
        unbound = dict(body, workspace=str(self.shared))
        self.assertEqual(adapter.verify_session_workspace({"cwd": receipt["path"]}, unbound, receipt)["status"],
                         "mismatch")

    def test_the_manager_itself_rejects_a_runner_started_elsewhere(self):
        receipt = self.managed_receipt()
        sid = receipt["session_id"]
        self.assertTrue(self.mgr.verify(sid, cwd=receipt["path"])["ok"])
        self.assertFalse(self.mgr.verify(sid, cwd=str(self.shared))["ok"])


if __name__ == "__main__":
    unittest.main()
