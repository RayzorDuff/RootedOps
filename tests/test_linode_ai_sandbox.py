"""Regression tests for idempotent, conflict-safe Linode AI sandbox provisioning."""
import importlib.util
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("linode_ai_sandbox", ROOT / "scripts/linode_ai_sandbox.py")
sandbox = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sandbox)


class LinodeAiSandboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "etc").mkdir()
        (self.root / "etc/os-release").write_text('ID=ubuntu\nVERSION_ID="24.04"\n')
        (self.root / "usr/share/apparmor/extra-profiles").mkdir(parents=True)
        self.profile = b"profile bwrap /usr/bin/bwrap { userns, }\nprofile unpriv_bwrap { userns, }\n"
        (self.root / str(sandbox.SOURCE).lstrip("/")).write_bytes(self.profile)
        (self.root / "etc/apparmor.d").mkdir()
        self.loaded = False
        self.calls = []
        self.profiles_path = self.root / "sys/kernel/security/apparmor/profiles"
        self.profiles_path.parent.mkdir(parents=True)
        self.profiles_path.write_text("")

    def runner(self, argv, *, capture=True):
        self.calls.append(argv)
        if argv[:3] == ["sysctl", "-n", sandbox.SYSCTL]:
            return subprocess.CompletedProcess(argv, 0, "1\n", "")
        if argv[0] == "apparmor_parser":
            self.loaded = True
            self.profiles_path.write_text("bwrap (enforce)\nunpriv_bwrap (enforce)\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[0] == "dpkg-query":
            return subprocess.CompletedProcess(argv, 0, "1.2.3\n", "")
        if argv[0] == "id":
            return subprocess.CompletedProcess(argv, 0, "1001\n", "")
        if argv[0] == "runuser":
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def reconcile(self):
        original = sandbox._ownership_mode
        def ownership(path):
            if path == self.root / str(sandbox.DEST).lstrip("/"):
                return (0, 0, 0o644)
            return original(path)
        with patch.object(sandbox.os, "geteuid", return_value=0), patch.object(sandbox.os, "chown"), \
             patch.object(sandbox, "_ownership_mode", side_effect=ownership):
            return sandbox.reconcile(root=self.root, runner=self.runner)

    def test_fresh_reconcile_installs_and_qualifies_three_accounts(self):
        receipt = self.reconcile()
        destination = self.root / str(sandbox.DEST).lstrip("/")
        self.assertEqual(destination.read_bytes(), self.profile)
        self.assertEqual(destination.stat().st_mode & 0o777, 0o644)
        self.assertEqual(receipt["loaded_profiles"], ["bwrap", "unpriv_bwrap"])
        self.assertEqual(set(receipt["account_probes"]), set(sandbox.ACCOUNTS))
        self.assertTrue(all(x["passed"] for x in receipt["account_probes"].values()))
        self.assertEqual(receipt["kernel.apparmor_restrict_unprivileged_userns"], "1")
        self.assertEqual(receipt["packages"], {"bubblewrap": "1.2.3", "apparmor-profiles": "1.2.3"})
        self.assertEqual((self.root / str(sandbox.RECEIPT).lstrip("/")).stat().st_mode & 0o777, 0o600)

    def test_second_reconciliation_is_idempotent_and_does_not_reload_profiles(self):
        first = self.reconcile()
        parser_calls_before = sum(call[0] == "apparmor_parser" for call in self.calls)
        second = self.reconcile()
        parser_calls_after = sum(call[0] == "apparmor_parser" for call in self.calls)
        self.assertTrue(first["profile"]["installed_this_run"])
        self.assertFalse(second["profile"]["installed_this_run"])
        self.assertEqual(parser_calls_before, 1)
        self.assertEqual(parser_calls_after, 1)

    def test_conflicting_operator_profile_is_detected(self):
        conflict = self.root / "etc/apparmor.d/zz-local-bwrap"
        conflict.write_text("profile bwrap /usr/bin/bwrap { userns, }\n")
        with patch.object(sandbox.os, "geteuid", return_value=0):
            with self.assertRaisesRegex(sandbox.QualificationError, "Conflicting operator"):
                sandbox.reconcile(root=self.root, runner=self.runner)
        self.assertEqual(conflict.read_text(), "profile bwrap /usr/bin/bwrap { userns, }\n")

    def test_existing_operator_profile_is_never_overwritten(self):
        dest = self.root / str(sandbox.DEST).lstrip("/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        modified = self.profile + b"# operator change\n"
        dest.write_bytes(modified)
        with patch.object(sandbox.os, "geteuid", return_value=0), patch.object(sandbox.os, "chown"):
            with self.assertRaisesRegex(sandbox.QualificationError, "preserving operator changes"):
                sandbox.reconcile(root=self.root, runner=self.runner)
        self.assertEqual(dest.read_bytes(), modified)

    def test_loaded_profile_without_managed_file_is_not_claimed_or_replaced(self):
        self.profiles_path.write_text("bwrap (enforce)\nunpriv_bwrap (enforce)\n")
        with patch.object(sandbox.os, "geteuid", return_value=0):
            with self.assertRaisesRegex(sandbox.QualificationError, "already loaded without the managed distro file"):
                sandbox.reconcile(root=self.root, runner=self.runner)
        self.assertFalse((self.root / str(sandbox.DEST).lstrip("/")).exists())
        self.assertFalse(any(call[0] == "apparmor_parser" for call in self.calls))

    def test_global_restriction_must_stay_enabled(self):
        def disabled(argv, *, capture=True):
            if argv[:3] == ["sysctl", "-n", sandbox.SYSCTL]:
                return subprocess.CompletedProcess(argv, 0, "0\n", "")
            return self.runner(argv, capture=capture)
        with patch.object(sandbox.os, "geteuid", return_value=0):
            with self.assertRaisesRegex(sandbox.QualificationError, "must remain enabled"):
                sandbox.reconcile(root=self.root, runner=disabled)
        self.assertFalse((self.root / str(sandbox.DEST).lstrip("/")).exists())

    def test_canonical_bootstrap_invokes_reconciliation_after_agent_accounts(self):
        text = (ROOT / "linode_bootstrap.sh").read_text()
        self.assertLess(text.index('install-linode-ai-agents.sh'), text.index('linode_ai_sandbox.py'))


if __name__ == "__main__":
    unittest.main()
