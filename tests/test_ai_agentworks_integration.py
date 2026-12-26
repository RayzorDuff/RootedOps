"""The cumulative issue-driven path: intake, approval, broker, provisioning, issuer, billing gates and release.

Real lifecycle, orchestration, adapter, broker, provisioners and authorization issuer on synthetic data. Only the
GitHub API, the Omnigent session snapshot, the host daemon's environment and the worker account lookup are fakes.
Nothing is sent, launched or spent. This is not live qualification.
"""
import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for extra in ("tests", "scripts"):
    sys.path.insert(0, str(ROOT / extra))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gb = _load("agentworks_broker_fixtures", ROOT / "tests" / "test_omnigent_github_broker.py")
il, life, orch = gb.il, gb.life, gb.il.orch
issuer = _load("agentworks_issuer", ROOT / "scripts" / "ai_session_authorize.py")
sw = _load("agentworks_session_workspace", ROOT / "scripts" / "ai_session_workspace.py")
authz = issuer.authz
NOW = il.NOW


class Issued:
    """Authorizations written by the real issuer for the active attempt's provisioned directory."""

    def issuer_setup(self):
        self.registry = self.root / "authz"
        env = mock.patch.dict(os.environ, {
            "ROOTEDOPS_AUTHZ_REGISTRY": str(self.registry), "ROOTEDOPS_AUTHZ_ISSUER_UIDS": str(os.getuid()),
            "ROOTEDOPS_AUTHZ_TEST": "1", "ROOTEDOPS_AUTHZ_TEST_HOME": str(self.rooted.home)})
        env.start()
        self.addCleanup(env.stop)
        account = SimpleNamespace(pw_name="ai-rooted", pw_dir=str(self.rooted.home), pw_uid=os.getuid(),
                                  pw_gid=os.getgid())
        for target, value in ((authz, ("utc_now", lambda: NOW)), (issuer.pwd, ("getpwnam", lambda name: account)),
                              (issuer, ("observe_daemon", lambda *a, **k: (["PATH"], "/usr/bin",
                                                                           str(self.rooted.home))))):
            patch = mock.patch.object(target, *value)
            patch.start()
            self.addCleanup(patch.stop)
        self.harness = self.root / "harness"
        self.harness.write_text("#!/bin/sh\n")
        self.harness.chmod(0o755)

    def authorize(self, tid, *extra, **over):
        attempt = self.store.active_attempt(tid)
        worker, receipt = json.loads(attempt["worker"]), json.loads(attempt["workspace_receipt"])
        stamp = issuer.stamp(authz.utc_now())
        attestation = {"kind": issuer.ATTESTATION_KIND, "harness": worker["harness"], "model": worker["model"],
                       "provider": worker["provider"], "billing_status": "subscription_included",
                       "billing_observed_at": stamp, "qualified": True, "attested_by": "synthetic-operator",
                       "quota": {"state": "available", "observed_at": stamp, "max_age_seconds": 3600}, **over}
        path = self.root / "attestation.json"
        path.write_text(json.dumps(attestation))
        path.chmod(0o600)
        argv = ["--registry", str(self.registry), "issue", "--account", "ai-rooted", "--host-id",
                worker["omnigent_host_id"], "--host-name", worker["host_name"], "--workspace", receipt["path"],
                "--repository", "RootedOps", "--origin", self.url, "--base-revision", receipt["base_rev"],
                "--branch", receipt["branch"], "--attestation", str(path), "--daemon-pid", "1",
                "--harness-executable", str(self.harness), *extra]
        record = issuer.issue(issuer.build_parser().parse_args(argv))
        return {"authorization_id": record["authorization_id"]}

    def dispatch(self, tid, reference, **kw):
        fn = getattr(orch, "production_prepare_dispatch", orch.prepare_dispatch)
        return fn(self.store, tid, il.ot.capabilities(), now=NOW, billing=reference, **kw)

    def bind(self, tid, receipt):
        return life.bind_session(self.store, tid, *self.inputs(receipt), now=NOW)

    def prompt(self, tid, receipt, reference):
        return life.release_prompt(self.store, self.gh, tid, *self.inputs(receipt), now=NOW, billing=reference)

    def events(self, tid, kind):
        return [e for e in orch.history(self.store, tid) if e["kind"] == kind]

    def approved_task(self):
        tid = self.submitted()["task_id"]
        orch.recommend(self.store, tid, il.fleet(), now=NOW)
        orch.reserve(self.store, tid, "rooted/codex", il.fleet(), now=NOW)
        orch.approve(self.store, tid, "operator#2", now=NOW)
        return tid


class GitHubAppPathTests(Issued, gb.LifecycleIntegrationTests):
    def setUp(self):
        super().setUp()
        self.issuer_setup()

    def ready(self):
        tid = self.approved_task()
        life.provision(self.store, tid, self.rooted.provisioner(self.url), now=NOW)
        return tid, json.loads(self.store.active_attempt(tid)["workspace_receipt"])

    def test_issuer_accepts_the_broker_workspace_and_the_prompt_is_released_once(self):
        tid, receipt = self.ready()
        manager = sw.Manager(self.rooted.home / "omnigent-workspaces",
                             {"kind": sw.POLICY_KIND, "schema_version": sw.SCHEMA_VERSION, "repositories": {},
                              "projects": {}})
        record = manager.load(receipt["session_id"])  # sealed record of the session-workspace format
        self.assertEqual(record["repositories"][0]["path"], receipt["path"])
        self.assertEqual(manager.inventory()["problems"], [])
        reference = self.authorize(tid)
        prepared = self.dispatch(tid, reference)
        self.assertNotIn("git", prepared["launch_request"])  # Omnigent creates no worktree from it
        self.bind(tid, receipt)
        self.assertIn("message", self.prompt(tid, receipt, reference))
        self.assertEqual(self.states(), ["active"])

    def test_missing_revoked_stale_and_mismatched_evidence_release_nothing_and_hold_access(self):
        tid, receipt = self.ready()
        reference = self.authorize(tid)
        self.dispatch(tid, reference)
        self.bind(tid, receipt)
        record_path = self.registry / f"{reference['authorization_id']}.json"
        original = record_path.read_text()

        def edited(**changes):
            record = json.loads(original)
            record.update(changes)
            record["digest"] = authz.digest(record)
            record_path.write_text(json.dumps(record))

        for name, change in (("missing", None), ("revoked", {"state": "revoked"}),
                             ("expired", {"expires_at": "2020-01-01T00:00:00Z"}),
                             ("stale billing observation", {"routes": [dict(json.loads(original)["routes"][0],
                                                                          billing_observed_at="2020-01-01T00:00:00Z")]}),
                             ("other account", {"linux_account": "ai-dank"}),
                             ("other directory", {"workspace": "/elsewhere"}),
                             ("other session", {"session_id": "conv_other"})):
            with self.subTest(name):
                if change:
                    edited(**change)
                error = self.refused("billing_refused", self.prompt, tid, receipt, change and reference)
                self.assertEqual(self.states(), ["suspended"], error)
                self.assertEqual(self.events(tid, "prompt_released"), [])
                record_path.write_text(original)
        self.assertIn("message", self.prompt(tid, receipt, reference))  # fresh evidence restores access
        self.assertEqual(self.states(), ["active"])

    def test_refused_dispatch_prepares_nothing_and_later_authorization_recovers(self):
        tid, receipt = self.ready()
        self.refused("billing_refused", self.dispatch, tid, None)
        self.assertEqual((self.states(), self.store.active_attempt(tid)["state"]), (["suspended"], "planned"))
        self.dispatch(tid, self.authorize(tid))
        self.assertEqual(self.states(), ["active"])

    def test_a_released_session_is_never_interrupted_by_a_later_refusal(self):
        tid, receipt = self.ready()
        reference = self.authorize(tid)
        self.dispatch(tid, reference)
        self.bind(tid, receipt)
        self.prompt(tid, receipt, reference)
        self.refused("billing_refused", self.prompt, tid, receipt, None)
        self.assertEqual(self.states(), ["active"])

    def test_unreachable_broker_never_turns_a_refusal_into_a_launch(self):
        tid, _receipt = self.ready()
        working = life.broker_call
        life.broker_call = mock.Mock(side_effect=life.LifecycleError("broker_refused", "unreachable"))
        self.addCleanup(setattr, life, "broker_call", working)
        self.refused("billing_refused", self.dispatch, tid, None)
        self.assertEqual(self.store.active_attempt(tid)["state"], "planned")
        self.assertEqual(len(self.events(tid, "billing_credentials")), 1)

    def test_authorization_of_a_replaced_attempt_does_not_carry_over(self):
        tid, receipt = self.ready()
        old = self.authorize(tid)
        self.dispatch(tid, old)
        self.work(tid, receipt)  # commit and publish the interrupted work
        later = NOW + dt.timedelta(minutes=10)
        orch.record_failure(self.store, tid, {"code": "usage_limit_reached", "occurred_at": later.isoformat()},
                            now=later)
        cp = life.checkpoint_receipt(receipt["path"], il.REPO, receipt["branch"], now=later, env=il.lt.GIT_ENV)
        orch.record_checkpoint(self.store, tid, {"receipt": cp}, now=later)
        state = il.fleet()
        handoff = orch.prepare_handoff(self.store, tid, "quota_exhausted", now=later, routing_state=state)
        orch.authorize_handoff(self.store, tid, handoff["handoff_id"], "rooted/claude-opus", state, now=later)
        orch.approve(self.store, tid, "operator#4", now=later)
        life.provision(self.store, tid, self.rooted.provisioner(self.url), now=later)
        fn = getattr(orch, "production_prepare_dispatch", orch.prepare_dispatch)
        self.refused("billing_refused", fn, self.store, tid, il.ot.capabilities(), now=later, billing=old)
        self.assertNotEqual(self.authorize(tid), old)

    def test_failed_provisioning_holds_access_and_a_retry_restores_it(self):
        tid = self.approved_task()

        def broken(request):
            raise RuntimeError("synthetic")

        self.refused("workspace_provision_failed", life.provision, self.store, tid, broken, now=NOW)
        self.assertEqual(self.states(), ["suspended"])
        life.provision(self.store, tid, self.rooted.provisioner(self.url), now=NOW)
        self.assertEqual(self.states(), ["active"])
        self.assertTrue(life.provision(self.store, tid, broken, now=NOW)["already_provisioned"])

    def test_the_ssh_provisioner_and_an_ssh_receipt_are_refused_for_an_app_task(self):
        tid = self.approved_task()
        request = orch.workspace_request(self.store, tid)
        manager = sw.Manager(self.root / "ssh-root", {"kind": sw.POLICY_KIND, "schema_version": sw.SCHEMA_VERSION,
                                                      "repositories": {}, "projects": {}})
        manager.account = "ai-rooted"
        with self.assertRaises(sw.SessionWorkspaceError) as ctx:
            manager.provision_task(request, observed_host_name="ai-rooted")
        self.assertEqual(ctx.exception.code, "git_auth_unsupported")
        legacy = self.rooted.provisioner(self.url)({**request, "git_auth": None, "request_digest": orch.digest(
            {k: v for k, v in request.items() if k not in ("git_auth", "request_digest")} | {"git_auth": None})})
        legacy["request_digest"] = request["request_digest"]
        error = self.refused("workspace_receipt_rejected", orch.record_workspace, self.store, tid, legacy, now=NOW)
        self.assertIn("workspace_git_auth_mismatch", [r["code"] for r in error.facts["reasons"]])

    def test_guarded_cleanup_removes_the_finished_app_clone(self):
        tid, receipt = self.ready()
        reference = self.authorize(tid)
        self.dispatch(tid, reference)
        self.bind(tid, receipt)
        self.prompt(tid, receipt, reference)
        sha, report = self.work(tid, receipt)
        life.record_report(self.store, tid, report, now=NOW)
        self.pull(receipt, sha)
        self.accept(tid)
        done = life.archive(self.store, tid, self.snapshot(receipt, archived=True), now=NOW)
        life.cleanup_access(self.store, tid, now=NOW)
        kw = dict(account="ai-rooted", home=str(self.rooted.home), policy=self.rooted.policy,
                  registry_path=self.rooted.registry,
                  now=(dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=60)).isoformat())
        plan = life.cleanup(done, **kw)
        result = life.cleanup(done, execute=True, approve_plan_id=plan.get("plan_id"), **kw)
        self.assertEqual(result["status"], "removed", (plan, result))
        self.assertFalse(Path(receipt["path"]).exists())
        life.record_cleanup(self.store, tid, result, now=NOW)
        self.assertEqual(self.states(), ["revoked", "revoked"])


class SshPathTests(Issued, il.Case):
    """SSH projects provision through ai_session_workspace.py and record the receipt."""

    def setUp(self):
        super().setUp()
        self.issuer_setup()

    def test_lifecycle_provision_refuses_before_creating_an_unusable_worktree(self):
        tid = self.approved_task()
        self.refused("session_workspace_required", life.provision, self.store, tid,
                     self.rooted.provisioner(self.url), now=NOW)
        self.assertFalse((self.rooted.home / "omnigent-workspaces").exists())

    def test_session_workspace_route_reaches_release(self):
        tid = self.approved_task()
        manager = sw.Manager(self.rooted.home / "omnigent-workspaces", {
            "kind": sw.POLICY_KIND, "schema_version": sw.SCHEMA_VERSION,
            "repositories": {"RootedOps": {"url": self.url, "slug": il.REPO, "default_branch": "main"}},
            "projects": {"RootedOps": {"repositories": ["RootedOps"]}}})
        manager.account = "ai-rooted"
        orch.record_workspace(self.store, tid, manager.provision_task(orch.workspace_request(self.store, tid),
                                                                      observed_host_name="ai-rooted"), now=NOW)
        receipt = json.loads(self.store.active_attempt(tid)["workspace_receipt"])
        reference = self.authorize(tid)
        self.dispatch(tid, reference)
        self.bind(tid, receipt)
        self.assertIn("message", self.prompt(tid, receipt, reference))

    def test_cli_requires_billing_to_release(self):
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            life.build_parser().parse_args(["prompt", "task-x", "--session", "s", "--discovery", "d",
                                            "--agent-dir", "a", "--hosts-file", "h"])
        self.assertIn("--billing", err.getvalue())


class HostWrapperCompositionTests(unittest.TestCase):
    """The launch gate (#309) and the GitHub host launcher (#317) wrap the same Omnigent 0.24.0 function."""

    def test_launcher_accepts_the_gated_runner_environment_builder(self):
        gate = _load("agentworks_host_gate", ROOT / "docker/omnigent/enforcement/rootedops_host_gate.py")
        launcher = _load("agentworks_host_launcher", ROOT / "scripts" / "omnigent_github_host.py")

        class Daemon:
            async def _handle_launch_impl(self, frame):
                return frame

            def _launch_failed(self, frame, message):
                return message

        def _build_runner_env(base_env, *, workspace):
            return dict(base_env)

        for mode in ("audit", "enforce"):
            with self.subTest(mode=mode):
                connect = SimpleNamespace(_build_runner_env=_build_runner_env, Daemon=Daemon)
                gate._apply(connect, {"ROOTEDOPS_HOST_ENFORCEMENT": mode})
                gated = connect._build_runner_env
                launcher.install(SimpleNamespace(), connect, "0.24.0")
                self.assertIsNot(connect._build_runner_env, gated)


def load_tests(loader, tests, pattern):
    """Only this file's cases: the imported fixture classes run from their own modules."""
    suite = unittest.TestSuite()
    for case in (GitHubAppPathTests, SshPathTests, HostWrapperCompositionTests):
        for name in sorted(n for n in vars(case) if n.startswith("test_")):
            suite.addTest(case(name))
    return suite


if __name__ == "__main__":
    unittest.main()
