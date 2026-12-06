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
    def test_registry_prefers_acp_and_keeps_print_transport_selectable(self):
        from mac_ai.adapters import build_default_registry
        preferred = build_default_registry().get("google-antigravity")
        legacy = build_default_registry(antigravity_transport="print").get("google-antigravity")
        self.assertEqual(preferred._transport, "acp")
        self.assertEqual(legacy._transport, "print")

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

    def test_account_tier_is_reported_only_when_explicit(self):
        self.assertEqual(antigravity.parse_agy_tier('{"account":{"tierId":"free-tier"}}'), "free-tier")
        self.assertIsNone(antigravity.parse_agy_tier('{"quota":{"remaining":100}}'))


class AntigravityExecutionTests(unittest.TestCase):
    def setUp(self):
        temp = str(Path(self.enterContext(tempfile.TemporaryDirectory())).resolve())
        self.home = Path(temp)
        self.workspace = self.home / "projects"
        self.repo = self.workspace / "RootedOps"
        (self.repo / ".git").mkdir(parents=True)
        self.addCleanup(os.umask, os.umask(0o022))
        self.enterContext(
            patch.dict(os.environ, {"HOME": str(Path(temp).resolve()), "GOOGLE_API_KEY": "synthetic-secret-value"})
        )
        # Protocol replay only: dispatch is blocked in production until this
        # native qualification gate has an implementation. No live inference.
        self.enterContext(patch.object(antigravity, 'require_qualified_identity_and_isolation'))
        self.which = self.enterContext(
            patch.object(antigravity, "find_agy_binary", return_value="/fixture/agy")
        )
        isolated_test_report_dir = self.enterContext(
            tempfile.TemporaryDirectory()
        )
        from unittest import mock
        self.enterContext(mock.patch.dict(
            "os.environ",
            {"MAC_AI_REPORT_DIR": str(Path(isolated_test_report_dir).resolve())},
        ))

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
        self.assertEqual(code, 1)
        report = json.loads(out)
        self.assertFalse(report["healthy"])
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

    def test_antigravity_1524_nested_quota_and_conservative_buckets(self) -> None:
        nested = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 0.5490400195121765,
                                    "reset_time": "2026-12-11T23:45:01Z",
                                }
                            ],
                        }
                    ]
                },
            },
        }
        state = antigravity.parse_agy_usage(json.dumps(nested))
        self.assertEqual(state.status, "available")
        self.assertIn("55% min remaining", state.remaining_hint or "")
        self.assertIn("gemini-weekly", state.remaining_hint or "")
        self.assertIn("weekly", state.remaining_hint or "")
        self.assertEqual(state.reset_at, "2026-12-11T23:45:01Z")

        # Multiple buckets: one exhausted -> conservatively exhausted
        multi_exhausted = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "b1", "window": "daily", "remaining_fraction": 0.0, "reset_time": "2026-12-05T00:00:00Z"},
                                {"id": "b2", "window": "weekly", "remaining_fraction": 0.8},
                            ],
                        }
                    ]
                },
            },
        }
        self.assertEqual(antigravity.parse_agy_usage(json.dumps(multi_exhausted)).status, "exhausted")

        # Invalid fraction -> conservatively unknown
        invalid_bucket = {
            "status": "SUCCESS",
            "command": {"name": "usage", "data": {"groups": [{"name": "G", "buckets": [{"id": "b1", "remaining_fraction": -0.5}]}]}},
        }
        self.assertEqual(antigravity.parse_agy_usage(json.dumps(invalid_bucket)).status, "unknown")

    def test_antigravity_1524_stream_json_step_reconciliation_and_result(self) -> None:
        stream = "\n".join([
            json.dumps({"event": "init", "conversation_id": "test-session", "init": {"permission_mode": "request-review"}}),
            json.dumps({
                "event": "step_update",
                "step_update": {
                    "conversation_id": "test-session",
                    "step_index": 2,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {"name": "run_command", "parameters": {"CommandLine": "pwd"}},
                },
            }),
            json.dumps({
                "event": "step_update",
                "step_update": {
                    "conversation_id": "test-session",
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {"name": "run_command", "output": "Command exited with code 0.\n\nCommand output:\n/tmp/test\n"},
                },
            }),
            json.dumps({
                "event": "result",
                "result": {
                    "conversation_id": "test-session",
                    "status": "SUCCESS",
                    "response": "The output is /tmp/test",
                    "duration_seconds": 3.9,
                    "usage": {
                        "input_tokens": 12595,
                        "output_tokens": 111,
                        "thinking_tokens": 47,
                        "cache_read_tokens": 8389,
                        "total_tokens": 12706,
                    },
                },
            }),
        ])
        parsed = antigravity.parse_agy_stream_json(stream)
        self.assertEqual(parsed.conversation_id, "test-session")
        self.assertTrue(parsed.has_final_result)
        self.assertFalse(parsed.error_detected)
        self.assertEqual(parsed.tools_attempted, 1)
        self.assertEqual(parsed.tools_succeeded, 1)
        self.assertEqual(parsed.tools_failed, 0)
        self.assertEqual(parsed.tools_denied, 0)
        self.assertEqual(parsed.tool_names, ["run_command"])
        self.assertEqual(parsed.messages, ["The output is /tmp/test"])
        self.assertEqual(parsed.token_usage["thinking_tokens"], 47)
        self.assertEqual(parsed.token_usage["cache_read_tokens"], 8389)

    def test_success_status_with_denied_actions_is_not_success(self) -> None:
        stream = ndjson([
            {"event":"init","init":{"conversation_id":"denied-empty","permission_mode":"request-review"}},
            {"event":"result","result":{"status":"SUCCESS","response":"",
                "denied_actions":[{"tool":"command","name":"Bash"}]}},
        ])
        parsed = antigravity.parse_agy_stream_json(stream)
        self.assertTrue(parsed.has_final_result)
        self.assertFalse(parsed.error_detected)
        self.assertEqual(parsed.permission_mode, "request-review")
        self.assertEqual(parsed.tools_attempted, 1)
        self.assertEqual(parsed.tools_denied, 1)
        self.assertEqual(parsed.tool_names, ["command"])

    def test_authorization_modes_and_no_allowance_inference(self) -> None:
        from mac_ai.schema import ModelSpec, OperationalAuthorization, TaskSpec

        base_task = TaskSpec(
            task_id="t1",
            provider_id="google-antigravity",
            model=ModelSpec(name="default"),
            beneficiary="rooted-psyche",
            repository=str(self.repo),
            prompt="pwd",
            execution_location="cloud-hosted",
        )
        cmd_text = antigravity.build_agy_command("agy", base_task, OperationalAuthorization(mode="read-only", allow_tools=False))
        self.assertIn("--sandbox", cmd_text)
        self.assertEqual(cmd_text[cmd_text.index("--mode") + 1], "plan")

        cmd_ro_tools = antigravity.build_agy_command("agy", base_task, OperationalAuthorization(mode="read-only", allow_tools=True))
        self.assertIn("--sandbox", cmd_ro_tools)
        self.assertNotIn("--mode", cmd_ro_tools)
        self.assertIn("--sandbox", cmd_ro_tools)
        self.assertNotIn("--dangerously-skip-permissions", cmd_ro_tools)

        cmd_edit = antigravity.build_agy_command("agy", base_task, OperationalAuthorization(mode="workspace-write", allow_tools=True))
        self.assertIn("--sandbox", cmd_edit)
        self.assertEqual(cmd_edit[cmd_edit.index("--mode") + 1], "accept-edits")
        for cmd in (cmd_text, cmd_ro_tools, cmd_edit):
            self.assertIn("--settings", cmd)
            settings = json.loads(cmd[cmd.index("--settings") + 1])
            self.assertEqual(settings["trustedWorkspaces"], [str(self.repo.resolve())])
            self.assertTrue(settings["enableTerminalSandbox"])
            self.assertEqual(settings["toolPermission"], "proceed-in-sandbox")
            self.assertFalse(settings["allowNonWorkspaceAccess"])
            self.assertFalse(settings["useG1Credits"])
            self.assertNotIn("permissions", settings)
            self.assertNotIn("--dangerously-skip-permissions", cmd)

    def test_success_event_with_denial_or_empty_response_fails_closed(self):
        cases = [
            ("denied", [{"event":"init","init":{"conversation_id":"denied","permission_mode":"request-review"}},
                        {"event":"result","result":{"status":"SUCCESS","response":"",
                         "denied_actions":[{"tool":"command","name":"Bash"}]}}], "sandbox-denied-action"),
            ("empty", [{"event":"init","init":{"conversation_id":"empty"}},
                       {"event":"result","result":{"status":"SUCCESS","response":"  \n"}}], "empty-response"),
        ]
        for name, events, expected_error in cases:
            with self.subTest(name=name):
                with patch.object(antigravity, "run_agy_subprocess", side_effect=[
                    subprocess.CompletedProcess([], 0, USAGE_AVAILABLE, ""),
                    subprocess.CompletedProcess([], 0, ndjson(events), ""),
                ]):
                    code, out, _ = self.invoke(
                        "run", "RootedOps", "--provider", "google-antigravity",
                        "--beneficiary", "rootedops-shared-rooted-psyche",
                        "--workspace", str(self.workspace), "--model", "gemini-2.5-pro",
                        "--json", stdin_text="bounded synthetic acceptance",
                    )
                self.assertEqual(code, 1)
                payload = json.loads(out)
                self.assertEqual(payload["receipt"]["error_code"], expected_error)
                self.assertEqual(payload["receipt"]["lifecycle_state"], "failed")
                if name == "denied":
                    self.assertEqual(payload["receipt"]["tool_status"]["denied"], 1)
                    self.assertEqual(payload["receipt"]["workspace_evidence"]["permission_mode"], "request-review")


if __name__ == "__main__":
    unittest.main()
