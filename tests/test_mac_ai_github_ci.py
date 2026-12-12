"""Deterministic tests for exact-SHA, read-only GitHub CI monitoring."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mac_ai import github_ci

SHA = "a" * 40
OTHER = "b" * 40


def check(name, conclusion="success", *, status="completed", ident=1, started="2026-12-05T00:00:00Z"):
    return {"id": ident, "name": name, "status": status, "conclusion": conclusion,
            "started_at": started, "completed_at": started,
            "details_url": "https://github.com/example/repo/actions/runs/1"}


class FakeGH:
    def __init__(self, *, heads=None, checks=None, statuses=None, reviews=None):
        self.heads = list(heads or [SHA])
        self.checks = checks or []
        self.statuses = statuses or []
        self.reviews = reviews or []
        self.commands = []
        self.environments = []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        self.environments.append(kwargs.get("env", {}))
        args = command[1:]
        if args[:2] == ["pr", "view"]:
            head = self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
            output = {"headRefOid": head, "state": "OPEN", "url": "https://github.com/example/repo/pull/7"}
        elif any("check-runs" in arg for arg in args):
            output = self.checks
        elif any(arg.endswith("/status") for arg in args):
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

    def monitor(self, fake, required=("unit",), **kwargs):
        with patch.object(github_ci.shutil, "which", return_value="/usr/bin/gh"):
            return github_ci.monitor_pr("example/repo", 7, SHA, required,
                                        receipt_path=self.receipt, runner=fake, **kwargs)

    def test_only_explicit_required_checks_gate_success(self):
        fake = FakeGH(checks=[check("unit"), check("unrequired-workflow", "failure")])
        result = self.monitor(fake)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["checks"]["unit"]["state"], "success")
        self.assertTrue(all("merge" not in " ".join(cmd) for cmd in fake.commands))

    def test_missing_check_waits_then_deadlines(self):
        fake = FakeGH(checks=[])
        now = [0.0]
        result = self.monitor(fake, timeout=1, interval=1, clock=lambda: now[0],
                              sleep=lambda duration: now.__setitem__(0, now[0] + duration))
        self.assertEqual(result["status"], "deadline")
        self.assertEqual(result["checks"]["unit"]["state"], "missing")
        self.assertEqual((self.receipt.stat().st_mode & 0o777), 0o600)
        self.assertEqual((self.receipt.parent.stat().st_mode & 0o777), 0o700)

    def test_pending_and_skipped_are_never_success(self):
        now = [10.0]
        pending = self.monitor(FakeGH(checks=[check("unit", None, status="in_progress")]), timeout=1,
                               clock=lambda: now[0],
                               sleep=lambda duration: now.__setitem__(0, now[0] + duration))
        self.assertEqual(pending["status"], "deadline")
        skipped = self.monitor(FakeGH(checks=[check("unit", "skipped")]))
        self.assertEqual(skipped["status"], "failed")

    def test_neutral_requires_explicit_named_policy(self):
        neutral = self.monitor(FakeGH(checks=[check("unit", "neutral")]))
        self.assertEqual(neutral["status"], "failed")
        self.receipt.unlink()
        allowed = self.monitor(FakeGH(checks=[check("unit", "neutral")]), neutral_ok=("unit",))
        self.assertEqual(allowed["status"], "passed")
        with self.assertRaises(github_ci.MonitorError):
            github_ci.evaluate_checks(["unit"], [], neutral_ok=["other"])

    def test_newest_rerun_supersedes_old_attempt(self):
        fake = FakeGH(checks=[check("unit", "failure", ident=1),
                              check("unit", "success", ident=2, started="2026-12-05T00:01:00Z")])
        self.assertEqual(self.monitor(fake)["status"], "passed")
        pending = FakeGH(checks=[check("unit", "success", ident=1),
                                 check("unit", None, status="in_progress", ident=2,
                                       started="2026-12-05T00:01:00Z")])
        now = [10.0]
        result = self.monitor(pending, timeout=1, clock=lambda: now[0],
                              sleep=lambda duration: now.__setitem__(0, now[0] + duration))
        self.assertEqual(result["status"], "deadline")

    def test_pr_head_is_checked_before_and_after_ci(self):
        initial = self.monitor(FakeGH(heads=[OTHER], checks=[check("unit")]))
        self.assertEqual(initial["status"], "stale-head")
        moved = self.monitor(FakeGH(heads=[SHA, OTHER], checks=[check("unit")]))
        self.assertEqual(moved["status"], "stale-head")

    def test_commit_statuses_are_included_and_all_same_name_sources_must_pass(self):
        fake = FakeGH(checks=[check("unit")], statuses=[{"context": "unit", "state": "failure"}])
        self.assertEqual(self.monitor(fake)["status"], "failed")

    def test_resume_is_bound_to_same_pr_head_and_policy(self):
        now = [10.0]
        pending = self.monitor(FakeGH(checks=[]), timeout=1, clock=lambda: now[0],
                               sleep=lambda duration: now.__setitem__(0, now[0] + duration))
        self.assertEqual(pending["resume_count"], 0)
        done = self.monitor(FakeGH(checks=[check("unit")]))
        self.assertEqual(done["resume_count"], 1)
        with self.assertRaises(github_ci.MonitorError):
            self.monitor(FakeGH(checks=[check("unit")]), required=("other",))

    def test_review_feedback_is_sanitized_and_receipt_stays_private(self):
        fake = FakeGH(checks=[check("unit")], reviews=[{
            "state": "COMMENTED", "submitted_at": "2026-12-05T00:00:00Z",
            "body": "Use token github_pat_abcdefghijklmnopqrstuvwxyz123456 and api_key=secret-value",
            "user": "reviewer"}])
        result = self.monitor(fake)
        excerpt = result["reviews"][0]["body_excerpt"]
        self.assertNotIn("github_pat_", excerpt)
        self.assertNotIn("secret-value", excerpt)
        self.assertIn("[redacted", excerpt)

    def test_stale_environment_tokens_are_not_passed_to_gh(self):
        fake = FakeGH(checks=[check("unit")])
        with patch.dict(os.environ, {"GH_TOKEN": "bad-secret", "GITHUB_TOKEN": "bad-secret"}), \
             patch.object(github_ci.shutil, "which", return_value="/usr/bin/gh"):
            result = github_ci.monitor_pr("example/repo", 7, SHA, ["unit"],
                                          receipt_path=self.receipt, runner=fake)
        self.assertEqual(result["status"], "passed")
        self.assertTrue(all("GH_TOKEN" not in env and "GITHUB_TOKEN" not in env
                            for env in fake.environments))


if __name__ == "__main__":
    unittest.main()
