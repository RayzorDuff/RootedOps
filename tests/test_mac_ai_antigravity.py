"""Mocked unit and CLI tests for the native Google Antigravity adapter."""

import contextlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from mac_ai import antigravity
from mac_ai.cli import main as cli_main


def ndjson(events: list[dict]) -> str:
    return "\n".join(json.dumps(event) for event in events) + "\n"


USAGE_AVAILABLE = json.dumps({
    "quotas": [
        {
            "model": "gemini-2.5-pro",
            "remainingPercentage": 82,
            "resetTime": "2026-12-05T00:00:00Z",
        }
    ]
})

USAGE_EXHAUSTED = json.dumps({
    "quotas": [
        {
            "model": "gemini-2.5-pro",
            "remainingPercentage": 0,
            "resetTime": "2026-12-05T06:00:00Z",
        }
    ]
})

MODELS_TEXT = """I1204 17:00:00.000000 1 server.go:1] starting
Available models:
gemini-2.5-pro
gemini-2.5-flash
"""


class AntigravityParsingTests(unittest.TestCase):
    def test_quota_output_parsing(self):
        avail = antigravity.parse_agy_usage(USAGE_AVAILABLE)
        self.assertEqual(avail.status, "available")
        self.assertEqual(avail.source, "agy-usage")
        self.assertEqual(avail.remaining_hint, "82% min remaining")
        self.assertEqual(avail.reset_at, "2026-12-05T00:00:00Z")

        exhausted = antigravity.parse_agy_usage(USAGE_EXHAUSTED)
        self.assertEqual(exhausted.status, "exhausted")
        self.assertEqual(exhausted.remaining_hint, "0% remaining")
        self.assertEqual(exhausted.reset_at, "2026-12-05T06:00:00Z")

        unknown = antigravity.parse_agy_usage("not-json")
        self.assertEqual(unknown.status, "unknown")

    def test_model_discovery_parsing(self):
        text_models = antigravity.parse_agy_models(MODELS_TEXT)
        self.assertEqual([m["name"] for m in text_models], ["gemini-2.5-pro", "gemini-2.5-flash"])

        json_models = antigravity.parse_agy_models(
            json.dumps({"models": [{"id": "gemini-2.5-pro", "displayName": "Gemini 2.5 Pro"}]})
        )
        self.assertEqual(json_models, [{"name": "gemini-2.5-pro", "display_name": "Gemini 2.5 Pro"}])


class AntigravityExecutionTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.home = Path(temp)
        self.workspace = self.home / "projects"
        self.repo = self.workspace / "RootedOps"
        (self.repo / ".git").mkdir(parents=True)
        self.addCleanup(os.umask, os.umask(0o022))
        self.enterContext(
            patch.dict(os.environ, {"HOME": temp, "GOOGLE_API_KEY": "synthetic-secret-value"})
        )
        self.which = self.enterContext(
            patch.object(antigravity, "find_agy_binary", return_value="/fixture/agy")
        )

    def invoke(self, *argv, stdin_text="Line one\nLine two"):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(sys, "stdin", io.StringIO(stdin_text)):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli_main(list(argv))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_doctor_discovers_quota_and_models(self):
        with patch.object(
            antigravity,
            "run_agy_subprocess",
            side_effect=[
                subprocess.CompletedProcess([], 0, USAGE_AVAILABLE, ""),
                subprocess.CompletedProcess([], 0, MODELS_TEXT, ""),
            ],
        ):
            code, out, _ = self.invoke(
                "doctor",
                "--provider",
                "google-antigravity",
                "--beneficiary",
                "rooted-psyche",
                "--model",
                "gemini-2.5-pro",
                "--json",
            )
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertTrue(report["healthy"])
        self.assertEqual(report["allowance"]["status"], "available")
        self.assertEqual(report["allowance"]["reset_at"], "2026-12-05T00:00:00Z")
        self.assertEqual([m["name"] for m in report["available_models"]], ["gemini-2.5-pro", "gemini-2.5-flash"])

    def test_successful_execution_events_and_receipt_privacy(self):
        stream = ndjson([
            {"type": "system", "subtype": "init", "conversation_id": "conv_agy_001"},
            {"type": "tool_use", "name": "read_file", "conversation_id": "conv_agy_001"},
            {"type": "tool_result", "name": "read_file", "status": "success", "output": "PRIVATE_SOURCE_TEXT"},
            {"type": "assistant", "content": [{"type": "text", "text": "Analysis complete."}]},
            {
                "type": "result",
                "subtype": "success",
                "conversation_id": "conv_agy_001",
                "usage": {"inputTokens": 120, "outputTokens": 45, "totalTokens": 165},
            },
        ])
        calls = []

        def fake_run(cmd, *, cwd=None, timeout=30):
            calls.append((cmd, cwd, timeout))
            if cmd[1:3] == ["usage", "--json"]:
                return subprocess.CompletedProcess(cmd, 0, USAGE_AVAILABLE, "")
            return subprocess.CompletedProcess(cmd, 0, stream, "")

        with patch.object(antigravity, "run_agy_subprocess", side_effect=fake_run):
            code, out, err = self.invoke(
                "run",
                "RootedOps",
                "--provider",
                "google-antigravity",
                "--beneficiary",
                "rootedops-shared-rooted-psyche",
                "--workspace",
                str(self.workspace),
                "--model",
                "gemini-2.5-pro",
                "--effort",
                "low",
                "--timeout",
                "60",
                stdin_text="First line\nSecond line",
            )

        self.assertEqual(code, 0)
        self.assertEqual(out, "Analysis complete.\n")
        self.assertIn("Receipt:", err)

        exec_cmd, exec_cwd, _ = calls[1]
        self.assertEqual(exec_cwd, str(self.repo.resolve()))
        self.assertIn("--sandbox", exec_cmd)
        self.assertNotIn("--dangerously-skip-permissions", exec_cmd)
        self.assertIn("--effort", exec_cmd)
        self.assertEqual(exec_cmd[exec_cmd.index("--effort") + 1], "low")
        self.assertIn("--model", exec_cmd)
        self.assertEqual(exec_cmd[exec_cmd.index("--model") + 1], "gemini-2.5-pro")
        self.assertIn("--output-format", exec_cmd)
        self.assertEqual(exec_cmd[exec_cmd.index("--output-format") + 1], "stream-json")
        self.assertIn("--print-timeout", exec_cmd)
        self.assertEqual(exec_cmd[exec_cmd.index("--print-timeout") + 1], "60s")
        self.assertEqual(exec_cmd[-2:], ["-p", "First line\nSecond line"])

        logs = self.home / "Library/Logs/rootedops"
        receipt_path, = logs.glob("*.json")
        self.assertEqual(stat.S_IMODE(logs.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(receipt_path.stat().st_mode), 0o600)
        raw_receipt = receipt_path.read_text()
        receipt = json.loads(raw_receipt)
        self.assertEqual(receipt["execution_agent"], "antigravity-cli")
        self.assertEqual(receipt["inference_provider"], "google-antigravity")
        self.assertEqual(receipt["backend_session_id"], "conv_agy_001")
        self.assertEqual(receipt["lifecycle_state"], "completed")
        self.assertEqual(receipt["tool_status"], {
            "attempted": 1,
            "succeeded": 1,
            "failed": 0,
            "denied": 0,
            "tools": ["read_file"],
        })
        self.assertEqual(receipt["token_usage"], {"input_tokens": 120, "output_tokens": 45, "total_tokens": 165})
        self.assertEqual(receipt["allowance"]["reset_at"], "2026-12-05T00:00:00Z")
        for sensitive in ("First line", "Second line", "Analysis complete.", "PRIVATE_SOURCE_TEXT", "synthetic-secret-value"):
            self.assertNotIn(sensitive, raw_receipt)

    def test_tool_failures_recorded_accurately(self):
        stream = ndjson([
            {"type": "system", "conversation_id": "conv_tool_fail"},
            {"type": "tool_use", "name": "run_command"},
            {"type": "tool_result", "name": "run_command", "is_error": True},
            {"type": "tool_use", "name": "write_file"},
            {"type": "tool_result", "name": "write_file", "denied": True},
            {"type": "result", "is_error": True, "error_code": "tool_execution_failed"},
        ])
        with patch.object(
            antigravity,
            "run_agy_subprocess",
            side_effect=[
                subprocess.CompletedProcess([], 0, USAGE_AVAILABLE, ""),
                subprocess.CompletedProcess([], 1, stream, ""),
            ],
        ):
            code, out, _ = self.invoke(
                "run",
                "RootedOps",
                "--provider",
                "google-antigravity",
                "--beneficiary",
                "rooted-psyche",
                "--workspace",
                str(self.workspace),
                "--prompt",
                "Test tool failure",
                "--json",
            )
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["receipt"]["lifecycle_state"], "failed")
        self.assertEqual(payload["receipt"]["tool_status"]["attempted"], 2)
        self.assertEqual(payload["receipt"]["tool_status"]["failed"], 1)
        self.assertEqual(payload["receipt"]["tool_status"]["denied"], 1)
        self.assertEqual(payload["receipt"]["tool_status"]["succeeded"], 0)
        self.assertEqual(payload["continuation"]["backend_session_id"], "conv_tool_fail")

    def test_quota_exhaustion_preflight_and_stream(self):
        with patch.object(
            antigravity,
            "run_agy_subprocess",
            return_value=subprocess.CompletedProcess([], 0, USAGE_EXHAUSTED, ""),
        ) as mock_run:
            code, out, _ = self.invoke(
                "run",
                "RootedOps",
                "--provider",
                "google-antigravity",
                "--beneficiary",
                "opsworks-shared-rooted-psyche",
                "--workspace",
                str(self.workspace),
                "--prompt",
                "Should block on quota",
                "--json",
            )
        self.assertEqual(code, 1)
        self.assertEqual(mock_run.call_count, 1)  # agy -p was never called
        payload = json.loads(out)
        self.assertEqual(payload["receipt"]["lifecycle_state"], "quota-exhausted")
        self.assertEqual(payload["receipt"]["error_code"], "quota_exhausted")
        self.assertEqual(payload["receipt"]["allowance"]["reset_at"], "2026-12-05T06:00:00Z")
        self.assertEqual(payload["continuation"]["lifecycle_state"], "quota-exhausted")

        stream_quota = ndjson([
            {"type": "system", "conversation_id": "conv_q"},
            {"type": "error", "code": "resource_exhausted", "reset_at": "2026-12-05T07:00:00Z"},
            {"type": "result", "is_error": True, "code": "resource_exhausted"},
        ])
        with patch.object(
            antigravity,
            "run_agy_subprocess",
            side_effect=[
                subprocess.CompletedProcess([], 0, USAGE_AVAILABLE, ""),
                subprocess.CompletedProcess([], 1, stream_quota, ""),
            ],
        ):
            code, out, _ = self.invoke(
                "run",
                "RootedOps",
                "--provider",
                "google-antigravity",
                "--beneficiary",
                "rooted-psyche",
                "--workspace",
                str(self.workspace),
                "--prompt",
                "Mid-stream quota",
                "--json",
            )
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["receipt"]["lifecycle_state"], "quota-exhausted")
        self.assertEqual(payload["receipt"]["allowance"]["reset_at"], "2026-12-05T07:00:00Z")

    def test_malformed_event_stream_fails_closed(self):
        with patch.object(
            antigravity,
            "run_agy_subprocess",
            side_effect=[
                subprocess.CompletedProcess([], 0, USAGE_AVAILABLE, ""),
                subprocess.CompletedProcess([], 0, "{not-valid-json\n", ""),
            ],
        ):
            code, out, _ = self.invoke(
                "run",
                "RootedOps",
                "--provider",
                "google-antigravity",
                "--beneficiary",
                "rooted-psyche",
                "--workspace",
                str(self.workspace),
                "--prompt",
                "Malformed stream",
                "--json",
            )
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["receipt"]["lifecycle_state"], "failed")
        self.assertEqual(payload["receipt"]["error_code"], "malformed_stream")

    def test_missing_final_result_fails_closed(self):
        partial = ndjson([
            {"type": "system", "conversation_id": "conv_partial"},
            {"type": "assistant", "content": [{"type": "text", "text": "Partial"}]},
        ])
        with patch.object(
            antigravity,
            "run_agy_subprocess",
            side_effect=[
                subprocess.CompletedProcess([], 0, USAGE_AVAILABLE, ""),
                subprocess.CompletedProcess([], 0, partial, ""),
            ],
        ):
            code, out, _ = self.invoke(
                "run",
                "RootedOps",
                "--provider",
                "google-antigravity",
                "--beneficiary",
                "rooted-psyche",
                "--workspace",
                str(self.workspace),
                "--prompt",
                "Missing result",
                "--json",
            )
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["receipt"]["lifecycle_state"], "failed")
        self.assertEqual(payload["receipt"]["error_code"], "missing_final_result")
        self.assertEqual(payload["continuation"]["backend_session_id"], "conv_partial")

    def test_timeout_handling_emits_interrupted_continuation(self):
        with patch.object(
            antigravity,
            "run_agy_subprocess",
            side_effect=[
                subprocess.CompletedProcess([], 0, USAGE_AVAILABLE, ""),
                subprocess.TimeoutExpired(["agy"], 5),
            ],
        ):
            code, out, _ = self.invoke(
                "run",
                "RootedOps",
                "--provider",
                "google-antigravity",
                "--beneficiary",
                "rooted-psyche",
                "--workspace",
                str(self.workspace),
                "--timeout",
                "5",
                "--prompt",
                "Timeout test",
                "--json",
            )
        self.assertEqual(code, 124)
        payload = json.loads(out)
        self.assertEqual(payload["receipt"]["lifecycle_state"], "interrupted")
        self.assertEqual(payload["receipt"]["error_code"], "timeout_expired")
        self.assertEqual(payload["continuation"]["lifecycle_state"], "interrupted")

    def test_organization_eligibility_rejection(self):
        with patch.object(antigravity, "run_agy_subprocess") as mock_run:
            for excluded in ("mushroomprocess", "dank-mushrooms-only", "personal", "commercial-only", "unknown"):
                with self.subTest(beneficiary=excluded):
                    code, _, err = self.invoke(
                        "run",
                        "RootedOps",
                        "--provider",
                        "google-antigravity",
                        "--beneficiary",
                        excluded,
                        "--workspace",
                        str(self.workspace),
                        "--prompt",
                        "Should be rejected",
                    )
                    self.assertEqual(code, 1)
                    self.assertTrue("excluded" in err or "fails closed" in err)
                    mock_run.assert_not_called()

    def test_missing_executable(self):
        self.which.return_value = None
        code, out, _ = self.invoke(
            "doctor",
            "--provider",
            "google-antigravity",
            "--beneficiary",
            "rooted-psyche",
            "--json",
        )
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)["healthy"])

        code, out, _ = self.invoke(
            "run",
            "RootedOps",
            "--provider",
            "google-antigravity",
            "--beneficiary",
            "rooted-psyche",
            "--workspace",
            str(self.workspace),
            "--prompt",
            "Missing binary",
            "--json",
        )
        self.assertEqual(code, 127)
        payload = json.loads(out)
        self.assertEqual(payload["receipt"]["error_code"], "missing_executable")
        self.assertEqual(payload["receipt"]["lifecycle_state"], "failed")


if __name__ == "__main__":
    unittest.main()
