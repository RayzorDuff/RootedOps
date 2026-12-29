"""Tests for clean-install application initialization, DB classification, WP/Woo, preservation, and isolation."""
import hashlib
import io
import json
import os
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
        (mp / "schema/pgsql/001_base.sql").write_text("CREATE TABLE lots (id int);\nCREATE TABLE products (id int);\n")
        (mp / "schema/pgsql/010_second.sql").write_text("CREATE TABLE mp_catalog_requests (id int);\n\\ir 010_helper.inc\n")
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

    def _make_fake_sg_repo(self, root: Path) -> Path:
        sg = root / "SignatureGate"
        (sg / "db/seeds").mkdir(parents=True)
        (sg / "db/schema.sql").write_text(
            "CREATE TABLE members (id int);\n"
            "CREATE TABLE audit_log (id int);\n"
            "CREATE TABLE organization_terminology (id int);\n"
        )
        (sg / "db/seeds/organization_terminology.sql").write_text("-- seed\n")
        (sg / "db/bootstrap_directory_manager.sql").write_text("-- admin\n")
        return sg

    def test_mp_init_uses_single_stdin_tar_and_keeps_role_passwords_out_of_argv_and_errors(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            mp = self._make_fake_mp_repo(root)
            captured = {}

            def fake_run(cmd, *, input=None, capture_output=False, check=False):
                captured["cmd"] = cmd
                captured["input"] = input
                return SimpleNamespace(returncode=0, stdout=b"MP_INIT_OK tables=3\n", stderr=b"")

            secret_pw = "super-secret-local-pw-98765"
            res = apps.init_mushroomprocess(
                mp,
                container="mp-pg-fixture",
                provision_roles=True,
                load_example_recipe=True,
                role_passwords={"mp_catalog_operator": secret_pw},
                docker_cmd=["docker"],
                runner=fake_run,
            )
            self.assertEqual(res["status"], "initialized")
            self.assertEqual(captured["cmd"][:5], ["docker", "exec", "-i", "mp-pg-fixture", "bash"])
            self.assertEqual(captured["cmd"][5], "-c")
            # Role password must NEVER appear in command argv or container shell script (-v role_pw=...).
            self.assertNotIn(secret_pw, " ".join(captured["cmd"]))
            self.assertNotIn("role_pw=", captured["cmd"][6])
            subprocess.run(["bash", "-n", "-c", captured["cmd"][6]], check=True)
            with tarfile.open(fileobj=io.BytesIO(captured["input"]), mode="r:") as tar:
                names = set(tar.getnames())
                self.assertIn("schema/pgsql/001_base.sql", names)
                self.assertIn("schema/pgsql/010_second.sql", names)
                self.assertIn("schema/pgsql/010_helper.inc", names)
                self.assertIn("schema/pgsql/operations/066_shipping_verify_roles.inc", names)
                self.assertIn("schema/pgsql/operations/074_catalog_verify_roles.inc", names)
                self.assertIn("MANIFEST_ORDER.txt", names)
                self.assertIn("ROLE_PASSWORDS.sql", names)
                self.assertNotIn("ROLE_PASSWORDS.tsv", names)
                pw_info = tar.getmember("ROLE_PASSWORDS.sql")
                self.assertEqual(pw_info.mode & 0o777, 0o600)
                pw_sql = tar.extractfile("ROLE_PASSWORDS.sql").read().decode()
                self.assertIn('ALTER ROLE "mp_catalog_operator" LOGIN PASSWORD', pw_sql)

            # Error output must redact any role password that might echo back.
            def fail_run(cmd, *, input=None, capture_output=False, check=False):
                return SimpleNamespace(returncode=1, stdout=b"", stderr=f"failed near {secret_pw}".encode())

            with self.assertRaises(apps.CleanInstallError) as cm:
                apps.init_mushroomprocess(
                    mp,
                    container="mp-pg-fixture",
                    provision_roles=True,
                    role_passwords={"mp_catalog_operator": secret_pw},
                    docker_cmd=["docker"],
                    runner=fail_run,
                )
            self.assertNotIn(secret_pw, str(cm.exception))
            self.assertIn("[REDACTED]", str(cm.exception))

    def test_db_state_classification_distinguishes_all_four_states_for_mp_and_sg(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            mp = self._make_fake_mp_repo(root)
            sg = self._make_fake_sg_repo(root)

            def make_runner(tables, roles=(), verify_ok="true", sg_seed="1"):
                out = (
                    "DB_NAME=testdb\n"
                    f"VERIFY_ROLES_OK={verify_ok}\n"
                    f"SG_SEED_COUNT={sg_seed}\n"
                    "TABLES_BEGIN\n" + "\n".join(tables) + "\nTABLES_END\n"
                    "ROLES_BEGIN\n" + "\n".join(roles) + "\nROLES_END\n"
                ).encode()
                return lambda cmd, **kw: SimpleNamespace(returncode=0, stdout=out, stderr=b"")

            # 1. Empty MP DB
            self.assertEqual(
                apps.inspect_mp_db(mp, container="mp", docker_cmd=["docker"], runner=make_runner([]))["state"],
                "empty",
            )
            # 2. Fully initialized MP DB with all tables & verified restricted roles
            self.assertEqual(
                apps.inspect_mp_db(
                    mp,
                    container="mp",
                    docker_cmd=["docker"],
                    runner=make_runner(
                        ["lots", "products", "mp_catalog_requests"],
                        roles=apps.MP_RESTRICTED_ROLES,
                        verify_ok="true",
                    ),
                )["state"],
                "initialized",
            )
            # 3. Needs forward migration (base tables present, newer table missing)
            self.assertEqual(
                apps.inspect_mp_db(
                    mp,
                    container="mp",
                    docker_cmd=["docker"],
                    runner=make_runner(["lots", "products"], roles=(), verify_ok="false"),
                )["state"],
                "needs_forward_migration",
            )
            # 4. Partial / unknown DB (single table present, core base table missing -> NOT initialized!)
            self.assertEqual(
                apps.inspect_mp_db(
                    mp,
                    container="mp",
                    docker_cmd=["docker"],
                    runner=make_runner(["lots"]),
                )["state"],
                "partial_or_unknown",
            )

            # SignatureGate 4 states:
            self.assertEqual(apps.inspect_sg_db(sg, container="sg", docker_cmd=["docker"], runner=make_runner([]))["state"], "empty")
            self.assertEqual(
                apps.inspect_sg_db(sg, container="sg", docker_cmd=["docker"], runner=make_runner(["members", "audit_log", "organization_terminology"], sg_seed="3"))["state"],
                "initialized",
            )
            self.assertEqual(
                apps.inspect_sg_db(sg, container="sg", docker_cmd=["docker"], runner=make_runner(["members", "audit_log"], sg_seed="-1"))["state"],
                "needs_forward_migration",
            )
            self.assertEqual(
                apps.inspect_sg_db(sg, container="sg", docker_cmd=["docker"], runner=make_runner(["members"]))["state"],
                "partial_or_unknown",
            )

    def test_mp_current_base_still_recognizes_an_older_database_as_needing_migration(self):
        with tempfile.TemporaryDirectory() as temporary:
            mp = Path(temporary).resolve()
            old = mp / "schema/pgsql/history/bootstrap/001_tables.sql"
            base = mp / "schema/pgsql/base/001_schema.sql"
            for path, tables in ((old, ["lots"]), (base, ["lots", "shipments"])):
                path.parent.mkdir(parents=True)
                path.write_text("".join(f"CREATE TABLE public.{name} (id int);\n" for name in tables))
            (mp / "schema/pgsql/operations").mkdir()
            inspected = SimpleNamespace(returncode=0, stderr="", stdout="TABLES_BEGIN\nlots\nTABLES_END\n")
            with patch.object(apps, "resolve_mp_rebuild_plan", return_value=[base]):
                info = apps.inspect_mp_db(mp, container="fixture", require_roles=False,
                                          docker_cmd=["docker"], runner=lambda *a, **k: inspected)
            self.assertEqual(info["state"], "needs_forward_migration")
            self.assertEqual(info["missing_expected_tables"], ["shipments"])

    def test_mp_init_fails_closed_on_manifest_check_error(self):
        with tempfile.TemporaryDirectory() as d:
            mp = self._make_fake_mp_repo(Path(d), fail_check=True)
            with self.assertRaisesRegex(apps.CleanInstallError, "check failed"):
                apps.init_mushroomprocess(mp, container="mp-pg-fixture")

    def test_sg_init_requires_all_admin_fields_and_parses_bash(self):
        with tempfile.TemporaryDirectory() as d:
            sg = self._make_fake_sg_repo(Path(d))

            with self.assertRaisesRegex(apps.CleanInstallError, "all three"):
                apps.init_signaturegate(sg, container="sg-pg", admin_email="only@example.invalid")

            captured = {}

            def fake_run(cmd, *, input=None, capture_output=False, check=False):
                captured["cmd"] = cmd
                captured["input"] = input
                return SimpleNamespace(returncode=0, stdout=b"SG_INIT_OK tables=3\n", stderr=b"")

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

    def test_wp_init_mounts_verified_woo_zip_readonly_into_cli_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            dep = root / "deploy"
            dep.mkdir(mode=0o700)
            (dep / "receipt.json").write_text(json.dumps({
                "hostname_suffix": "-test3",
                "hosts": {
                    "dank-wordpress": "shop-test3.dankmushrooms.net",
                    "rootedpsyche-wordpress": "www-test3.rootedpsyche.org",
                },
            }))
            (dep / ".env").write_text(
                "DANK_WP_CUSTOMER_WEBHOOK_ENABLED=0\n"
                "DANK_MP_WOO_ENABLED=0\n"
                "DANK_MP_CASH_ENABLED=0\n"
                "ROOTEDPSYCHE_WP_DB_PASSWORD=rp-secret-pw\n"
            )
            woo_zip = root / "woocommerce.9.8.5.zip"
            woo_zip.write_bytes(b"PK\x03\x04synthetic-woo-zip")
            good_sha = hashlib.sha256(woo_zip.read_bytes()).hexdigest()

            # Wrong expected digest must fail closed BEFORE calling Docker.
            called = []
            with self.assertRaisesRegex(apps.CleanInstallError, "SHA-256 mismatch"):
                apps.init_wordpress_woo(
                    dep,
                    woo_zip=woo_zip,
                    woo_sha256="0" * 64,
                    docker_cmd=["docker"],
                    runner=lambda *a, **kw: called.append(a),
                )
            self.assertEqual(called, [])

            state = {"dank_core": False, "woo": False, "rp_core": False}
            seen_cmds = []

            def fake_run(cmd, *, input=None, capture_output=False, check=False):
                seen_cmds.append(cmd)
                joined = " ".join(cmd)
                if "ps -q dank-wordpress" in joined:
                    return SimpleNamespace(returncode=0, stdout=b"dankcid123\n", stderr=b"")
                if "ps -q rootedpsyche-wordpress" in joined:
                    return SimpleNamespace(returncode=0, stdout=b"rpcid456\n", stderr=b"")
                if "dank-wordpress-mu-preflight.sh" in joined:
                    return SimpleNamespace(returncode=0, stdout=b"MU_OK\n", stderr=b"")
                if "dank-wordpress-cli core is-installed" in joined:
                    return SimpleNamespace(returncode=0 if state["dank_core"] else 1, stdout=b"", stderr=b"")
                if "dank-wordpress-cli core install" in joined:
                    state["dank_core"] = True
                    return SimpleNamespace(returncode=0, stdout=b"Success\n", stderr=b"")
                if "plugin is-active woocommerce" in joined:
                    return SimpleNamespace(returncode=0 if state["woo"] else 1, stdout=b"", stderr=b"")
                if "plugin install /run/rootedops-artifacts/woocommerce.zip" in joined:
                    # Assert the host ZIP was mounted read-only directly into the ephemeral CLI container!
                    self.assertIn(f"{woo_zip.resolve()}:/run/rootedops-artifacts/woocommerce.zip:ro", cmd)
                    state["woo"] = True
                    return SimpleNamespace(returncode=0, stdout=b"Activated\n", stderr=b"")
                if "NetworkSettings.Networks" in joined:
                    return SimpleNamespace(returncode=0, stdout=b"rp_net\n", stderr=b"")
                if "/var/www/html" in joined and "inspect" in joined:
                    return SimpleNamespace(returncode=0, stdout=b"rp_vol\n", stderr=b"")
                if "wp core is-installed" in joined:
                    return SimpleNamespace(returncode=0 if state["rp_core"] else 1, stdout=b"", stderr=b"")
                if "wp core install" in joined:
                    state["rp_core"] = True
                    return SimpleNamespace(returncode=0, stdout=b"Success\n", stderr=b"")
                raise AssertionError(f"Unexpected cmd: {cmd}")

            res1 = apps.init_wordpress_woo(dep, woo_zip=woo_zip, woo_sha256=good_sha, docker_cmd=["docker"], runner=fake_run)
            self.assertEqual(res1["actions"], {"dank_core": "installed", "woocommerce": "installed_and_activated", "rootedpsyche_core": "installed"})
            # Never copied to web container /tmp!
            self.assertFalse(any("cp" in c for c in seen_cmds))
            first_creds = (dep / "wp-test-admins.env").read_text()
            self.assertEqual((dep / "wp-test-admins.env").stat().st_mode & 0o777, 0o600)

            # Second run must be an idempotent no-op preserving existing admin passwords.
            res2 = apps.init_wordpress_woo(dep, woo_zip=woo_zip, woo_sha256=good_sha, docker_cmd=["docker"], runner=fake_run)
            self.assertEqual(res2["actions"], {"dank_core": "unchanged", "woocommerce": "unchanged", "rootedpsyche_core": "unchanged"})
            self.assertEqual((dep / "wp-test-admins.env").read_text(), first_creds)

    def test_appsmith_verify_checks_provenance_and_blocks_embedded_secrets(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            mp = root / "mp"
            sg = root / "sg"
            (mp / "appsmith").mkdir(parents=True)
            (sg / "appsmith").mkdir(parents=True)
            (mp / "appsmith/MushroomProcess.json").write_text(json.dumps({"exportedApplication": {"name": "MP"}}))
            (mp / "appsmith/datasources.json").write_text(json.dumps({"mushroomprocess-postgres": {}}))
            sg_export = sg / "appsmith/Rooted Psyche Membership Ops.json"
            sg_export.write_text(json.dumps({"exportedApplication": {"name": "SG"}}))
            sg_sha = hashlib.sha256(sg_export.read_bytes()).hexdigest()
            (sg / "appsmith/EXPORT_PROVENANCE.json").write_text(json.dumps({"export_sha256": sg_sha}))

            ok = apps.verify_appsmith_artifacts(mp_repo=mp, sg_repo=sg)
            self.assertTrue(ok["ok"], ok["problems"])
            self.assertEqual(len(ok["manual_actions"]), 3)

            # Injecting a plaintext secret into export fails closed.
            (mp / "appsmith/MushroomProcess.json").write_text(json.dumps({"db_password": "real-secret-value"}))
            bad = apps.verify_appsmith_artifacts(mp_repo=mp, sg_repo=sg)
            self.assertFalse(bad["ok"])
            self.assertTrue(any("embedded_secret" in p for p in bad["problems"]))

    def test_preserve_verify_checks_all_bundles_restorability_attestations_and_ssh_keys(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo = root / "src-repo"
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.invalid"], check=True)
            (repo / "f.txt").write_text("hi\n")
            subprocess.run(["git", "-C", str(repo), "add", "f.txt"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)

            preserve = root / "preserve"
            preserve.mkdir(mode=0o700)
            # Create two real bundles (simulating one from /tmp and one from /home/worker).
            b_tmp = preserve / "from-tmp.bundle"
            b_home = preserve / "from-home.bundle"
            subprocess.run(["git", "-C", str(repo), "bundle", "create", str(b_tmp), "HEAD"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "bundle", "create", str(b_home), "HEAD"], check=True, capture_output=True)
            sha_tmp = hashlib.sha256(b_tmp.read_bytes()).hexdigest()
            sha_home = hashlib.sha256(b_home.read_bytes()).hexdigest()

            audit_path = preserve / "test3-host-audit.json"
            audit_path.write_text(json.dumps({
                "ok": True,
                "errors": 0,
                "bundles": [
                    {"path": "/tmp/from-tmp.bundle", "size_bytes": b_tmp.stat().st_size, "sha256": sha_tmp},
                    {"path": "/home/worker/from-home.bundle", "size_bytes": b_home.stat().st_size, "sha256": sha_home},
                ],
                "checkouts": [
                    {"path": "/home/worker/dirty-repo", "status": "ok", "needs_preservation": True},
                    {"path": "/home/worker/pushed-repo", "status": "ok", "needs_preservation": True},
                ],
            }))
            manifest_path = preserve / "manifest.json"
            manifest_path.write_text(json.dumps({
                "items": [
                    {"source_path": "/tmp/from-tmp.bundle", "local_relpath": "from-tmp.bundle"},
                    {"source_path": "/home/worker/from-home.bundle", "local_relpath": "from-home.bundle"},
                    {"source_path": "/home/worker/dirty-repo", "local_relpath": "from-home.bundle", "sha256": sha_home},
                ]
            }))
            keys_path = preserve / "approved-authorized-keys.pub"
            keys_path.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey ray@edanks.com\n")

            # Without attestation for /home/worker/pushed-repo, verify_preservation must fail closed!
            res_missing = apps.verify_preservation(
                audit_json=audit_path,
                preserve_dir=preserve,
                manifest_json=manifest_path,
                authorized_keys=keys_path,
            )
            self.assertFalse(res_missing["ok"])
            self.assertIn("checkout_not_preserved:/home/worker/pushed-repo", res_missing["problems"])

            # Adding explicit operator attestation makes preservation pass and writes SHA256SUMS + receipt.
            att_path = preserve / "attestations.json"
            att_path.write_text(json.dumps({
                "attestations": [
                    {"source_path": "/home/worker/pushed-repo", "disposition": "already_pushed", "reason": "Verified on origin/feature", "operator": "ray"},
                ]
            }))
            res_ok = apps.verify_preservation(
                audit_json=audit_path,
                preserve_dir=preserve,
                manifest_json=manifest_path,
                attestations_json=att_path,
                authorized_keys=keys_path,
            )
            self.assertTrue(res_ok["ok"], res_ok["problems"])
            self.assertTrue((preserve / "SHA256SUMS").is_file())
            self.assertEqual((preserve / "preservation-receipt.json").stat().st_mode & 0o777, 0o600)

            # Obsolete recovery SSH key must fail closed.
            keys_path.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOld codex-test3-recovery-2026-12-01\n")
            res_bad_key = apps.verify_preservation(
                audit_json=audit_path,
                preserve_dir=preserve,
                manifest_json=manifest_path,
                attestations_json=att_path,
                authorized_keys=keys_path,
            )
            self.assertFalse(res_bad_key["ok"])
            self.assertTrue(any("obsolete_key_present" in p for p in res_bad_key["problems"]))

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
            with patch.dict(host_recovery.HOSTS, host_recovery.DEFAULT_HOSTS.copy(), clear=True), \
                 patch.object(host_recovery, "upstream"), \
                 patch.object(host_recovery.subprocess, "check_output", return_value="0" * 40 + "\n"):
                host_recovery.prepare(deploy, rallly_path=rallly, hostname_suffix="-test3", link_env=False)
            host_recovery.HOSTS = host_recovery.DEFAULT_HOSTS.copy()
            report = apps.audit_credentials(deploy)
            self.assertTrue(report["ok"], report["problems"])
            env = apps.read_dotenv(deploy / ".env")
            self.assertNotIn(env["ERPNEXT_ADMIN_PASSWORD"], json.dumps(report))


if __name__ == "__main__":
    unittest.main()
