"""Offline Git/SSH configuration acceptance; no network access or host changes."""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "omnigent_github_access.py"
SPEC = importlib.util.spec_from_file_location("github_access", SCRIPT)
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


@unittest.skipUnless(all(shutil.which(tool) for tool in ("git", "ssh", "ssh-keygen")),
                     "requires local Git and OpenSSH")
class AccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.a = mod.Access("RayzorDuff/BookWorks", "ai-rooted", self.home, normal_ssh=False)
        self.a.ssh.mkdir(mode=0o700)

    def git(self, *args):
        return self.a.run("git", "config", "--global", *args).stdout

    def test_repeatable_and_preserves_existing(self):
        original = b"# Existing MailFlow\nHost github-mailflow\n    HostName github.com\n    User git\n    IdentityFile ~/.ssh/id_ed25519_mailflow\n    IdentitiesOnly yes\n"
        self.a.config.write_bytes(original)
        self.git("--add", "url.git@github-mailflow:RayzorDuff/mailflow.git.insteadOf",
                 "git@github.com:RayzorDuff/mailflow.git")
        public = self.a.prepare()
        config = self.a.config.read_bytes()
        key = self.a.key.read_bytes()
        self.assertTrue(public.startswith("ssh-ed25519 "))
        self.assertIn(original, config)
        self.assertEqual(self.a.config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.a.key.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.a.public_key(), public)
        self.assertEqual(self.a.prepare(), public)
        self.assertEqual(self.a.key.read_bytes(), key)
        self.assertEqual(self.a.config.read_bytes(), config)
        self.assertEqual(self.a.global_values(), list(self.a.urls))
        self.a.verify_routes()
        self.assertEqual(self.git("--get-all", "url.git@github-mailflow:RayzorDuff/mailflow.git.insteadOf").strip(),
                         "git@github.com:RayzorDuff/mailflow.git")
        self.assertEqual(self.a.settings_url, "https://github.com/RayzorDuff/BookWorks/settings/keys")

    def test_second_repository_retains_first(self):
        p1 = self.a.prepare()
        other = mod.Access("RayzorDuff/SignatureGate", "ai-rooted", self.home, normal_ssh=False)
        p2 = other.prepare()
        self.assertNotEqual(p1, p2)
        self.assertNotEqual(self.a.alias, other.alias)
        self.assertEqual(self.a.prepare(), p1)
        self.a.verify_routes()
        other.verify_routes()

    def test_worker_key_is_unique_per_home(self):
        public = self.a.prepare()
        with tempfile.TemporaryDirectory() as second:
            other = mod.Access(self.a.repository, "ai-dank", Path(second), normal_ssh=False)
            public2 = other.prepare()
            self.assertNotEqual(public.split()[1], public2.split()[1])
            self.assertNotEqual(self.a.title, other.title)

    def test_owner_and_separator_collision(self):
        other = mod.Access("Other/BookWorks", "ai-rooted", self.home, normal_ssh=False)
        self.assertNotEqual(self.a.key, other.key)
        one = mod.Access("a-b/c", "ai-rooted", self.home, normal_ssh=False)
        two = mod.Access("a/b-c", "ai-rooted", self.home, normal_ssh=False)
        self.assertNotEqual(one.alias, two.alias)

    def test_empty_rewrite_refused_before_key_or_config(self):
        self.git("--add", "url.git@github-mailflow:RayzorDuff/mailflow.git.insteadOf", "")
        with self.assertRaisesRegex(mod.AccessError, "Empty Git URL rewrite"):
            self.a.prepare()
        self.assertFalse(self.a.key.exists())
        self.assertFalse(self.a.config.exists())

    def test_conflicting_exact_route_refused(self):
        self.git("--add", "url.git@github-other:RayzorDuff/BookWorks.git.insteadOf", self.a.urls[1])
        with self.assertRaisesRegex(mod.AccessError, "exact Git repository URL rewrite"):
            self.a.prepare()
        self.assertFalse(self.a.key.exists())

    def test_push_rewrite_refused(self):
        self.git("--add", "url.git@other:RayzorDuff/.pushInsteadOf", "https://github.com/RayzorDuff/")
        with self.assertRaisesRegex(mod.AccessError, "pushInsteadOf"):
            self.a.prepare()

    def test_wildcard_identity_conflict_no_key_or_config_change(self):
        original = b"Host *\n    IdentityFile ~/.ssh/id_ed25519_default\n"
        self.a.config.write_bytes(original)
        with self.assertRaisesRegex(mod.AccessError, "Conflicting effective SSH identities"):
            self.a.prepare()
        self.assertEqual(self.a.config.read_bytes(), original)
        self.assertFalse(self.a.key.exists())

    def test_alias_conflict_no_key_or_config_change(self):
        original = f"Host {self.a.alias}\n    HostName example.org\n".encode()
        self.a.config.write_bytes(original)
        with self.assertRaisesRegex(mod.AccessError, "SSH alias conflicts"):
            self.a.prepare()
        self.assertEqual(self.a.config.read_bytes(), original)
        self.assertFalse(self.a.key.exists())

    def test_incomplete_key_not_overwritten(self):
        self.a.key.write_bytes(b"existing")
        self.a.key.chmod(0o600)
        with self.assertRaisesRegex(mod.AccessError, "Incomplete key pair"):
            self.a.prepare()
        self.assertEqual(self.a.key.read_bytes(), b"existing")
        self.assertFalse(self.a.config.exists())

    def test_wrong_public_key_refused(self):
        self.a.prepare()
        other = mod.Access("RayzorDuff/Other", "ai-rooted", self.home, normal_ssh=False)
        other.prepare()
        self.a.pub.write_bytes(other.pub.read_bytes())
        with self.assertRaisesRegex(mod.AccessError, "does not match"):
            self.a.prepare()

    def test_symlink_config_refused(self):
        target = self.home / "config-target"
        target.write_text("preserve")
        self.a.config.symlink_to(target)
        with self.assertRaisesRegex(mod.AccessError, "Unsafe or non-owned"):
            self.a.prepare()
        self.assertEqual(target.read_text(), "preserve")
        self.assertFalse(self.a.key.exists())

    def test_rollback_only_added_routes(self):
        original = b"# preserve\n"
        self.a.config.write_bytes(original)
        self.git("--add", self.a.setting, self.a.urls[0])
        with patch.object(self.a, "verify_routes", side_effect=mod.AccessError("test failure")):
            with self.assertRaisesRegex(mod.AccessError, "test failure"):
                self.a.prepare()
        self.assertEqual(self.a.config.read_bytes(), original)
        self.assertEqual(self.a.global_values(), [self.a.urls[0]])
        self.assertTrue(self.a.key.exists())  # retained for retry, never regenerated
        self.a.prepare()
        self.assertEqual(self.a.global_values(), list(self.a.urls))

    def test_verify_dry_run_uses_owned_temp_checkout_and_no_real_push(self):
        self.a.prepare()
        real_run = self.a.run
        calls = []
        def simulated(*args, **kwargs):
            if kwargs.get("network"):
                calls.append(args)
                return subprocess.CompletedProcess(args, 0, "", "")
            return real_run(*args, **kwargs)
        with patch.object(self.a, "run", side_effect=simulated), patch("builtins.print"):
            self.a.verify(push_dry_run=True)
        self.assertEqual(len(calls), 5)
        self.assertTrue(all(c[1] == "ls-remote" for c in calls[:3]))
        self.assertIn("clone", calls[3])
        self.assertIn("--dry-run", calls[4])
        self.assertEqual(calls[3][-1], calls[4][2])
        self.assertFalse(Path(calls[4][2]).exists())

    def test_invalid_repository(self):
        for raw in ("https://github.com/owner/repo", "a/../b", "a/repo.git", "a/name with spaces"):
            with self.subTest(raw=raw), self.assertRaises(mod.AccessError):
                mod.repository_name(raw)


if __name__ == "__main__":
    unittest.main()
