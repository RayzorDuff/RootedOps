"""Focused regressions for remote process supervision and artifact safety."""
import io
import base64
import ast
import re
import sys
import tarfile
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mac_ai import remote
from mac_ai.schema import ContractError


class RemoteHardeningTests(unittest.TestCase):
    def test_supervisor_owns_process_group_no_mutable_pid_or_agent_trust(self):
        command = remote.build_remote_supervisor("codex", ".local/share/rootedops-mac-ai/runs/run-1", ["__CODEX_BIN__", "exec"], 30)
        encoded = max(re.findall(r"[A-Za-z0-9+/]{200,}={0,2}", command), key=len)
        runner = base64.b64decode(encoded).decode()
        self.assertIn("start_new_session=True", runner)
        self.assertIn("killpg(child.pid", runner)
        self.assertIn("stdout.ndjson", runner)
        ast.parse(runner)
        self.assertIn("sys.stdin.buffer.read()", runner)
        self.assertNotIn("hello", command)
        self.assertNotIn("agent.pid", runner)
        with self.assertRaisesRegex(ContractError, "Antigravity is fail-closed"):
            remote.build_remote_supervisor("antigravity", ".local/share/rootedops-mac-ai/runs/run-1", [], 30)

    def test_remote_native_dispatch_requires_bubblewrap_probe(self):
        from unittest.mock import patch
        import subprocess
        profile = remote.RemoteProfileConfig("dank", "host", 22, "ai-dank", Path("/key"))
        with patch.object(remote, "run_ssh_command", return_value=subprocess.CompletedProcess([], 0, b"", b"")) as call:
            remote.probe_remote_bubblewrap(profile)
        self.assertIn("--unshare-all", call.call_args.args[1])
        with patch.object(remote, "run_ssh_command", return_value=subprocess.CompletedProcess([], 1, b"", b"")):
            with self.assertRaisesRegex(ContractError, "native execution remains disabled"):
                remote.probe_remote_bubblewrap(profile)

    def test_validation_requires_bubblewrap_networkless_sandbox(self):
        from unittest.mock import patch
        import subprocess
        profile = remote.RemoteProfileConfig("dank", "host", 22, "ai-dank", Path("/key"))
        with patch.object(remote, "run_ssh_command", return_value=subprocess.CompletedProcess([], 0, b"", b"")) as call:
            remote.run_remote_validation(profile, ".local/share/rootedops-mac-ai/runs/r1", "python3 -m unittest")
        command = call.call_args.args[1]
        self.assertIn("command -v bwrap", command)
        self.assertIn("--unshare-net", command)
        self.assertIn("--ro-bind / /", command)
        self.assertIn("--bind", command)

    def test_ssh_capture_limit_flags_binary_overflow(self):
        from unittest.mock import patch
        import subprocess
        import sys
        profile = remote.RemoteProfileConfig("dank", "host", 22, "ai-dank", Path("/key"))
        with patch.object(remote, "build_ssh_base_command", return_value=[
            sys.executable, "-c", "import sys;sys.stdout.buffer.write(b'x'*100)"
        ]):
            result = remote.run_ssh_command(profile, "ignored", stdout_limit=10)
        self.assertEqual(result.stdout, b"x" * 10)
        self.assertTrue(result.stdout_truncated)
        with self.assertRaises(ValueError):
            remote.run_ssh_command(profile, "ignored", stdout_limit=32_000_001)

    def test_archive_duplicate_and_link_rejected_before_writes(self):
        payload = io.BytesIO()
        with tarfile.open(fileobj=payload, mode="w") as tf:
            for _ in range(2):
                info = tarfile.TarInfo("same.txt")
                info.size = 1
                tf.addfile(info, io.BytesIO(b"x"))
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / "dest"
            with self.assertRaisesRegex(ContractError, "Duplicate"):
                remote.unpack_tar_bytes_to_directory(payload.getvalue(), dest)
            self.assertEqual(list(dest.iterdir()), [])

    def test_remote_cleanup_refuses_mutable_pid_signal(self):
        with self.assertRaisesRegex(ContractError, "cleanup is disabled"):
            remote.cleanup_remote_run(None, ".local/share/rootedops-mac-ai/runs/r1")


if __name__ == "__main__":
    unittest.main()
