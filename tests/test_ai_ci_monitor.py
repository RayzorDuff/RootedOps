"""Deterministic safety and identity tests for the read-only GitHub monitor."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ai_ci_monitor as github_ci

SHA = "a" * 40
OTHER = "b" * 40
REPO = "example/repo"
APP = 15368
CI = github_ci.CheckIdentity("check-run", "regression", APP, 440162329)
STATUS = github_ci.CheckIdentity("commit-status", context="security/scan")


def check(name="regression", conclusion="success", *, app=APP, workflow_id=440162329,
          suite=100, ident=1, status="completed", created="2026-12-05T00:00:00Z",
          started="2026-12-05T00:00:01Z", head=SHA):
    return {"id": ident, "name": name, "app_id": app, "workflow_id": workflow_id,
            "check_suite_id": suite,
            "status": status, "conclusion": conclusion, "created_at": created,
            "started_at": started, "completed_at": created,
            "head_sha": head,
            "details_url": "https://github.com/example/repo/actions/runs/1"}


class FakeGH:
    def __init__(self, *, heads=None, checks=None, statuses=None, reviews=None,
                 workflows=None, base_repo=REPO, pr_number=7, state="OPEN"):
        self.heads = list(heads or [SHA])
        self.checks = checks or []
        self.statuses = statuses or []
        self.reviews = reviews or []
        self.workflows = workflows
        self.base_repo = base_repo
        self.pr_number = pr_number
        self.state = state
        self.commands = []
        self.environments = []
        self.timeouts = []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        self.environments.append(kwargs.get("env", {}))
        self.timeouts.append(kwargs.get("timeout"))
        args = command[1:]
        if args[:2] == ["pr", "view"]:
            head = self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
            output = {"number": self.pr_number, "headRefOid": head, "state": self.state,
                      "url": f"https://github.com/{self.base_repo}/pull/{self.pr_number}",
                      "baseRepository": {"nameWithOwner": self.base_repo}}
        elif any("check-runs" in arg for arg in args):
            output = self.checks
        elif any("actions/runs" in arg for arg in args):
            output = self.workflows if self.workflows is not None else [
                {"check_suite_id":item.get("check_suite_id"), "workflow_id":item.get("workflow_id"),
                 "path":f".github/workflows/{item.get('workflow_id')}.yml", "head_sha":SHA,
                 "event":"pull_request"}
                for item in self.checks
            ]
        elif any(arg.split("?", 1)[0].endswith("/status") for arg in args):
            output = self.statuses
        elif any("/reviews" in arg for arg in args):
            output = self.reviews
        else:
            raise AssertionError("unexpected GitHub operation")
        return subprocess.CompletedProcess(command, 0, json.dumps(output), "")


class GitHubCIMonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.receipt = Path(self.temp.name) / "private" / "receipt.json"

    def monitor(self, fake, required=(CI,), **kwargs):
        with patch.object(github_ci.shutil, "which", return_value="/usr/bin/gh"):
            return github_ci.monitor_pr(REPO, 7, SHA, required,
                                        receipt_path=self.receipt, runner=fake, **kwargs)

    def test_identity_includes_app_workflow_id_and_name_from_real_api_join(self):
        fake = FakeGH(checks=[
            check(ident=1, conclusion="success"),
            check(app=42, workflow_id=440162330, suite=101, ident=2, conclusion="failure"),
            check(app=APP, workflow_id=440162330, suite=102, ident=3, conclusion="failure"),
        ])
        result = self.monitor(fake)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["checks"][CI.key]["state"], "success")
        self.assertEqual(len(result["checks"]), 1)

    def test_missing_or_conflicting_workflow_provenance_cannot_pass(self):
        record = check()
        record["check_suite_id"] = 999
        with patch.object(github_ci.shutil, "which", return_value="/usr/bin/gh"):
            observed = github_ci._checks(REPO, SHA, runner=FakeGH(checks=[record], workflows=[]))
        self.assertEqual(github_ci.evaluate_checks([CI], observed)["checks"][CI.key]["state"], "missing")

        duplicate_suite = [check(workflow_id=440162329, suite=100),
                           check(workflow_id=440162330, suite=100, ident=2)]
        with patch.object(github_ci.shutil, "which", return_value="/usr/bin/gh"):
            observed = github_ci._checks(REPO, SHA, runner=FakeGH(checks=duplicate_suite))
        self.assertEqual(github_ci.evaluate_checks([CI], observed)["checks"][CI.key]["state"], "missing")

    def test_queued_rerun_without_started_at_supersedes_old_success(self):
        with patch.object(github_ci.shutil, "which", return_value="/usr/bin/gh"):
            observed = github_ci._checks(REPO, SHA, runner=FakeGH(checks=[
                check(ident=1, conclusion="success", created="2026-12-05T00:00:00Z"),
                check(ident=2, conclusion=None, status="queued", created="2026-12-05T00:01:00Z", started=None),
            ]))
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0].state, "pending")

    def test_same_identity_conflict_is_ambiguous(self):
        records = [check(ident=5, conclusion="success"), check(ident=5, conclusion="failure")]
        with patch.object(github_ci.shutil, "which", return_value="/usr/bin/gh"):
            observed = github_ci._checks(REPO, SHA, runner=FakeGH(checks=records))
        self.assertEqual(observed[0].state, "ambiguous")
        result = github_ci.evaluate_checks([CI], observed)
        self.assertFalse(result["complete"])
        self.assertEqual(result["checks"][CI.key]["state"], "ambiguous")

    def test_stale_skipped_cancelled_and_missing_never_accept(self):
        for record, wanted in [
            (check(head=OTHER), "stale"),
            (check(conclusion="skipped"), "skipped"),
            (check(conclusion="cancelled"), "cancelled"),
        ]:
            with patch.object(github_ci.shutil, "which", return_value="/usr/bin/gh"):
                observed = github_ci._checks(REPO, SHA, runner=FakeGH(checks=[record]))
            result = github_ci.evaluate_checks([CI], observed)
            self.assertFalse(result["complete"])
            self.assertEqual(result["checks"][CI.key]["state"], wanted)
        result = github_ci.evaluate_checks([CI], [])
        self.assertEqual(result["checks"][CI.key]["state"], "missing")
        self.assertFalse(result["complete"])

    def test_commit_status_identity_is_distinct_from_check_run_name(self):
        observed = [github_ci.CheckState(CI, "success"),
                    github_ci.CheckState(STATUS, "failure")]
        result = github_ci.evaluate_checks([CI], observed)
        self.assertTrue(result["complete"])
        status_result = github_ci.evaluate_checks([STATUS], observed)
        self.assertFalse(status_result["complete"])
        self.assertEqual(status_result["checks"][STATUS.key]["state"], "failure")

    def test_exact_repository_pr_state_and_head_are_verified(self):
        self.assertEqual(self.monitor(FakeGH(heads=[OTHER]))["status"], "stale-head")
        self.assertEqual(self.monitor(FakeGH(base_repo="elsewhere/repo"))["status"], "unknown")
        self.assertEqual(self.monitor(FakeGH(pr_number=8))["status"], "unknown")
        self.assertEqual(self.monitor(FakeGH(state="CLOSED"))["status"], "unknown")

    def test_deadline_and_polling_limits_are_enforced(self):
        now = [0.0]
        result = self.monitor(FakeGH(checks=[]), timeout=1, interval=0.5,
                              clock=lambda: now[0],
                              sleep=lambda duration: now.__setitem__(0, now[0] + duration))
        self.assertEqual(result["status"], "deadline")
        with self.assertRaises(github_ci.MonitorError):
            self.monitor(FakeGH(), timeout=github_ci.MAX_TIMEOUT + 1)
        with self.assertRaises(github_ci.MonitorError):
            self.monitor(FakeGH(), interval=github_ci.MAX_INTERVAL + 1)

    def test_subprocess_deadline_is_bounded(self):
        class TimeoutGH(FakeGH):
            def __call__(self, command, **kwargs):
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        now = [1.0]
        result = self.monitor(TimeoutGH(), timeout=1, clock=lambda: now[0])
        self.assertEqual(result["status"], "deadline")

    def test_success_rechecks_head_before_acceptance(self):
        result = self.monitor(FakeGH(heads=[SHA, OTHER], checks=[check()]))
        self.assertEqual(result["status"], "stale-head")

    def test_receipt_resumes_observations_and_binds_policy(self):
        now = [0.0]
        pending = self.monitor(FakeGH(checks=[]), timeout=1, interval=1,
                               clock=lambda: now[0],
                               sleep=lambda duration: now.__setitem__(0, now[0] + duration))
        before = len(pending["observations"])
        done = self.monitor(FakeGH(checks=[check()]))
        self.assertEqual(done["resume_count"], 1)
        self.assertGreater(len(done["observations"]), before)
        self.assertEqual(done["observations"][:before], pending["observations"])
        other_identity = github_ci.CheckIdentity("check-run", "other", APP, 440162329)
        with self.assertRaises(github_ci.MonitorError):
            self.monitor(FakeGH(checks=[check()]), required=(other_identity,))

    def test_receipts_reject_outside_symlink_and_nonprivate_directory_without_chmod(self):
        with self.assertRaises(github_ci.MonitorError):
            github_ci._private_receipt(Path("/etc/not-allowed.json"), {"status": "passed"})
        link = Path(self.temp.name) / "link"
        link.symlink_to(Path(self.temp.name) / "private")
        with self.assertRaises(github_ci.MonitorError):
            github_ci._private_receipt(link / "receipt.json", {"status": "passed"})
        loose = Path(self.temp.name) / "loose"
        loose.mkdir(mode=0o755)
        loose.chmod(0o755)
        with self.assertRaises(github_ci.MonitorError):
            github_ci._private_receipt(loose / "receipt.json", {"status": "passed"})
        self.assertEqual(loose.stat().st_mode & 0o777, 0o755)

    def test_sticky_shared_temp_root_is_allowed_only_with_private_child(self):
        root = Path(self.temp.name) / "shared-temp"
        root.mkdir(mode=0o700)
        root.chmod(0o1777)
        path = root / "private" / "receipt.json"
        with patch.object(github_ci.tempfile, "gettempdir", return_value=str(root)):
            github_ci._private_receipt(path, {"status": "passed"})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            path.parent.chmod(0o755)
            with self.assertRaisesRegex(github_ci.MonitorError, "non-private"):
                github_ci._validate_existing_receipt_tree(path)

    def test_existing_receipt_symlink_and_nonprivate_file_are_rejected(self):
        target = self.receipt.parent / "target.json"
        self.receipt.parent.mkdir(mode=0o700)
        target.write_text("{}")
        self.receipt.symlink_to(target)
        with self.assertRaises(github_ci.MonitorError):
            self.monitor(FakeGH(checks=[check()]))
        self.receipt.unlink()
        self.receipt.write_text("{}")
        self.receipt.chmod(0o644)
        with self.assertRaises(github_ci.MonitorError):
            self.monitor(FakeGH(checks=[check()]))

    def test_review_evidence_is_sanitized_and_receipt_private(self):
        fake = FakeGH(checks=[check()], reviews=[{
            "state":"COMMENTED", "submitted_at":"2026-12-05T00:00:00Z",
            "body":"Use token github_pat_abcdefghijklmnopqrstuvwxyz123456 and api_key=secret-value",
            "user":"reviewer"}])
        result = self.monitor(fake)
        excerpt = result["reviews"][0]["body_excerpt"]
        self.assertNotIn("github_pat_", excerpt)
        self.assertNotIn("secret-value", excerpt)
        self.assertIn("[redacted", excerpt)
        self.assertEqual(self.receipt.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.receipt.parent.stat().st_mode & 0o777, 0o700)

    def test_cli_documents_exact_identity_format_and_tokens_are_removed(self):
        fake = FakeGH(checks=[check()])
        with patch.dict(os.environ, {"GH_TOKEN":"bad-secret", "GITHUB_TOKEN":"bad-secret"}),              patch.object(github_ci.shutil, "which", return_value="/usr/bin/gh"):
            result = github_ci.monitor_pr(REPO, 7, SHA, [CI],
                                          receipt_path=self.receipt, runner=fake)
        self.assertEqual(result["status"], "passed")
        self.assertTrue(all("GH_TOKEN" not in env and "GITHUB_TOKEN" not in env
                            for env in fake.environments))
        help_output = io.StringIO()
        with patch.object(sys, "argv", ["ai_ci_monitor.py", "--help"]), contextlib.redirect_stdout(help_output):
            with self.assertRaises(SystemExit) as raised:
                github_ci.main()
        self.assertIn("approved identity JSON", help_output.getvalue())
        self.assertEqual(raised.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
