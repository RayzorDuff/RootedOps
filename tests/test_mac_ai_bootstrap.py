"""Regression tests for Mac AI installer and accessible Markdown reports."""

import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import install_mac_ai_handoff as installer  # noqa: E402
from mac_ai.continuation import ContinuationRecord, ValidationOutcome  # noqa: E402
from mac_ai.providers import ExecutionOutcome  # noqa: E402
from mac_ai.reports import ReportError, read_latest_report, write_execution_report  # noqa: E402
from mac_ai.schema import AllowanceState, ExecutionReceipt, ModelSpec, OperationalAuthorization, TaskSpec  # noqa: E402


class InstallerTests(unittest.TestCase):
    def test_install_verify_upgrade_uninstall_and_refuse_unrelated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            bin_dir = root / "bin"
            receipt_dir = root / "receipts"
            repo_root = Path(__file__).resolve().parent.parent

            dest = installer.install_command(bin_dir, repo_root, receipt_dir, upgrade=False)
            self.assertTrue(dest.is_file())
            self.assertEqual(stat.S_IMODE(os.lstat(receipt_dir).st_mode), 0o700)

            checks = installer.verify_installation(bin_dir, receipt_dir)
            self.assertTrue(any(c.startswith("wrapper-ok:") for c in checks))
            self.assertTrue(any(c.startswith("receipt-dir-ok:") for c in checks))

            # Upgrade succeeds
            installer.install_command(bin_dir, repo_root, receipt_dir, upgrade=True)
            # Uninstall succeeds
            self.assertTrue(installer.uninstall_command(bin_dir))
            self.assertFalse(dest.exists())

            # Unrelated command is never overwritten or removed
            unrelated = bin_dir / "mac-ai-handoff"
            unrelated.write_text("#!/bin/sh\necho unrelated\n", encoding="utf-8")
            with self.assertRaises(installer.InstallerError):
                installer.install_command(bin_dir, repo_root, receipt_dir, upgrade=True)
            with self.assertRaises(installer.InstallerError):
                installer.uninstall_command(bin_dir)


class ReportTests(unittest.TestCase):
    def _sample_task_and_outcome(self) -> tuple[TaskSpec, ExecutionOutcome]:
        task = TaskSpec(
            task_id="task-123",
            provider_id="google-antigravity",
            model=ModelSpec(name="gemini-3-flash"),
            beneficiary="rooted-psyche",
            repository="/tmp/RootedOps",
            prompt="SECRET_RAW_PROMPT_SHOULD_NOT_APPEAR",
            execution_location="cloud-hosted",
            effort="low",
            authorization=OperationalAuthorization(mode="read-only", allow_tools=True),
        )
        from mac_ai.schema import AuthProfile, utc_now_iso

        receipt = ExecutionReceipt(
            run_id="run-abc",
            task_id=task.task_id,
            execution_agent="antigravity-cli",
            inference_provider=task.provider_id,
            model=task.model,
            auth_profile=AuthProfile(
                profile_id="test-profile",
                mechanism="mock",
                account_scope="rooted-psyche",
            ),
            eligibility={"eligible": True},
            execution_location=task.execution_location,
            allowance=AllowanceState(
                status="available",
                source="test",
                remaining_hint="26%",
            ),
            authorization=task.authorization,
            lifecycle_state="completed",
            started_at=utc_now_iso(),
            repository=task.repository,
            exit_code=0,
            child_exit_code=0,
            duration_ms=3900,
            tool_status={
                "attempted": 1,
                "succeeded": 1,
                "failed": 0,
                "denied": 0,
            },
            token_usage={
                "input_tokens": 12595,
                "output_tokens": 111,
            },
        )
        outcome = ExecutionOutcome(
            exit_code=0,
            receipt=receipt,
            messages=["The output is /tmp/test"],
        )
        return task, outcome

    def test_write_and_read_report_privacy_and_permissions(self) -> None:
        task, outcome = self._sample_task_and_outcome()
        with tempfile.TemporaryDirectory() as tmp:
            report_dir = Path(tmp).resolve() / "Reports"
            report_path = write_execution_report(
                task,
                outcome,
                report_dir=report_dir,
                issue_ref="RootedOps#188",
            )
            self.assertTrue(report_path.is_file())
            latest_path = report_dir / "latest.md"
            self.assertTrue(latest_path.is_file())
            self.assertEqual(stat.S_IMODE(os.lstat(report_dir).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.lstat(report_path).st_mode), 0o600)

            content = report_path.read_text(encoding="utf-8")
            self.assertIn("RootedOps#188", content)
            self.assertIn("Agent-Reported Findings", content)
            self.assertNotIn("SECRET_RAW_PROMPT_SHOULD_NOT_APPEAR", content)

            with mock.patch("mac_ai.reports.shutil.which", return_value="/usr/bin/pbcopy"), \
                 mock.patch("mac_ai.reports.subprocess.run") as run_mock:
                latest_text = read_latest_report(report_dir, copy_to_clipboard=True)
                self.assertEqual(latest_text, content)
                run_mock.assert_called_once()

            # Symlinked latest.md is refused
            latest_path.unlink()
            latest_path.symlink_to(report_path)
            with self.assertRaises(ReportError):
                read_latest_report(report_dir)


if __name__ == "__main__":
    unittest.main()
