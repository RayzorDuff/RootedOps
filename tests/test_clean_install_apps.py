"""Tests for clean-install application initialization, host audit, and credential isolation."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import clean_install_apps as apps
import host_recovery


class CleanInstallAppsTests(unittest.TestCase):
    def _make_fake_mp_repo(self, root: Path, *, fail_check: bool = False) -> Path:
        mp = root / "MushroomProcess"
        (mp / "scripts").mkdir(parents=True)
        (mp / "schema/pgsql/operations").mkdir(parents=True)
        (mp / "schema/pgsql/data").mkdir(parents=True)
        (mp / "schema/pgsql/001_base.sql").write_text("CREATE TABLE lots (id int);\n")
        (mp / "schema/pgsql/010_second.sql").write_text("\\ir 010_helper.inc\n")
        (mp / "schema/pgsql/010_helper.inc").write_text("-- relative include\n")
        (mp / "schema/pgsql/operations/066_shipping_provision.sql").write_text("\\ir 066_shipping_verify_roles.inc\n")
        (mp / "schema/pgsql/operations/066_shipping_verify_roles.inc").write_text("-- verify 066\n")
        (mp / "schema/pgsql/operations/066_shipping_verify_roles.sql").write_text("\\ir 066_shipping_verify_roles.inc\n")
        (mp / "schema/pgsql/operations/074_catalog_provision.sql").write_text("\\ir 074_catalog_verify_roles.inc\n")
        (mp / "schema/pgsql/operations/074_catalog_verify_roles.inc").write_text("-- verify 074\n")
        (mp / "schema/pgsql/operations/074_catalog_verify_roles.sql").write_text("\\ir 074_catalog_verify_roles.inc\n")
        (mp / "schema/pgsql/data/000_example_recipe_seed.sql").write_text("-- seed\n")
        (mp / "scripts/migration_manifest.py").write_text(
            "import sys\n"
            "if sys.argv[1] == 'check':\n"
            f"    sys.exit({1 if fail_check else 0})\n"
            "if sys.argv[1] == 'plan' and sys.argv[2] == 'rebuild':\n"
            "    print('schema/pgsql/001_base.sql')\n"
            "    print('schema/pgsql/010_second.sql')\n"
        )
        return mp

    def test_mp_init_uses_single_stdin_tar_with_includes_and_manifest_order(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            mp = self._make_fake_mp_repo(root)
            captured = {}

            def fake_run(cmd, *, input=None, capture_output=False, check=False):
                captured["cmd"] = cmd
                captured["input"] = input
                return SimpleNamespace(returncode=0, stdout=b"MP_INIT_OK tables=2\n", stderr=b"")

            res = apps.init_mushroomprocess(
                mp,
                container="mp-pg-fixture",
                provision_roles=True,
                load_example_recipe=True,
                role_passwords={"mp_catalog_operator": "local-test-pw"},
                docker_cmd=["docker"],
                runner=fake_run,
            )
            self.assertEqual(res["status"], "initialized")
            self.assertEqual(captured["cmd"][:5], ["docker", "exec", "-i", "mp-pg-fixture", "bash"])
            self.assertEqual(captured["cmd"][5], "-c")
            # Verify the shell script itself parses cleanly with bash -n.
            subprocess.run(["bash", "-n", "-c", captured["cmd"][6]], check=True)
            # Inspect the single stdin tar archive for exact order, relative includes, and companion files.
            with tarfile.open(fileobj=io.BytesIO(captured["input"]), mode="r:") as tar:
                names = set(tar.getnames())
                self.assertIn("schema/pgsql/001_base.sql", names)
                self.assertIn("schema/pgsql/010_second.sql", names)
                self.assertIn("schema/pgsql/010_helper.inc", names)
                self.assertIn("schema/pgsql/operations/066_shipping_verify_roles.inc", names)
                self.assertIn("schema/pgsql/operations/074_catalog_verify_roles.inc", names)
                self.assertIn("MANIFEST_ORDER.txt", names)
                order = tar.extractfile("MANIFEST_ORDER.txt").read().decode().splitlines()
                self.assertEqual(order, ["schema/pgsql/001_base.sql", "schema/pgsql/010_second.sql"])
                self.assertIn("ROLE_PASSWORDS.tsv", names)

    def test_mp_init_fails_closed_on_manifest_check_error(self):
        with tempfile.TemporaryDirectory() as d:
            mp = self._make_fake_mp_repo(Path(d), fail_check=True)
            with self.assertRaisesRegex(apps.CleanInstallError, "check failed"):
                apps.init_mushroomprocess(mp, container="mp-pg-fixture")

    def test_sg_init_requires_all_admin_fields_and_parses_bash(self):
        with tempfile.TemporaryDirectory() as d:
            sg = Path(d) / "SignatureGate"
            (sg / "db/seeds").mkdir(parents=True)
            (sg / "db/schema.sql").write_text("CREATE TABLE members (id int);\n")
            (sg / "db/seeds/organization_terminology.sql").write_text("-- seed\n")
            (sg / "db/bootstrap_directory_manager.sql").write_text("-- admin\n")

            with self.assertRaisesRegex(apps.CleanInstallError, "all three"):
                apps.init_signaturegate(sg, container="sg-pg", admin_email="only@example.invalid")

            captured = {}

            def fake_run(cmd, *, input=None, capture_output=False, check=False):
                captured["cmd"] = cmd
                captured["input"] = input
                return SimpleNamespace(returncode=0, stdout=b"SG_INIT_OK tables=1\n", stderr=b"")

            res = apps.init_signaturegate(
                sg,
                container="sg-pg",
                admin_email="admin@example.invalid",
                admin_first_name="Test",
                admin_last_name="Admin",
                docker_cmd=["docker"],
                runner=fake_run,
            )
            self.assertTrue(res["directory_manager_bootstrapped"])
            subprocess.run(["bash", "-n", "-c", captured["cmd"][6]], check=True)
            with tarfile.open(fileobj=io.BytesIO(captured["input"]), mode="r:") as tar:
                self.assertIn("BOOTSTRAP_ADMIN.tsv", tar.getnames())

    def test_audit_host_detects_linked_worktrees_unpushed_commits_and_bundles(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            home = root / "home"
            user_home = home / "devuser"
            user_home.mkdir(parents=True)
            remote = root / "origin.git"
            subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)

            repo = user_home / "MainRepo"
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.invalid"], check=True)
            (repo / "a.txt").write_text("hello\n")
            subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)
            subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(remote)], check=True)
            subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "HEAD"], check=True)

            # Create a linked worktree (.git file!) with an unpushed commit.
            wt = user_home / "LinkedWorktree"
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "topic-wt", str(wt)], check=True)
            (wt / "unpushed.txt").write_text("local-only\n")
            subprocess.run(["git", "-C", str(wt), "add", "unpushed.txt"], check=True)
            subprocess.run(["git", "-C", str(wt), "commit", "-qm", "unpushed"], check=True)

            # Also create an unrelated clean repository that has everything pushed.
            clean_repo = user_home / "CleanRepo"
            subprocess.run(["git", "clone", "-q", str(remote), str(clean_repo)], check=True)

            # Create a git bundle in tmp.
            tmp_dir = root / "tmp"
            tmp_dir.mkdir()
            bundle_path = tmp_dir / "saved.bundle"
            subprocess.run(["git", "-C", str(wt), "bundle", "create", str(bundle_path), "HEAD"], check=True, capture_output=True)

            report = apps.audit_host_checkouts(home_root=home, bundle_dirs=[tmp_dir, home])
            self.assertTrue(report["ok"])
            by_path = {c["path"]: c for c in report["checkouts"]}
            self.assertEqual(by_path[str(clean_repo)]["kind"], "repository")
            self.assertFalse(by_path[str(clean_repo)]["needs_preservation"])
            self.assertEqual(by_path[str(repo)]["kind"], "repository")
            # Shared object store with unpushed linked-worktree branch flags needs_preservation.
            self.assertTrue(by_path[str(repo)]["needs_preservation"])
            self.assertEqual(by_path[str(wt)]["kind"], "linked_worktree")
            self.assertTrue(by_path[str(wt)]["needs_preservation"])
            self.assertEqual(by_path[str(wt)]["unpushed_head_commits"], 1)
            self.assertEqual(len(report["bundles"]), 1)
            self.assertEqual(report["bundles"][0]["path"], str(bundle_path))

    def test_audit_host_fails_closed_on_corrupt_git_dir(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "home"
            broken = home / "devuser/BrokenRepo"
            (broken / ".git").mkdir(parents=True)
            report = apps.audit_host_checkouts(home_root=home, bundle_dirs=[])
            self.assertFalse(report["ok"])
            self.assertEqual(report["errors"], 1)
            self.assertEqual(report["checkouts"][0]["status"], "error")
            self.assertTrue(report["checkouts"][0]["needs_preservation"])

    def test_audit_credentials_passes_on_fresh_prepared_test3_without_leaking_secrets(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            deploy = root / "test3"
            rallly = root / "rallly"
            rallly.mkdir()
            (rallly / "docker-compose.yml").write_text(yaml.safe_dump({
                "services": {"web": {"image": "lukevella/rallly:fixture", "ports": ["3000:3000"]}},
                "volumes": {"acme-data": None},
            }))
            with patch.object(host_recovery, "upstream"), \
                 patch.object(host_recovery.subprocess, "check_output", return_value="0" * 40 + "\n"):
                host_recovery.prepare(deploy, rallly_path=rallly, hostname_suffix="-test3", link_env=False)
            report = apps.audit_credentials(deploy)
            self.assertTrue(report["ok"], report["problems"])
            env = apps.read_dotenv(deploy / ".env")
            self.assertNotIn(env["ERPNEXT_ADMIN_PASSWORD"], json.dumps(report))


if __name__ == "__main__":
    unittest.main()
