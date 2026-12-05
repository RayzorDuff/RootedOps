"""Exercise the local handoff CLI with controlled Ollama and OpenCode responses."""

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
import ollama_handoff as handoff


MODEL = handoff.DEFAULT_MODEL
EVENTS = [
    {"type": "text", "sessionID": "ses_fixture", "part": {"text": 'answer "quoted"\nnext line'}},
    {"type": "step_finish", "sessionID": "ses_fixture", "part": {"reason": "stop"}},
]


def event_bytes(events):
    return "\n".join(json.dumps(event) for event in events).encode()


class HandoffTests(unittest.TestCase):
    def setUp(self):
        temp = str(Path(self.enterContext(tempfile.TemporaryDirectory())).resolve())
        self.home = Path(temp)
        self.workspace = self.home / "projects"
        self.repo = self.workspace / "example"
        (self.repo / ".git").mkdir(parents=True)
        self.addCleanup(os.umask, os.umask(0o022))
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(Path(temp).resolve()), "OPENAI_API_KEY": "fixture-secret", "HTTPS_PROXY": "fixture-proxy",
        }))
        self.enterContext(patch.object(handoff.shutil, "which", return_value="/fixture/opencode"))
        self.enterContext(patch.object(handoff, "sandbox_command", side_effect=lambda binary, directory, *args: [binary, *args]))
        self.ollama = self.enterContext(patch.object(handoff, "ollama_json", side_effect=[
            {"cloud": {"disabled": True}},
            {"models": [{"name": MODEL, "digest": "a" * 64}]},
        ]))
        self.version = self.enterContext(patch.object(
            handoff.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, b"opencode v2.4.4\n", b""),
        ))
        self.runner = self.enterContext(patch.object(
            handoff, "execute", return_value=subprocess.CompletedProcess([], 0, event_bytes(EVENTS)),
        ))

    def invoke(self, *extra, prompt='--a flag\n"quoted" \\ text\n', target="example"):
        argv = ["ollama_handoff", target, "--workspace", str(self.workspace), "--model", MODEL, *extra]
        with patch.object(sys, "argv", argv), patch.object(sys, "stdin", io.StringIO(prompt)):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                status = handoff.main()
        return status, stdout.getvalue(), stderr.getvalue()

    def receipt(self):
        directory = self.home / "Library/Logs/rootedops"
        path, = directory.glob("*.json")
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        return json.loads(path.read_text())

    def test_multiline_stdin_command_and_receipt(self):
        status, output, diagnostics = self.invoke("--context", "8192")
        self.assertEqual(status, 0)
        self.assertEqual(output, 'answer "quoted"\nnext line\n')
        command = self.runner.call_args.args[0]
        kwargs = self.runner.call_args.kwargs
        self.assertEqual(command, ["/fixture/opencode", "run", "--standalone", "--format",
                                   "json", "--agent", "handoff", "--model", f"{handoff.PROVIDER}/{MODEL}"])
        self.assertEqual(kwargs["prompt"], b'--a flag\n"quoted" \\ text\n')
        self.assertNotEqual(Path(kwargs["cwd"]), self.repo)
        self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
        self.assertNotIn("HTTPS_PROXY", kwargs["env"])
        config = json.loads(kwargs["env"]["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(config["enabled_providers"], [handoff.PROVIDER])
        self.assertEqual(config["agent"]["handoff"]["permission"], {"*": "deny"})
        self.assertEqual(config["provider"][handoff.PROVIDER]["models"][MODEL]["limit"]["context"], 8192)
        receipt = self.receipt()
        self.assertIn(receipt["run_id"], diagnostics)
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(receipt["backend_session_id"], "ses_fixture")
        self.assertNotIn("answer", json.dumps(receipt))
        self.assertNotIn("quoted", json.dumps(receipt))

    def test_prompt_option_takes_precedence(self):
        self.assertEqual(self.invoke("--prompt=-literal", prompt="ignored")[0], 0)
        self.assertEqual(self.runner.call_args.kwargs["prompt"], b"-literal")

    def test_propagates_child_exit(self):
        self.runner.return_value = subprocess.CompletedProcess([], 37, b"", b"fixture-secret")
        status, output, diagnostics = self.invoke()
        self.assertEqual((status, output), (37, ""))
        self.assertNotIn("fixture-secret", diagnostics)
        self.assertEqual(self.receipt()["child_exit_code"], 37)

    def test_timeout_has_failure_receipt(self):
        self.runner.side_effect = subprocess.TimeoutExpired([], 2)
        status, output, diagnostics = self.invoke("--timeout", "2")
        self.assertEqual((status, output), (124, ""))
        self.assertIn("deadline", diagnostics)
        self.assertEqual(self.receipt()["exit_code"], 124)

    def test_cloud_policy_failure_never_runs_child(self):
        self.ollama.side_effect = [{"cloud": {"disabled": False}}]
        self.assertEqual(self.invoke()[0], 1)
        self.runner.assert_not_called()
        self.assertEqual(self.receipt()["status"], "failed")

    def test_remote_alias_never_runs_child(self):
        self.ollama.side_effect = [
            {"cloud": {"disabled": True}},
            {"models": [{"name": MODEL, "digest": "a" * 64, "remote_host": "example.invalid"}]},
        ]
        self.assertEqual(self.invoke()[0], 1)
        self.runner.assert_not_called()

    def test_unreachable_ollama_never_runs_child(self):
        self.ollama.side_effect = handoff.HandoffError("Cannot verify Ollama")
        self.assertEqual(self.invoke()[0], 1)
        self.runner.assert_not_called()

    def test_repo_symlink_escape(self):
        external = self.home / "external"
        (external / ".git").mkdir(parents=True)
        (self.workspace / "escape").symlink_to(external, target_is_directory=True)
        self.assertEqual(self.invoke(target="escape")[0], 1)
        self.ollama.assert_not_called()

    def test_public_receipt_directory_prevents_dispatch(self):
        logs = self.home / "Library/Logs/rootedops"
        logs.mkdir(parents=True)
        logs.chmod(0o755)
        self.assertEqual(self.invoke()[0], 1)
        self.ollama.assert_not_called()

    def test_permission_event_is_rejected_even_with_successful_exit(self):
        self.runner.return_value = subprocess.CompletedProcess([], 0, event_bytes([
            *EVENTS, {"type": "tool_use", "part": {"tool": "bash"}},
        ]))
        status, output, diagnostics = self.invoke(prompt="Push, use SSH, and deploy")
        self.assertEqual((status, output), (1, ""))
        self.assertIn("unauthorized tool", diagnostics)
        self.assertEqual(self.receipt()["child_exit_code"], 0)

    def test_rejects_incomplete_or_error_events(self):
        for output in (b"", b"bad JSON", event_bytes(EVENTS[:1]),
                       event_bytes([*EVENTS, {"type": "error"}])):
            with self.subTest(output=output), self.assertRaises(handoff.HandoffError):
                handoff.verify_events(output, {})


class EntryPointTests(unittest.TestCase):
    def test_execution_deadline_terminates_hung_process(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            handoff.execute([sys.executable, "-c", "import time; time.sleep(60)"],
                            cwd=ROOT, env=os.environ.copy(), prompt=b"", timeout=0.1)

    def test_executable_wrappers(self):
        for name in ("ollama_handoff.sh", "rootedops_doctor.sh"):
            with self.subTest(name=name):
                run = subprocess.run([str(ROOT / "scripts" / name), "--help"],
                                     text=True, capture_output=True, check=True)
                self.assertIn("usage:", run.stdout)


if __name__ == "__main__":
    unittest.main()
