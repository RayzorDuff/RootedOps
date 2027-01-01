import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ai_antigravity_config", ROOT / "scripts" / "ai_antigravity_config.py")
ag = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ag)


class AntigravityConfigTests(unittest.TestCase):
    def test_merge_preserves_existing_settings_and_applies_auto_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            existing = {
                "gcp": {"project": "keep-me", "location": "us-central1"},
                "trustedWorkspaces": ["/existing/repo"],
                "permissions": {"allow": ["command(custom-tool)"]},
            }
            merged, report = ag.merge_settings(
                existing, home=home, trusted_roots=["/extra/root"], auto_mode_available=True
            )
            self.assertEqual(merged["gcp"], {"project": "keep-me", "location": "us-central1"})
            self.assertEqual(merged["agentMode"], "auto")
            self.assertTrue(merged["enableTerminalSandbox"])
            self.assertIn("command(custom-tool)", merged["permissions"]["allow"])
            self.assertIn("command(git status)", merged["permissions"]["allow"])
            self.assertIn("command(git push)", merged["permissions"]["ask"])
            self.assertIn("command(sudo)", merged["permissions"]["deny"])
            self.assertIn("command(rm -rf)", merged["permissions"]["deny"])
            self.assertIn("/existing/repo", merged["trustedWorkspaces"])
            self.assertIn(str((home / "omnigent-workspaces").resolve(strict=False)), merged["trustedWorkspaces"])
            self.assertIn(str(Path("/extra/root").resolve(strict=False)), merged["trustedWorkspaces"])
            self.assertEqual(report["mode_status"], "applied")

    def test_idempotent_second_merge_adds_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            first, _ = ag.merge_settings(None, home=home, auto_mode_available=True)
            second, report = ag.merge_settings(first, home=home, auto_mode_available=True)
            self.assertEqual(first, second)
            self.assertEqual(report["added_allow"], [])
            self.assertEqual(report["added_ask"], [])
            self.assertEqual(report["added_deny"], [])
            self.assertEqual(report["added_trusted_workspaces"], [])

    def test_unavailable_sandbox_reports_explicitly_without_claiming_auto(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            merged, report = ag.merge_settings(
                {"agentMode": "accept-edits"}, home=home, auto_mode_available=False, requested_mode="auto"
            )
            self.assertEqual(report["mode_status"], "unavailable_kept_existing")
            self.assertEqual(merged["agentMode"], "accept-edits")
            self.assertTrue(merged["enableTerminalSandbox"])

        agy_info = {"installed": True, "auto_mode_version_ok": True}
        sandbox_blocked = {"sandbox_available": False}
        status = ag.evaluate_auto_mode_availability(agy_info, sandbox_blocked)
        self.assertFalse(status["auto_mode_available"])
        self.assertIn("terminal_sandbox_unavailable_or_userns_blocked", status["reasons"])

    def test_rejects_turbo_bypass_and_blanket_allow_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ag.AntigravityConfigError):
                ag.merge_settings(None, home=Path(tmp), requested_mode="turbo")
        errs = ag.validate_settings({"agentMode": "turbo", "permissions": {"allow": ["command(*)"]}})
        self.assertTrue(any("forbidden agentMode" in e for e in errs))
        self.assertTrue(any("blanket allow rule" in e for e in errs))

    def test_atomic_write_backup_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sp = ag.settings_path_for(home)
            original = {"trustedWorkspaces": ["/initial"]}
            ag.atomic_write_settings(sp, original, backup=False)
            self.assertEqual(oct(stat.S_IMODE(sp.stat().st_mode)), "0o600")
            merged, _ = ag.merge_settings(original, home=home, auto_mode_available=True)
            written = ag.atomic_write_settings(sp, merged, backup=True)
            self.assertIsNotNone(written["backup_path"])
            ag.rollback_settings(sp, Path(written["backup_path"]))
            self.assertEqual(json.loads(sp.read_text()), original)

    def test_detects_omnigent_session_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sess = home / ".omnigent" / "antigravity-native" / "abc123" / "agy-home" / ".gemini" / "antigravity-cli"
            sess.mkdir(parents=True)
            (sess / "settings.json").write_text(json.dumps({
                "agentMode": "accept-edits",
                "permissions": {"allow": ["mcp(omnigent/*)", "command(git log)"]},
            }))
            drift = ag.inspect_omnigent_session_drift(home, {"agentMode": "auto", "permissions": {"allow": ["mcp(omnigent/*)"]}})
            self.assertEqual(drift["session_count"], 1)
            self.assertEqual(drift["drifted_count"], 1)
            self.assertEqual(drift["sessions"][0]["session_only_allow_rules"], ["command(git log)"])

    def test_probe_sandbox_handles_denied_unshare(self):
        def denied_runner(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 1, "", "unshare: unshare failed: Operation not permitted")

        info = ag.probe_sandbox_environment(runner=denied_runner)
        self.assertFalse(info["unprivileged_userns_usable"])
        self.assertFalse(info["sandbox_available"])


if __name__ == "__main__":
    unittest.main()


class AntigravityLaunchGuardTests(unittest.TestCase):
    """Unsafe detached Antigravity launches are refused, attended ones still run."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.bin = self.home / ".local" / "bin"
        self.bin.mkdir(parents=True)
        self.real = self.bin / "agy"
        self.log = self.home / "agy.log"
        self.real.write_text(f'#!/bin/sh\necho "$@" >> {self.log}\nexit 0\n')
        self.real.chmod(0o755)
        unit = self.home / ".config" / "systemd" / "user" / "omnigent-host.service"
        unit.parent.mkdir(parents=True)
        unit.write_text('[Service]\nEnvironment="HOME=%s"\nEnvironment="PATH=%s:/usr/bin:/bin"\n'
                        'ExecStart=/bin/true\n' % (self.home, self.bin))

    def tearDown(self):
        self.tmp.cleanup()

    def run_guarded(self, *args):
        import subprocess
        paths = ag.guard_paths(self.home)
        return subprocess.run([str(paths["wrapper"]), *args], capture_output=True, text=True, timeout=10)

    def test_dry_run_writes_nothing(self):
        out = ag.install_launch_guard(self.home, dry_run=True)
        self.assertEqual(out["changed"], ["wrapper", "dropin"])
        self.assertFalse(ag.guard_paths(self.home)["wrapper"].exists())

    def test_wrapper_refuses_skip_permissions_and_passes_safe_launches(self):
        ag.install_launch_guard(self.home, dry_run=False)
        refused = self.run_guarded("--model", "gemini-4-hydrogen-high", "--dangerously-skip-permissions")
        self.assertEqual(refused.returncode, ag.GUARD_REFUSAL_EXIT)
        self.assertIn("refusing", refused.stderr)
        self.assertEqual(self.run_guarded("--dangerously-skip-permissions=true").returncode, ag.GUARD_REFUSAL_EXIT)
        self.assertFalse(self.log.exists())  # the real agy never started
        ok = self.run_guarded("--model", "gemini-4-hydrogen-high", "--gemini_dir", "/tmp/x y")
        self.assertEqual(ok.returncode, 0)
        self.assertEqual(self.log.read_text().strip(), "--model gemini-4-hydrogen-high --gemini_dir /tmp/x y")

    def test_dropin_puts_guard_first_and_install_is_idempotent(self):
        ag.install_launch_guard(self.home, dry_run=False)
        paths = ag.guard_paths(self.home)
        dropin = paths["dropin"].read_text()
        self.assertIn(f'Environment="PATH={paths["guard_dir"]}:{self.bin}:/usr/bin:/bin"', dropin)
        self.assertEqual(oct(paths["wrapper"].stat().st_mode & 0o777), "0o700")
        self.assertEqual(ag.install_launch_guard(self.home, dry_run=False)["changed"], [])
        # The guard never wraps itself: the real binary is still resolved.
        self.assertEqual(ag.plan_launch_guard(self.home)["real_agy"], str(self.real.resolve()))

    def test_refuses_unmanaged_files_and_removes_only_its_own(self):
        paths = ag.guard_paths(self.home)
        paths["wrapper"].parent.mkdir(parents=True)
        paths["wrapper"].write_text("#!/bin/sh\nexec something\n")
        with self.assertRaises(ag.AntigravityConfigError):
            ag.install_launch_guard(self.home, dry_run=False)
        paths["wrapper"].unlink()
        ag.install_launch_guard(self.home, dry_run=False)
        out = ag.remove_launch_guard(self.home, dry_run=False)
        self.assertEqual(out["refused"], [])
        self.assertFalse(paths["wrapper"].exists() or paths["dropin"].exists())
        self.assertTrue(self.real.exists())

    def test_status_requires_the_running_runner_to_be_guarded(self):
        self.assertEqual(ag.launch_guard_status(self.home)["state"], "absent")
        ag.install_launch_guard(self.home, dry_run=False)
        out = ag.launch_guard_status(self.home, runner_pid=os.getpid())  # this process: not guarded
        self.assertEqual(out["state"], "installed_not_active")
        self.assertEqual(out["detached_antigravity_launch"], "release_blocker")
