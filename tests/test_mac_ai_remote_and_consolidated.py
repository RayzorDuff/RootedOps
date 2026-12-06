"""Offline regression tests for SSH remote agents, consolidated Ollama, and acceptance diagnostics."""

from contextlib import contextmanager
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
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import mac_ai_acceptance
import ollama_handoff
from mac_ai import antigravity, codex, hosted, ollama_local, remote, runtime
from mac_ai.cli import main as cli_main
from mac_ai.eligibility import evaluate_profile_eligibility
from mac_ai.providers import DoctorRequest, builtin_capabilities
from mac_ai.schema import ContractError


class ProfileEligibilityTests(unittest.TestCase):
    def test_profile_eligibility_blocks_cross_profile_rotation(self):
        self.assertTrue(
            evaluate_profile_eligibility(
                "dank", "mushroomprocess", organization_restricted=True, policy_scope="x"
            ).eligible
        )
        self.assertFalse(
            evaluate_profile_eligibility(
                "rooted", "mushroomprocess", organization_restricted=True, policy_scope="x"
            ).eligible
        )
        self.assertFalse(
            evaluate_profile_eligibility(
                "dank", "rooted-psyche", organization_restricted=True, policy_scope="x"
            ).eligible
        )
        self.assertTrue(
            evaluate_profile_eligibility(
                "edanks", "personal", organization_restricted=True, policy_scope="x"
            ).eligible
        )
        self.assertFalse(
            evaluate_profile_eligibility(
                "unknown-profile", "rooted-psyche", organization_restricted=True, policy_scope="x"
            ).eligible
        )


class RemoteConfigAndSshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.cfg_dir = self.root / "cfg"
        self.cfg_dir.mkdir(mode=0o700)
        self.key_file = self.cfg_dir / "id_ed25519_dank"
        self.key_file.write_text("PRIVATE_KEY_DO_NOT_READ")
        self.key_file.chmod(0o600)
        self.known_hosts = self.cfg_dir / "known_hosts"
        self.known_hosts.write_text("linode.example.invalid ssh-ed25519 AAAA\n")
        self.cfg_file = self.cfg_dir / "remote-profiles.json"
        self.cfg_file.write_text(
            json.dumps(
                {
                    "host": "linode.example.invalid",
                    "port": 2222,
                    "known_hosts_file": str(self.known_hosts),
                    "profiles": {
                        "dank": {
                            "linux_user": "ai-dank",
                            "ssh_identity_file": str(self.key_file),
                            "attested_account": "dank@example.org",
                        },
                        "rooted": {
                            "linux_user": "ai-rooted",
                            "ssh_identity_file": str(self.key_file),
                            "attested_account": "rooted@example.org",
                        },
                    },
                }
            )
        )
        self.cfg_file.chmod(0o600)

    def test_load_profile_and_strict_ssh_command(self):
        profile = remote.load_remote_profile("dank", self.cfg_file)
        self.assertEqual(profile.linux_user, "ai-dank")
        self.assertEqual(profile.port, 2222)
        with patch.object(remote, "find_ssh_binary", return_value="/usr/bin/ssh"):
            cmd = remote.build_ssh_base_command(profile)
        self.assertIn("-T", cmd)
        self.assertIn("RequestTTY=no", cmd)
        self.assertIn("BatchMode=yes", cmd)
        self.assertIn("StrictHostKeyChecking=yes", cmd)
        self.assertIn("IdentitiesOnly=yes", cmd)
        self.assertIn("ForwardAgent=no", cmd)
        self.assertIn("PasswordAuthentication=no", cmd)
        self.assertIn(f"UserKnownHostsFile={self.known_hosts}", cmd)
        self.assertEqual(cmd[-1], "ai-dank@linode.example.invalid")

    def test_rejects_world_readable_identity_or_mismatched_user(self):
        self.key_file.chmod(0o644)
        with self.assertRaisesRegex(ContractError, "0600"):
            remote.load_remote_profile("dank", self.cfg_file)
        self.key_file.chmod(0o600)

        bad_cfg = self.cfg_dir / "bad.json"
        bad_cfg.write_text(
            json.dumps(
                {
                    "host": "linode.example.invalid",
                    "profiles": {
                        "dank": {
                            "linux_user": "ai-rooted",
                            "ssh_identity_file": str(self.key_file),
                        }
                    },
                }
            )
        )
        bad_cfg.chmod(0o600)
        with self.assertRaisesRegex(ContractError, "ai-dank"):
            remote.load_remote_profile("dank", bad_cfg)

    def test_truncated_archive_refused_before_extraction(self):
        profile = remote.load_remote_profile("dank", self.cfg_file)
        result = subprocess.CompletedProcess([], 0, b"partial", b"")
        result.stdout_truncated = True
        dest = self.root / "truncated"
        with patch.object(remote, "run_ssh_command", return_value=result):
            with self.assertRaisesRegex(ContractError, "truncated"):
                remote.retrieve_remote_workspace(profile, ".local/share/rootedops-mac-ai/runs/test", dest)
        self.assertFalse(dest.exists())

    def test_dot_run_ids_refused(self):
        for value in (".", ".."):
            with self.assertRaises(ContractError):
                remote.remote_run_relpath(value)

    def test_tar_pack_and_unpack_rejects_traversal_and_symlinks(self):
        src = self.root / "src"
        src.mkdir()
        (src / "a.py").write_text("print(1)\n")
        tar_bytes = remote.pack_directory_to_tar_bytes(src)
        dest = self.root / "dest"
        remote.unpack_tar_bytes_to_directory(tar_bytes, dest)
        self.assertEqual((dest / "a.py").read_text(), "print(1)\n")

        import tarfile
        bad_buf = io.BytesIO()
        with tarfile.open(fileobj=bad_buf, mode="w") as tf:
            info = tarfile.TarInfo("../escape.txt")
            info.size = 4
            tf.addfile(info, io.BytesIO(b"evil"))
        with self.assertRaisesRegex(ContractError, "Unsafe path"):
            remote.unpack_tar_bytes_to_directory(bad_buf.getvalue(), self.root / "dest2")


class RemoteAgentExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.workspace = self.home / "projects"
        self.repo = self.workspace / "MushroomProcess"
        self.repo.mkdir(parents=True)
        env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        subprocess.run(["git", "-C", str(self.repo), "init", "-q"], env=env, check=True)
        (self.repo / "fixture.py").write_text("def add(a, b):\n    return a - b\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "."], env=env, check=True)
        subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "init"],
            env=env,
            check=True,
        )

        cfg_dir = self.home / "Library/Application Support/RootedOps/MacAI"
        cfg_dir.mkdir(parents=True, mode=0o700)
        key_file = cfg_dir / "id_ed25519"
        key_file.write_text("SYNTHETIC_KEY")
        key_file.chmod(0o600)
        cfg_file = cfg_dir / "remote-profiles.json"
        cfg_file.write_text(
            json.dumps(
                {
                    "host": "linode.example.invalid",
                    "profiles": {
                        "dank": {
                            "linux_user": "ai-dank",
                            "ssh_identity_file": str(key_file),
                            "attested_account": "dank@example.org",
                        },
                        "rooted": {
                            "linux_user": "ai-rooted",
                            "ssh_identity_file": str(key_file),
                            "attested_account": "rooted@example.org",
                        },
                    },
                }
            )
        )
        cfg_file.chmod(0o600)

        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "HOME": str(self.home),
                    "MAC_AI_REPORT_DIR": str(self.home / "Reports"),
                    "MAC_AI_REMOTE_CONFIG": str(cfg_file),
                },
            )
        )

    def _invoke(self, *argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(sys, "stdin", io.StringIO("")), \
             patch("sys.stdout", stdout), patch("sys.stderr", stderr):
            code = cli_main(list(argv))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_remote_antigravity_doctor_and_run(self):
        agy_stream = (
            '{"type":"init","session_id":"agy-remote-1"}\n'
            '{"type":"message","role":"assistant","content":"REMOTE_AGY_OK"}\n'
            '{"type":"result","status":"success","stats":{"input_tokens":10,"output_tokens":5}}\n'
        ).encode("utf-8")

        def fake_ssh(profile, remote_command, *, stdin_bytes=b"", timeout=30):
            if remote_command == "id -un":
                return subprocess.CompletedProcess([], 0, b"ai-dank\n", b"")
            if "--version" in remote_command:
                return subprocess.CompletedProcess([], 0, b"1.5.25\n", b"")
            if "usage --json" in remote_command:
                return subprocess.CompletedProcess([], 0, json.dumps({"remainingFraction": 0.9}).encode(), b"")
            if "agy\" models" in remote_command:
                return subprocess.CompletedProcess([], 0, b"default\n", b"")
            if "tar -cf -" in remote_command:
                tmp = self.home / "ret_src"
                tmp.mkdir(exist_ok=True)
                (tmp / "fixture.py").write_text("def add(a, b):\n    return a + b\n")
                return subprocess.CompletedProcess([], 0, remote.pack_directory_to_tar_bytes(tmp), b"")
            if "python3 -c" in remote_command:
                return subprocess.CompletedProcess([], 0, agy_stream, b"")
            return subprocess.CompletedProcess([], 0, b"", b"")

        with patch.object(antigravity, "probe_remote_identity", return_value="ai-dank"), \
             patch.object(antigravity, "run_ssh_command", side_effect=fake_ssh), \
             patch.object(antigravity, "prepare_remote_workspace", return_value=".local/share/rootedops-mac-ai/runs/r1"), \
             patch.object(antigravity, "retrieve_remote_workspace", side_effect=lambda p, r, d: (d / "fixture.py").write_text("def add(a, b):\n    return a + b\n")), \
             patch.object(antigravity, "run_remote_validation", return_value={"argv": ["python3", "-m", "unittest"], "exit_code": 0}), \
             patch.object(antigravity, "cleanup_remote_run") as cleanup_mock:
            d_code, d_out, _ = self._invoke(
                "doctor", "--provider", "google-antigravity", "--auth-profile", "dank",
                "--beneficiary", "mushroomprocess", "--json",
            )
            self.assertEqual(d_code, 0)
            self.assertTrue(json.loads(d_out)["healthy"])

            r_code, r_out, _ = self._invoke(
                "run", "MushroomProcess", "--workspace", str(self.workspace),
                "--provider", "google-antigravity", "--auth-profile", "dank",
                "--antigravity-transport", "print",
                "--beneficiary", "mushroomprocess", "--approve-disclosure",
                "--authorization-mode", "workspace-write", "--allow-tools",
                "--scope", "fixture.py", "--validate", "python3 -m unittest",
                "--prompt", "Fix add()", "--json",
            )
        self.assertEqual(r_code, 0)
        payload = json.loads(r_out)
        self.assertEqual(payload["receipt"]["auth_profile"]["profile_id"], "dank")
        self.assertEqual(payload["receipt"]["auth_profile"]["account_scope"], "dank@example.org")
        self.assertEqual(payload["receipt"]["execution_location"], "remote-linode")
        self.assertEqual(payload["receipt"]["workspace_evidence"]["changed_files"], ["fixture.py"])
        cleanup_mock.assert_not_called()
        self.assertTrue(payload["receipt"]["workspace_evidence"]["remote_retained"])

    def test_remote_codex_doctor_and_run_preserves_unknown_quota(self):
        codex_stream = (
            '{"type":"thread.started","thread_id":"th_123"}\n'
            '{"type":"item.completed","item":{"type":"command_execution","command":"pwd","exit_code":0}}\n'
            '{"type":"item.completed","item":{"type":"agent_message","text":"REMOTE_CODEX_OK"}}\n'
            '{"type":"turn.completed","usage":{"input_tokens":12,"output_tokens":6}}\n'
        ).encode("utf-8")

        def fake_ssh(profile, remote_command, *, stdin_bytes=b"", timeout=30):
            if remote_command == "id -un":
                return subprocess.CompletedProcess([], 0, b"ai-rooted\n", b"")
            if "--version" in remote_command:
                return subprocess.CompletedProcess([], 0, b"codex-cli 0.174.0\n", b"")
            if "login status" in remote_command:
                return subprocess.CompletedProcess([], 0, b"Logged in using ChatGPT\n", b"")
            if "python3 -c" in remote_command:
                return subprocess.CompletedProcess([], 0, codex_stream, b"")
            return subprocess.CompletedProcess([], 0, b"", b"")

        with patch.object(codex, "probe_remote_identity", return_value="ai-rooted"), \
             patch.object(codex, "run_ssh_command", side_effect=fake_ssh), \
             patch.object(codex, "prepare_remote_workspace", return_value=".local/share/rootedops-mac-ai/runs/r2"), \
             patch.object(codex, "retrieve_remote_workspace"), \
             patch.object(codex, "cleanup_remote_run") as cleanup_mock:
            d_code, d_out, _ = self._invoke(
                "doctor", "--provider", "openai-chatgpt", "--auth-profile", "rooted",
                "--beneficiary", "rooted-psyche", "--json",
            )
            self.assertEqual(d_code, 0)
            d_payload = json.loads(d_out)
            self.assertEqual(d_payload["allowance"]["status"], "unknown")
            self.assertEqual(d_payload["allowance"]["source"], "no-supported-quota-interface-verified")

            r_code, r_out, _ = self._invoke(
                "run", "MushroomProcess", "--workspace", str(self.workspace),
                "--provider", "openai-chatgpt", "--auth-profile", "rooted",
                "--beneficiary", "rooted-psyche", "--approve-disclosure",
                "--allow-unknown-allowance", "--allow-tools",
                "--prompt", "Run pwd", "--json",
            )
        self.assertEqual(r_code, 0)
        payload = json.loads(r_out)
        self.assertEqual(payload["receipt"]["allowance"]["status"], "unknown")
        self.assertEqual(payload["receipt"]["tool_status"]["succeeded"], 1)
        self.assertEqual(payload["receipt"]["token_usage"], {"input_tokens": 12, "output_tokens": 6})
        cleanup_mock.assert_not_called()
        self.assertTrue(payload["receipt"]["workspace_evidence"]["remote_retained"])


class ConsolidatedOllamaTests(unittest.TestCase):
    def test_supported_models_and_strict_config(self):
        self.assertEqual(
            ollama_local.SUPPORTED_OLLAMA_MODELS,
            ("qwen3.5-opencode:16k", "mimo-opencode:16k", "gemma4-opencode:16k", "qwen2.5-coder:7b", "gpt-oss-mac-ai:16k", "gpt-oss-mac-ai:32k"),
        )
        identity, cfg = ollama_local.ollama_opencode_config(
            "gemma4-opencode:16k", 16384, tools=True, write=True,
            gateway_url="http://127.0.0.1:48321/v1", gateway_token="synthetic-token-" + "x" * 32)
        self.assertEqual(identity, "rootedops-ollama")
        self.assertEqual(cfg["providers"][identity]["settings"]["baseURL"], "http://127.0.0.1:48321/v1")
        actions = {p["action"]: p["effect"] for p in cfg["permissions"]}
        self.assertEqual(actions["shell"], "allow")
        self.assertEqual(actions["edit"], "allow")

    def test_scoped_edit_and_validation_with_consolidated_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            ws = home / "projects"
            repo = ws / "RootedOps"
            repo.mkdir(parents=True)
            env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
            subprocess.run(["git", "-C", str(repo), "init", "-q"], env=env, check=True)
            (repo / "fixture.py").write_text("def add(a, b):\n    return a - b\n")
            subprocess.run(["git", "-C", str(repo), "add", "."], env=env, check=True)
            subprocess.run(
                ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "init"],
                env=env,
                check=True,
            )

            events = (
                b'{"type":"tool_use","sessionID":"ses_ol","part":{"state":{"status":"completed"}}}\n'
                b'{"type":"text","sessionID":"ses_ol","part":{"text":"MAC_AI_EDIT_OK"}}\n'
                b'{"type":"step_finish","sessionID":"ses_ol","part":{"reason":"stop"}}\n'
            )

            @contextmanager
            def fake_server(*args, **kwargs):
                yield ["/fixture/opencode"], {"OPENCODE_PASSWORD": "pw"}, "http://127.0.0.1:5001", 5001

            @contextmanager
            def fake_gateway(*args, **kwargs):
                class Gateway:
                    base_url = "http://127.0.0.1:41414/v1"
                    token = "synthetic-gateway-token-" + "x" * 32
                    port = 41414
                yield Gateway()

            def fake_exec(cmd, *, cwd, **kwargs):
                if "--version" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, b"opencode v2.4.4\n", b"")
                if "run" in cmd:
                    (Path(cwd) / "fixture.py").write_text("def add(a, b):\n    return a + b\n")
                    return subprocess.CompletedProcess(cmd, 0, events, b"")
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with patch.dict(os.environ, {"HOME": str(home), "MAC_AI_REPORT_DIR": str(home / "Reports")}), \
                 patch.object(ollama_handoff.shutil, "which", return_value="/fixture/opencode"), \
                 patch.object(ollama_handoff, "verify_model", return_value="b" * 64), \
                 patch.object(ollama_local, "sandbox_command", side_effect=lambda b, r, w, **kw: [b]), \
                 patch.object(ollama_local, "stage_ripgrep", side_effect=lambda run: {
                     "path": str(Path(run) / "runtime/tool-bin/rg"), "version": "ripgrep 15.0.0",
                     "sha256": "c" * 64, "dependencies": []}), \
                 patch.object(ollama_local, "qualify_sandbox", return_value=["allowed-shell"]), \
                 patch.object(ollama_local, "LocalInferenceGateway", side_effect=fake_gateway), \
                 patch.object(ollama_local, "private_server", side_effect=fake_server), \
                 patch.object(ollama_local, "python_executables", return_value=(Path(sys.executable),)), \
                 patch.object(ollama_handoff, "execute", side_effect=fake_exec):
                stdout, stderr = io.StringIO(), io.StringIO()
                with patch("sys.stdout", stdout), patch("sys.stderr", stderr):
                    code = cli_main([
                        "run", "RootedOps", "--workspace", str(ws),
                        "--provider", "ollama", "--model", "qwen3.5-opencode:16k",
                        "--authorization-mode", "workspace-write", "--allow-tools",
                        "--scope", "fixture.py", "--validate", "python3 -c pass",
                        "--prompt", "Fix add", "--json",
                    ])
            self.assertEqual(code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["receipt"]["model"]["digest"], "b" * 64)
            self.assertEqual(payload["receipt"]["workspace_evidence"]["changed_files"], ["fixture.py"])
            self.assertEqual(payload["receipt"]["tool_status"]["succeeded"], 1)


class AcceptanceAndDiagnosticTests(unittest.TestCase):
    def test_failure_classification_and_stage_budgets(self):
        self.assertEqual(
            mac_ai_acceptance.classify_failure({"error_code": "budget-exhaustion"}),
            "local-request-budget-exhausted",
        )
        self.assertEqual(
            mac_ai_acceptance.classify_failure({"error_code": "provider-rate-limit", "workspace_evidence": {"upstream_http_status": 429}}),
            "upstream-rate-limited",
        )
        self.assertEqual(
            mac_ai_acceptance.classify_failure({"error_code": "provider-transport", "workspace_evidence": {"upstream_http_status": 502}}),
            "transport-failure",
        )
        self.assertEqual(
            mac_ai_acceptance.classify_failure({"error_code": "upstream-allowance-exhausted", "workspace_evidence": {"upstream_http_status": 402}}),
            "upstream-allowance-exhausted",
        )
        self.assertEqual(
            mac_ai_acceptance.classify_failure({"error_code": "model-incompatibility", "workspace_evidence": {"upstream_http_status": 400}}),
            "model-incompatibility",
        )

        stages = mac_ai_acceptance.build_stage_definitions(
            max_requests=None, edit_max_requests=None, max_tokens=200000, timeout=180, provider="runcrate-free"
        )
        self.assertEqual(stages["text"]["max_requests"], 6)
        self.assertEqual(stages["edit"]["max_requests"], 12)

        ollama_cmd = mac_ai_acceptance.build_run_command("mac-ai-handoff", Path("/tmp"), "ollama", "qwen3.5-opencode:16k", stages["text"])
        self.assertNotIn("--approve-disclosure", ollama_cmd)
        self.assertNotIn("--allow-unknown-allowance", ollama_cmd)

    def test_parse_partial_events_preserves_tool_evidence(self):
        raw = (
            b'{"type":"tool_use","sessionID":"ses_1","part":{"state":{"status":"completed"}}}\n'
            b'{"type":"tool_use","sessionID":"ses_1","part":{"state":{"status":"failed"}}}\n'
        )
        sid, tools = hosted.parse_partial_events(raw)
        self.assertEqual(sid, "ses_1")
        self.assertEqual(tools["attempted"], 2)
        self.assertEqual(tools["succeeded"], 1)
        self.assertEqual(tools["failed"], 1)


if __name__ == "__main__":
    unittest.main()

