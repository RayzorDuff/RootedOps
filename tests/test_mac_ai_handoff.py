"""Mocked contract, lifecycle, eligibility, and CLI tests for mac-ai-handoff."""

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

import ollama_handoff
from mac_ai.adapters import build_default_registry
from mac_ai import ollama_local
from mac_ai.cli import main as cli_main
from mac_ai.continuation import (
    ContinuationRecord,
    ValidationOutcome,
    collect_git_worktree_identity,
)
from mac_ai.eligibility import (
    ELIGIBLE_BENEFICIARIES,
    EXCLUDED_BENEFICIARIES,
    evaluate_eligibility,
)
from mac_ai.lifecycle import TaskLifecycleState, transition_state
from mac_ai.providers import PlannedProviderAdapter, ProviderCapability
from mac_ai.providers import DoctorRequest
from mac_ai.schema import (
    AuthProfile,
    ContractError,
    OperationalAuthorization,
    TaskSpec,
    ModelSpec,
    validate_receipt_dict,
)


MODEL = ollama_handoff.DEFAULT_MODEL
EVENTS = [
    {"type": "text", "sessionID": "ses_mac_ai", "part": {"text": "verified reply"}},
    {"type": "step_finish", "sessionID": "ses_mac_ai", "part": {"reason": "stop"}},
]


def event_bytes(events):
    return "\n".join(json.dumps(event) for event in events).encode()


class SchemaAndLifecycleTests(unittest.TestCase):
    def test_schema_rejects_production_and_secret_fields(self):
        with self.assertRaises(ContractError):
            OperationalAuthorization(mode="read-only", allow_production=True)
        with self.assertRaises(ContractError):
            AuthProfile.from_dict({"profile_id": "p1", "mechanism": "oauth", "token": "secret"})
        with self.assertRaises(ContractError):
            TaskSpec(
                task_id="t1",
                provider_id="ollama",
                model=ModelSpec(name=MODEL),
                beneficiary="rooted-psyche",
                repository="/tmp/repo",
                prompt="hello",
                schema_version=99,
            )

    def test_receipt_validation_rejects_prompt_or_secret_leakage(self):
        base = {
            "schema_version": 1,
            "run_id": "r1",
            "task_id": "t1",
            "execution_agent": "opencode",
            "inference_provider": "ollama",
            "model": {"name": MODEL},
            "auth_profile": {"profile_id": "local-none", "mechanism": "none-local"},
            "eligibility": {"eligible": True},
            "execution_location": "local-mac",
            "allowance": {"status": "unlimited-local", "source": "local"},
            "authorization": {"mode": "read-only"},
            "lifecycle_state": "completed",
            "started_at": "2026-12-04T00:00:00+00:00",
        }
        validate_receipt_dict(base)
        for bad_key in ("prompt", "output", "api_key", "secret"):
            leaked = dict(base)
            leaked[bad_key] = "sensitive"
            with self.subTest(bad_key=bad_key), self.assertRaises(ContractError):
                validate_receipt_dict(leaked)

    def test_lifecycle_states_and_transitions(self):
        expected = {
            "pending",
            "running",
            "completed",
            "failed",
            "interrupted",
            "quota-exhausted",
            "awaiting-approval",
            "resumable",
        }
        self.assertEqual({s.value for s in TaskLifecycleState}, expected)
        self.assertEqual(
            transition_state(TaskLifecycleState.PENDING, TaskLifecycleState.AWAITING_APPROVAL),
            TaskLifecycleState.AWAITING_APPROVAL,
        )
        self.assertEqual(
            transition_state(TaskLifecycleState.INTERRUPTED, TaskLifecycleState.RESUMABLE),
            TaskLifecycleState.RESUMABLE,
        )
        self.assertEqual(
            transition_state(TaskLifecycleState.QUOTA_EXHAUSTED, TaskLifecycleState.RESUMABLE),
            TaskLifecycleState.RESUMABLE,
        )
        with self.assertRaises(ContractError):
            transition_state(TaskLifecycleState.COMPLETED, TaskLifecycleState.RUNNING)

    def test_continuation_record_roundtrip_and_git_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            (repo / "README.md").write_text("hello\n")
            subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
            (repo / "dirty.txt").write_text("untracked\n")

            identity = collect_git_worktree_identity(repo)
            self.assertIsNotNone(identity["git_revision"])
            self.assertEqual(identity["git_branch"], "main")
            self.assertTrue(identity["worktree_dirty"])

            record = ContinuationRecord(
                continuation_id="cont-1",
                task_id="task-1",
                source_run_id="run-1",
                lifecycle_state=TaskLifecycleState.RESUMABLE.value,
                provider_id="google-antigravity",
                execution_agent="antigravity-cli",
                model="gemini-pro",
                beneficiary="rooted-psyche",
                git_revision=identity["git_revision"],
                git_branch=identity["git_branch"],
                worktree_path=identity["worktree_path"],
                worktree_dirty=identity["worktree_dirty"],
                completed_work=["Defined schema"],
                validation_results=[ValidationOutcome(check="unittest", status="passed", summary="13 ok")],
                outstanding_requirements=["Run integration check"],
                backend_session_id="conv_123",
            )
            restored = ContinuationRecord.from_dict(record.to_dict())
            self.assertEqual(restored.git_revision, identity["git_revision"])
            self.assertEqual(restored.outstanding_requirements, ["Run integration check"])
            self.assertEqual(restored.validation_results[0].status, "passed")


class ProviderAndEligibilityTests(unittest.TestCase):
    def test_registry_inventory_and_explicit_lookup(self):
        registry = build_default_registry()
        ids = {cap.provider_id for cap in registry.list_capabilities()}
        self.assertEqual(
            ids,
            {
                "ollama",
                "openai-chatgpt",
                "openrouter-free",
                "groq-free",
                "runcrate-free",
                "opencode-hosted-free",
                "google-antigravity",
                "google-gemini-api",
            },
        )
        agy = registry.get("google-antigravity").capability
        self.assertEqual(agy.implementation_status, "implemented")
        self.assertTrue(agy.organization_restricted)
        self.assertTrue(agy.supports_stream_json)
        self.assertTrue(agy.supports_conversation_id)
        self.assertTrue(agy.supports_token_usage)

        with self.assertRaises(ContractError):
            registry.get("nonexistent-provider")

        future_cap = ProviderCapability(
            provider_id="future-approved",
            display_name="Future Approved",
            execution_agent="future-cli",
            inference_provider="future-approved",
            execution_location="local-mac",
            auth_mechanism="oauth",
            implementation_status="planned",
            organization_restricted=False,
            policy_scope="approved",
        )
        registry.register(PlannedProviderAdapter(future_cap))
        self.assertEqual(registry.get("future-approved").capability.provider_id, "future-approved")

    def test_organization_eligibility_rules(self):
        for beneficiary in ELIGIBLE_BENEFICIARIES:
            decision = evaluate_eligibility(
                organization_restricted=True,
                policy_scope="rooted-psyche-google-allowance",
                beneficiary=beneficiary,
                repository_name="RootedOps",
            )
            self.assertTrue(decision.eligible, beneficiary)

        for beneficiary in EXCLUDED_BENEFICIARIES:
            decision = evaluate_eligibility(
                organization_restricted=True,
                policy_scope="rooted-psyche-google-allowance",
                beneficiary=beneficiary,
                repository_name="RootedOps",
            )
            self.assertFalse(decision.eligible, beneficiary)

        for unknown in (None, "", "unknown", "other-project"):
            decision = evaluate_eligibility(
                organization_restricted=True,
                policy_scope="rooted-psyche-google-allowance",
                beneficiary=unknown,
                repository_name="RootedOps",
            )
            self.assertFalse(decision.eligible, repr(unknown))


class CliIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = str(Path(self.enterContext(tempfile.TemporaryDirectory())).resolve())
        self.home = Path(temp)
        self.workspace = self.home / "projects"
        self.repo = self.workspace / "RootedOps"
        (self.repo / ".git").mkdir(parents=True)
        self.addCleanup(os.umask, os.umask(0o022))
        self.enterContext(patch.dict(os.environ, {"HOME": str(Path(temp).resolve()), "OPENAI_API_KEY": "secret-val"}))
        self.enterContext(patch.object(ollama_handoff.shutil, "which", return_value="/fixture/opencode"))
        self.enterContext(patch.object(ollama_local, "stage_ripgrep", return_value={
            "path": "/fixture/rg", "version": "ripgrep 16.0.0", "sha256": "b" * 64,
            "dependencies": []}))
        self.enterContext(patch.object(ollama_local, "qualify_ripgrep_sandbox", return_value=[
            "ripgrep-glob-files", "ripgrep-grep-nested", "ripgrep-read-nested"]))
        self.enterContext(
            patch.object(
                ollama_handoff,
                "sandbox_command",
                side_effect=lambda binary, directory, *args: [binary, *args],
            )
        )
        self.ollama = self.enterContext(
            patch.object(
                ollama_handoff,
                "ollama_json",
                side_effect=[
                    {"cloud": {"disabled": True}},
                    {"models": [{"name": MODEL, "digest": "a" * 64}]},
                ],
            )
        )
        self.enterContext(
            patch.object(
                ollama_handoff,
                "verify_opencode",
                return_value=None,
            )
        )
        class FakeLocalGateway:
            def __init__(self, *args, **kwargs):
                self.base_url = "http://127.0.0.1:4097/v1"
                self.port = 4097
                self.token = "t" * 48
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
        self.enterContext(patch.object(ollama_local, "LocalInferenceGateway", FakeLocalGateway))
        self.enterContext(
            patch.object(
                ollama_local,
                "sandbox_command",
                side_effect=lambda binary, run, work, **kw: [binary],
            )
        )
        self.enterContext(
            patch.object(
                ollama_local,
                "qualify_sandbox",
                return_value=["allowed-shell"],
            )
        )
        from contextlib import contextmanager
        @contextmanager
        def fake_private_server(*args, **kwargs):
            yield ["/fixture/opencode"], {"OPENCODE_PASSWORD": "secret"}, "http://127.0.0.1:4096", 4096
        self.enterContext(patch.object(ollama_local, "private_server", side_effect=fake_private_server))
        def fake_execute(cmd, **kwargs):
            if "--version" in cmd:
                return subprocess.CompletedProcess(cmd, 0, b"opencode v2.4.4\n", b"")
            return subprocess.CompletedProcess(cmd, 0, event_bytes(EVENTS), b"")
        self.runner = self.enterContext(
            patch.object(
                ollama_handoff,
                "execute",
                side_effect=fake_execute,
            )
        )
        isolated_test_report_dir = self.enterContext(
            tempfile.TemporaryDirectory()
        )
        from unittest import mock
        self.enterContext(mock.patch.dict(
            "os.environ",
            {"MAC_AI_REPORT_DIR": str(Path(isolated_test_report_dir).resolve())},
        ))

    def invoke(self, *argv, stdin_text="Inspect status"):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(sys, "stdin", io.StringIO(stdin_text)):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli_main(list(argv))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_status_readonly_and_eligibility_preview(self):
        code, out, err = self.invoke("status", "--beneficiary", "commercial-only", "--json")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        by_id = {p["provider_id"]: p for p in data["providers"]}
        self.assertEqual(by_id["ollama"]["implementation_status"], "implemented")
        self.assertTrue(by_id["ollama"]["eligibility_preview"]["eligible"])
        self.assertFalse(by_id["google-antigravity"]["eligibility_preview"]["eligible"])

    def test_doctor_ollama_and_planned_provider(self):
        code, out, _ = self.invoke("doctor", "--provider", "ollama", "--json")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["healthy"])

        code, out, _ = self.invoke(
            "doctor", "--provider", "google-gemini-api", "--beneficiary", "rooted-psyche", "--json"
        )
        self.assertEqual(code, 1)
        report = json.loads(out)
        self.assertEqual(report["status"], "unimplemented")
        self.assertTrue(report["eligibility"]["eligible"])

    def test_doctor_reports_missing_ripgrep_runtime_dependency_as_unhealthy(self):
        adapter = ollama_local.OllamaOpenCodeAdapter(build_default_registry().get("ollama").capability)
        missing_library = "/opt/homebrew/Cellar/pcre2/10.49/lib/libpcre2-8.0.dylib"
        with patch.object(ollama_handoff.shutil, "which", return_value="/fixture/opencode"), \
             patch.object(ollama_local, "verify_inference_model", return_value="a" * 64), \
             patch.object(ollama_local, "stage_ripgrep",
                          side_effect=ContractError(f"Ripgrep runtime dependency is missing: {missing_library}")):
            report = adapter.doctor(DoctorRequest("ollama", model=MODEL, context_budget=16384))
        self.assertFalse(report.healthy)
        self.assertIn(missing_library, report.summary)
        self.assertNotIn("native-ripgrep-glob-grep-read-sandbox-verified", report.checks)

    def test_run_ollama_writes_private_common_receipt(self):
        code, out, err = self.invoke(
            "run",
            "RootedOps",
            "--provider",
            "ollama",
            "--beneficiary",
            "rootedops-shared-rooted-psyche",
            "--workspace",
            str(self.workspace),
            "--prompt",
            "Summarize changes",
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, "verified reply\n")
        self.assertIn("Receipt:", err)

        logs = self.home / "Library/Logs/rootedops"
        receipt_path, = logs.glob("*.json")
        self.assertEqual(stat.S_IMODE(logs.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(receipt_path.stat().st_mode), 0o600)
        receipt = json.loads(receipt_path.read_text())
        self.assertEqual(receipt["schema_version"], 1)
        self.assertEqual(receipt["execution_agent"], "opencode")
        self.assertEqual(receipt["inference_provider"], "ollama")
        self.assertEqual(receipt["lifecycle_state"], "completed")
        self.assertEqual(receipt["backend_session_id"], "ses_mac_ai")
        self.assertNotIn("Summarize changes", json.dumps(receipt))
        self.assertNotIn("verified reply", json.dumps(receipt))

    def test_run_timeout_emits_interrupted_receipt_and_continuation(self):
        self.runner.side_effect = subprocess.TimeoutExpired([], 2)
        code, out, _ = self.invoke(
            "run",
            "RootedOps",
            "--provider",
            "ollama",
            "--workspace",
            str(self.workspace),
            "--timeout",
            "2",
            "--prompt",
            "Check timeout",
            "--json",
        )
        self.assertEqual(code, 124)
        payload = json.loads(out)
        self.assertEqual(payload["receipt"]["lifecycle_state"], "interrupted")
        self.assertEqual(payload["continuation"]["lifecycle_state"], "interrupted")
        self.assertEqual(payload["continuation"]["provider_id"], "ollama")

    def test_run_rejects_ineligible_and_unknown_providers_fail_closed(self):
        code, _, err = self.invoke(
            "run",
            "RootedOps",
            "--provider",
            "google-antigravity",
            "--beneficiary",
            "unknown",
            "--workspace",
            str(self.workspace),
            "--prompt",
            "Should fail",
        )
        self.assertEqual(code, 1)
        self.assertIn("fails closed", err)
        self.runner.assert_not_called()

        code, _, err = self.invoke(
            "run",
            "RootedOps",
            "--provider",
            "unknown-provider",
            "--workspace",
            str(self.workspace),
            "--prompt",
            "Should fail",
        )
        self.assertEqual(code, 1)
        self.assertIn("Explicit provider selection", err)
        self.runner.assert_not_called()

    def test_run_ollama_rejects_write_authorization_mode(self):
        code, _, err = self.invoke(
            "run",
            "RootedOps",
            "--provider",
            "ollama",
            "--authorization-mode",
            "workspace-write",
            "--workspace",
            str(self.workspace),
            "--prompt",
            "Should fail",
        )
        self.assertEqual(code, 1)
        self.assertIn("--scope", err)
        self.runner.assert_not_called()

class EntryPointTests(unittest.TestCase):
    def test_executable_wrapper_help(self):
        run = subprocess.run(
            [str(ROOT / "scripts/mac_ai_handoff.sh"), "--help"],
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertIn("usage: mac-ai-handoff", run.stdout)


if __name__ == "__main__":
    unittest.main()

