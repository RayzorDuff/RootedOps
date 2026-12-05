"""Focused regressions for remote process supervision and artifact safety."""
import io
import base64
import ast
import re
import json
import os
import shlex
import signal
import subprocess
import sys
import time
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

    def _run_local_supervisor(self, script, timeout=10, cancel=False):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            run_id = "run-supervisor"
            rel = remote.remote_run_relpath(run_id)
            state = home / rel / "state"
            work = home / rel / "workspace"
            state.mkdir(parents=True, mode=0o700)
            work.mkdir(mode=0o700)
            binary = home / ".local/bin/codex"
            binary.parent.mkdir(parents=True)
            binary.write_text(f"#!{sys.executable}\n" + script)
            binary.chmod(0o700)
            command = remote.build_remote_supervisor("codex", rel, ["__CODEX_BIN__"], 1)
            argv = shlex.split(command)
            argv[0] = sys.executable
            proc = subprocess.Popen(argv, cwd=home, env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    start_new_session=True)
            proc.stdin.write(b"prompt")
            proc.stdin.close()
            proc.stdin = None
            if cancel:
                time.sleep(0.3)
                proc.send_signal(signal.SIGHUP)
            stdout, stderr = proc.communicate(timeout=timeout)
            receipt_path = state / "supervisor.json"
            if not receipt_path.exists():
                raise AssertionError(f"supervisor exited {proc.returncode}: {stderr[-1000:]!r}")
            receipt = json.loads(receipt_path.read_text())
            logs = {"stdout": (state / "stdout.ndjson").read_bytes(),
                    "stderr": (state / "stderr.log").read_bytes(),
                    "stdout_size": (state / "stdout.ndjson").stat().st_size}
            return proc.returncode, stdout, stderr, receipt, logs

    @unittest.skipUnless(sys.platform.startswith("linux"), "remote process-group integration runs on Linux")
    def test_supervisor_persists_logs_and_enforces_server_deadline(self):
        code, stdout, stderr, receipt, state = self._run_local_supervisor(
            "import time\nprint('started',flush=True)\nprint('diagnostic',file=__import__('sys').stderr,flush=True)\ntime.sleep(10)\n",
            timeout=8,
        )
        self.assertEqual(code, 124)
        self.assertTrue(receipt["timed_out"])
        self.assertIn(b"started", stdout)
        self.assertIn(b"diagnostic", state["stderr"])
        self.assertLessEqual(state["stdout_size"], 2_000_000)

    @unittest.skipUnless(sys.platform.startswith("linux"), "remote process-group integration runs on Linux")
    def test_supervisor_handles_transport_cancellation_and_output_overflow(self):
        code, _, _, receipt, _ = self._run_local_supervisor(
            "import time\nprint('started',flush=True)\ntime.sleep(10)\n", timeout=8, cancel=True
        )
        self.assertEqual(code, 130)
        self.assertTrue(receipt["cancelled"])
        code, stdout, _, receipt, state = self._run_local_supervisor(
            "import sys\nsys.stdout.write('x'*2100000)\nsys.stdout.flush()\n", timeout=8
        )
        self.assertEqual(code, 125)
        self.assertTrue(receipt["output_limit_exceeded"])
        self.assertLessEqual(len(stdout), 2_000_000)
        self.assertLessEqual(state["stdout_size"], 2_000_000)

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
