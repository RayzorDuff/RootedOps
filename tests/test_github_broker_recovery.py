"""Deterministic and synthetic tests for GitHub App broker (#317) & issue lifecycle (#318) recovery."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import github_broker_recovery as gbr  # noqa: E402
from deployment_component import ComponentResult, ExecutionContext, GitHubBrokerComponent  # noqa: E402
from deployment_orchestrator import DeploymentOrchestrator, build_default_components  # noqa: E402


class GitHubBrokerRecoveryTests(unittest.TestCase):
    def test_inventory_covers_all_15_broker_and_lifecycle_buckets(self):
        valid_buckets = {
            "reconstructed_from_git",
            "restored_non_secret_config",
            "restored_approved_secret_source",
            "recreated_dynamically",
            "intentionally_excluded",
        }
        self.assertEqual(len(gbr.BROKER_RECOVERY_INVENTORY), 15)
        for row in gbr.BROKER_RECOVERY_INVENTORY:
            self.assertIn(row["classification"], valid_buckets)
        for row in gbr.LIFECYCLE_RECOVERY_INVENTORY:
            self.assertIn(row["classification"], valid_buckets)
        by_item = {r["item"]: r["classification"] for r in gbr.BROKER_RECOVERY_INVENTORY}
        self.assertEqual(by_item["github_app_private_key"], "restored_approved_secret_source")
        self.assertEqual(by_item["assignment_and_lease_state"], "intentionally_excluded")
        self.assertEqual(by_item["repository_authorization_policy"], "restored_non_secret_config")
        self.assertEqual(by_item["broker_executables"], "reconstructed_from_git")
        self.assertEqual(by_item["runtime_sockets_and_temporary_files"], "recreated_dynamically")

    def test_synthetic_fixture_capture_validate_and_lifecycle_exclusion(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fix = gbr.prepare_synthetic_fixture(root / "syn")
            self.assertTrue(fix["ok"], fix)
            self.assertEqual(fix["verify_status"], "verified")

            # Seed an active assignment into broker.db AND a #318 orchestration DB with
            # both durable projects/receipts and an active lifecycle_assignment -> capture MUST exclude active assignments!
            db_path = Path(fix["state_dir"]) / gbr.STATE_DB
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                "INSERT INTO assignments (id, account, state, record) VALUES (?, ?, ?, ?)",
                ("asgn-1", "ai-dank", "active", json.dumps({"id": "asgn-1", "account": "ai-dank"})),
            )
            conn.commit()
            conn.close()

            orch_db = root / "orch.sqlite"
            oconn = sqlite3.connect(str(orch_db))
            oconn.executescript(
                """
                CREATE TABLE lifecycle_projects (project_key TEXT PRIMARY KEY, record TEXT NOT NULL);
                CREATE TABLE lifecycle_assignments (assignment_id TEXT PRIMARY KEY, phase TEXT NOT NULL, record TEXT NOT NULL);
                CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, payload TEXT NOT NULL);
                """
            )
            oconn.execute(
                "INSERT INTO lifecycle_projects VALUES (?, ?)",
                ("rootedops", json.dumps({"repository": "RayzorDuff/RootedOps", "repository_id": 123, "git_auth": "github-app", "profiles": ["develop", "issues"], "default_branch": "main"})),
            )
            oconn.execute(
                "INSERT INTO lifecycle_assignments VALUES (?, ?, ?)",
                ("la-1", "assigned", json.dumps({"assignment_id": "la-1", "stale": True})),
            )
            oconn.execute("INSERT INTO events (kind, payload) VALUES ('delivery_accepted', '{}')")
            oconn.commit()
            oconn.close()

            out_bak = root / "backup.json"
            cap = gbr.capture_backup(
                config_path=Path(fix["config_path"]),
                state_dir=Path(fix["state_dir"]),
                output_path=out_bak,
                orchestration_db=orch_db,
                require_root=False,
            )
            self.assertTrue(cap["ok"])
            self.assertEqual(cap["repository_count"], 1)
            self.assertEqual(cap["project_count"], 1)
            raw_text = out_bak.read_text(encoding="utf-8")
            self.assertNotIn("PRIVATE KEY", raw_text)
            self.assertNotIn("asgn-1", raw_text)
            self.assertNotIn("la-1", raw_text)
            data = json.loads(raw_text)
            self.assertEqual(data["lifecycle"]["completion_receipt_count"], 1)
            self.assertIn("rootedops", data["lifecycle"]["projects"])
            self.assertTrue(gbr.validate_backup_file(out_bak)["ok"])

            # After-restore verify MUST reject the active assignment still sitting in broker.db!
            ver_stale = gbr.verify_broker(
                config_path=Path(fix["config_path"]),
                state_dir=Path(fix["state_dir"]),
                run_dir=Path(fix["run_dir"]),
                after_restore=True,
                synthetic=True,
            )
            self.assertFalse(ver_stale["ok"])
            self.assertTrue(any("stale_assignments_restored" in p for p in ver_stale["problems"]))

    def test_validate_backup_rejects_secret_leaks_and_digest_tampering(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fix = gbr.prepare_synthetic_fixture(root / "syn")
            bak = Path(fix["backup_path"])
            base = json.loads(bak.read_text(encoding="utf-8"))

            # 1. Tampered digest
            tampered = dict(base, config={**base["config"], "app_id": 12345})
            p_tamp = root / "tampered.json"
            p_tamp.write_text(json.dumps(tampered))
            with self.assertRaises(gbr.BrokerRecoveryError) as cm1:
                gbr.validate_backup_file(p_tamp)
            self.assertEqual(cm1.exception.code, "digest_mismatch")

            # 2. Embedded PEM private key
            leaked_pem = dict(base, notes="-----BEGIN RSA PRIVATE KEY-----\nMIIE...")
            leaked_pem["payload_sha256"] = gbr.canonical_digest({k: v for k, v in leaked_pem.items() if k != "payload_sha256"})
            p_pem = root / "leaked-pem.json"
            p_pem.write_text(json.dumps(leaked_pem))
            with self.assertRaises(gbr.BrokerRecoveryError) as cm2:
                gbr.validate_backup_file(p_pem)
            self.assertEqual(cm2.exception.code, "secret_material_detected")

            # 3. Embedded GitHub installation token
            leaked_tok = dict(base, notes="ghs_1234567890abcdefghijklmnopqrstuv")
            leaked_tok["payload_sha256"] = gbr.canonical_digest({k: v for k, v in leaked_tok.items() if k != "payload_sha256"})
            p_tok = root / "leaked-tok.json"
            p_tok.write_text(json.dumps(leaked_tok))
            with self.assertRaises(gbr.BrokerRecoveryError) as cm3:
                gbr.validate_backup_file(p_tok)
            self.assertEqual(cm3.exception.code, "secret_material_detected")

            # 4. Forbidden assignments field
            leaked_asgn = dict(base, assignments=[{"id": "stale"}])
            leaked_asgn["payload_sha256"] = gbr.canonical_digest({k: v for k, v in leaked_asgn.items() if k != "payload_sha256"})
            p_asgn = root / "leaked-asgn.json"
            p_asgn.write_text(json.dumps(leaked_asgn))
            with self.assertRaises(gbr.BrokerRecoveryError) as cm4:
                gbr.validate_backup_file(p_asgn)
            self.assertEqual(cm4.exception.code, "secret_or_excluded_field")

    def test_post_restore_hygiene_rejects_tokens_gh_oauth_deploy_keys_and_unsafe_key_mode(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fix = gbr.prepare_synthetic_fixture(root / "syn")
            worker_home = root / "home-ai-dank"
            (worker_home / ".config/gh").mkdir(parents=True)
            (worker_home / ".config/gh/hosts.yml").write_text("github.com:\n  user: personal\n")
            (worker_home / ".gitconfig").write_text('[url "git@github-ro:"]\n\tinsteadOf = https://github.com/RayzorDuff/\n')
            (Path(fix["run_dir"]) / "tokens.json").write_text('{"stale": "token"}')

            ws = root / "managed-ws"
            ws.mkdir()
            subprocess.run(["git", "-C", str(ws), "init", "-q"], check=True)
            (ws / ".git/rootedops-github.json").write_text('{"repository":"RayzorDuff/RootedOps"}\n')
            # Deliberately omit core.sshCommand=/bin/false and credential.useHttpPath=true

            hygiene = gbr.scan_worker_hygiene(
                worker_homes=[worker_home],
                managed_workspaces=[ws],
                state_dir=Path(fix["state_dir"]),
                run_dir=Path(fix["run_dir"]),
                after_restore=True,
            )
            self.assertFalse(hygiene["ok"])
            joined = "\n".join(hygiene["findings"])
            self.assertIn("stale_runtime_tokens_present", joined)
            self.assertIn("personal_gh_oauth_present", joined)
            self.assertIn("legacy_deploy_key_insteadof_present", joined)
            self.assertIn("ssh_fallback_not_disabled", joined)
            self.assertIn("credential_use_http_path_disabled", joined)

            # Unsafe private key permissions (0644) must fail closed.
            os.chmod(fix["private_key_path"], 0o644)
            ver = gbr.verify_broker(
                config_path=Path(fix["config_path"]),
                state_dir=Path(fix["state_dir"]),
                run_dir=Path(fix["run_dir"]),
                synthetic=True,
            )
            self.assertFalse(ver["ok"])
            self.assertTrue(any("unsafe_mode" in p for p in ver["problems"]))

    def test_orchestrator_component_unconfigured_synthetic_fence_and_pr328_gate(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            comp = GitHubBrokerComponent()
            ctx_absent = ExecutionContext(
                mode="fresh-install",
                plan_sha256="a" * 64,
                target={},
                revisions={"RootedOps": "b" * 40},
                deployment_dir=root,
                state_dir=root,
                repos={"RootedOps": ROOT},
                options={"github_broker_config": str(root / "nonexistent-config.json")},
            )
            # Missing external credentials NEVER fail a clean-host installation.
            res_unconf = comp.preflight(ctx_absent)
            self.assertTrue(res_unconf.ok)
            self.assertEqual(res_unconf.status, "unconfigured")
            self.assertTrue(res_unconf.readback["requires_external_credentials"])

            # Synthetic fixture passes verify and fence removes volatile tokens.json.
            fix = gbr.prepare_synthetic_fixture(root / "syn")
            tok_file = Path(fix["run_dir"]) / "tokens.json"
            tok_file.write_text("{}")
            ctx_syn = ExecutionContext(
                mode="fresh-install",
                plan_sha256="a" * 64,
                target={},
                revisions={"RootedOps": "b" * 40},
                deployment_dir=root,
                state_dir=root,
                repos={"RootedOps": ROOT},
                options={
                    "github_broker_config": fix["config_path"],
                    "github_broker_state_dir": fix["state_dir"],
                    "github_broker_run_dir": fix["run_dir"],
                    "github_broker_synthetic": True,
                },
            )
            self.assertTrue(comp.verify(ctx_syn).ok)
            fenced = comp.rollback_or_fence(ctx_syn, "test-fence")
            self.assertTrue(fenced.ok)
            self.assertTrue(fenced.readback["tokens_removed"])
            self.assertFalse(tok_file.exists())

            # Live activation before PR #328 is merged into RootedOps fails closed explicitly.
            ctx_live = ExecutionContext(
                mode="in-place-upgrade",
                plan_sha256="a" * 64,
                target={},
                revisions={"RootedOps": "b" * 40},
                deployment_dir=root,
                state_dir=root,
                repos={"RootedOps": ROOT},
                options={"github_broker_config": fix["config_path"], "github_broker_synthetic": False},
            )
            if not gbr.broker_source_status(ROOT)["broker_source_present"]:
                act = comp.activate(ctx_live, {"authorized": True})
                self.assertFalse(act.ok)
                self.assertEqual(act.status, "dependency_pending_pr328")

            # Verify recover-interrupted-plan separates local recovery from authorized publication.
            rec = gbr.recover_interrupted_plan(
                task_id="task-317",
                workspace="/home/ai-dank/workspaces/rootedops-317",
                repository="RayzorDuff/RootedOps",
                account="ai-dank",
            )
            self.assertTrue(rec["ok"])
            self.assertTrue(rec["phase_1_local_recovery_no_credentials"])
            self.assertTrue(rec["phase_2_fresh_authorization_for_publication_or_resume"])

    def test_cli_entrypoints_and_optional_default_registry_registration(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            # CLI inventory & prepare-synthetic & validate-backup & verify
            inv = subprocess.run(
                [sys.executable, str(ROOT / "scripts/github_broker_recovery.py"), "inventory"],
                capture_output=True, text=True, check=True,
            )
            inv_json = json.loads(inv.stdout)
            self.assertTrue(inv_json["ok"])
            self.assertEqual(len(inv_json["broker_inventory"]), 15)

            syn_dir = root / "cli-syn"
            syn = subprocess.run(
                [sys.executable, str(ROOT / "scripts/github_broker_recovery.py"), "prepare-synthetic", "--output-dir", str(syn_dir)],
                capture_output=True, text=True, check=True,
            )
            syn_json = json.loads(syn.stdout)
            self.assertTrue(syn_json["ok"])
            self.assertEqual(syn_json["verify_status"], "verified")

            # Optional registration in build_default_components
            binding_base = {
                "dotenv_path": str(root / ".env"),
                "commerce_profile_path": str(root / "prof.json"),
                "commerce_python": sys.executable,
                "runtime_user": "rootedops",
                "systemd_dir": str(root / "sysd"),
                "run_dir": str(root / "run"),
                "include_github_broker": False,
            }
            ids_off = [c.descriptor.component_id for c in build_default_components(
                repos={"RootedOps": ROOT, "MushroomProcess": root},
                deployment_dir=root, state_dir=root, mode="fresh-install", runtime_binding=binding_base,
            )]
            self.assertNotIn("github-app-broker", ids_off)

            ids_on = [c.descriptor.component_id for c in build_default_components(
                repos={"RootedOps": ROOT, "MushroomProcess": root},
                deployment_dir=root, state_dir=root, mode="fresh-install",
                runtime_binding={**binding_base, "include_github_broker": True},
            )]
            self.assertIn("github-app-broker", ids_on)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


broker_tests = _load("broker_fixtures_for_recovery", ROOT / "tests" / "test_omnigent_github_broker.py")
br = broker_tests.br
ONE = broker_tests.ONE


class RealBrokerRecoveryTests(unittest.TestCase):
    """Recovery against the broker, installer and lifecycle store themselves, with a fake GitHub API."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.github = broker_tests.FakeGitHub()
        self.home = self.root / "home"
        self.home.mkdir()

    def broker(self, name="state"):
        made = br.Broker({"app_id": 7, "installation_id": 5, "private_key": "/x", "worker_accounts": ["ai-rooted"],
                          "state_dir": str(self.root / name), "run_dir": str(self.root / (name + "-run"))},
                         api=self.github, sign=lambda: "jwt", accounts={"ai-rooted": 1000},
                         home_of=lambda account: str(self.home), process=lambda pid: (str(self.home / "w"), {}))
        self.addCleanup(made.db.close)
        return made

    def call(self, broker, op, **args):
        return broker.handle(0, 0, {"op": op, "args": args})

    def authorized(self):
        broker = self.broker()
        self.call(broker, "authorize-repo", repository=ONE, accounts=["ai-rooted"],
                  profiles=["develop", "workflows"])
        self.call(broker, "assign", id="a1", account="ai-rooted", workspace=str(self.home / "w"),
                  repositories={ONE: ["develop"]})
        return broker

    def config(self):
        path = self.root / "config.json"
        path.write_text(json.dumps({"app_id": 7, "installation_id": 5, "private_key": str(self.root / "key.pem"),
                                    "worker_accounts": ["ai-rooted"]}))
        path.chmod(0o600)
        return path

    def test_backup_of_real_state_restores_policy_and_never_assignments(self):
        self.authorized()
        out = self.root / "backup.json"
        gbr.capture_backup(config_path=self.config(), state_dir=self.root / "state", output_path=out,
                           require_root=False)
        policy = self.root / "policy.json"
        self.assertEqual(gbr.main(["extract-policy", str(out), "--output", str(policy)]), 0)
        fresh = self.broker("rebuilt")
        self.call(fresh, "import-policy", policy=json.loads(policy.read_text()))
        listed = self.call(fresh, "list")
        self.assertIn("workflows", listed["repositories"][ONE]["capabilities"])
        self.assertEqual(listed["assignments"], [])
        stale = gbr.scan_worker_hygiene(state_dir=self.root / "state", run_dir=self.root / "none",
                                        after_restore=True)
        self.assertIn("stale_assignments_restored:count=1", stale["findings"])

    def test_lifecycle_projects_are_captured_from_the_real_store(self):
        life = _load("lifecycle_for_recovery", ROOT / "scripts" / "ai_issue_lifecycle.py")
        db = self.root / "orch.sqlite3"
        store = life.open_store(db)
        record = {"repository": ONE, "repository_id": 11, "git_auth": "github-app", "profiles": ["workflows"],
                  "default_branch": "main"}
        with store.transaction() as conn:
            conn.execute("INSERT INTO lifecycle_projects VALUES (?,?)", ("p", json.dumps(record)))
        store.close()
        self.assertEqual(gbr._read_lifecycle_durable_state(db)["projects"]["p"], record)

    def test_unconfirmed_revocation_survives_stop_and_is_retried(self):
        broker = self.authorized()
        broker.process = lambda pid: (str(self.home / "w"), {})
        token = broker.handle(1000, 1, {"op": "credential", "args": {}})["token"]
        tokens = self.root / "state-run" / "tokens.json"
        self.github.fail = True
        broker.shutdown()
        self.assertEqual(json.loads(tokens.read_text()), [token])  # never forgotten while GitHub is unreachable
        self.github.fail = False
        self.broker()
        self.assertNotIn(token, self.github.tokens)
        self.assertEqual(json.loads(tokens.read_text()), [])

    def context(self, **options):
        return ExecutionContext(mode="fresh-install", plan_sha256="a" * 64, target={}, revisions={},
                                deployment_dir=self.root, state_dir=self.root, repos={"RootedOps": ROOT},
                                options={"github_broker_config": str(self.root / "config.json"),
                                         "github_broker_state_dir": str(self.root / "state"),
                                         "github_broker_run_dir": str(self.root / "run"), **options})

    def test_activation_needs_configuration_key_and_installed_components(self):
        component = GitHubBrokerComponent()
        unconfigured = component.activate(self.context(github_broker_synthetic=True), {"authorized": True})
        self.assertEqual((unconfigured.ok, unconfigured.status), (False, "unconfigured"))
        self.config()
        missing = component.activate(self.context(github_broker_synthetic=True), {"authorized": True})
        self.assertFalse(missing.ok)
        self.assertIn("missing:", missing.error)

    def test_fence_succeeds_only_when_stopped_and_revocation_is_confirmed(self):
        run_dir = self.root / "run"
        run_dir.mkdir()
        tokens = run_dir / "tokens.json"

        def systemctl(stop, state):
            def runner(command, **kw):
                if command[:2] == ["sudo", "systemctl"]:
                    return subprocess.CompletedProcess(command, stop, "", "")
                return subprocess.CompletedProcess(command, 0, state + "\n", "")
            return GitHubBrokerComponent(runner=runner)

        for stop, state, content, ok in ((1, "loaded", "[]", False), (0, "loaded", '["t"]', False),
                                         (0, "loaded", "[]", True), (5, "not-found", None, True)):
            with self.subTest(stop=stop, content=content):
                tokens.unlink(missing_ok=True)
                if content:
                    tokens.write_text(content)
                out = systemctl(stop, state).rollback_or_fence(self.context(), "test")
                self.assertEqual(out.ok, ok, out.readback)
                self.assertEqual(tokens.exists(), not ok)  # the list survives every incomplete fence

    def test_apply_installs_through_the_installer_and_verifies_identities(self):
        dest = self.root / "dest"
        dest.mkdir()
        os.environ.pop("DESTDIR", None)
        key = self.root / "key.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(key), "2048"], check=True, capture_output=True)
        key.chmod(0o600)
        self.config()
        ctx = self.context(github_broker_install_root=str(dest))
        component = GitHubBrokerComponent()
        # The protected-configuration check needs a root-owned file; it is covered above. Installation is real.
        component.preflight = lambda ctx: ComponentResult(ok=True, status="verified")
        self.assertEqual(component.verify(ctx).status, "install_required")
        self.assertEqual(len(component.apply(ctx).changes), 1)
        self.assertEqual(component.apply(ctx).changes, [])
        self.assertTrue(component.verify(ctx).ok)
        (dest / "usr/local/libexec/rootedops-github/omnigent_github_host.py").write_text("tampered")
        self.assertFalse(gbr.verify_installed(ROOT, dest)["ok"])
        dropin = dest / "home/ai-rooted/.config/systemd/user/omnigent-host.service.d"
        dropin.mkdir(parents=True)
        (dropin / "rootedops-github.conf").write_text("[Service]\n")
        script = ["bash", str(ROOT / "scripts/install_omnigent_github_broker.sh"), "--uninstall"]
        env = {"PATH": "/usr/bin:/bin", "DESTDIR": str(dest)}
        self.assertNotEqual(subprocess.run(script, env=env, capture_output=True).returncode, 0)
        (dropin / "rootedops-github.conf").unlink()
        self.assertEqual(subprocess.run(script, env=env, capture_output=True).returncode, 0)

    def test_worker_host_dropin_is_rendered_and_checked_against_the_host_identity(self):
        (self.home / ".omnigent").mkdir()
        (self.home / ".omnigent/config.yaml").write_text(
            "host:\n  host_id: " + "e" * 32 + "\n  name: worker\nserver: https://omnigent.invalid\n")
        before = (self.home / ".omnigent/config.yaml").read_text()
        self.assertFalse(gbr.verify_worker_host(self.home)["ok"])
        path = self.home / gbr.DROPIN
        path.parent.mkdir(parents=True)
        path.write_text(gbr.render_host_dropin(self.home))
        self.assertEqual(gbr.verify_worker_host(self.home),
                         {"ok": True, "problems": [], "host": {"host_id": "e" * 32, "name": "worker"}})
        path.write_text(path.read_text().replace("v0.24.0", "v0.25.0"))
        self.assertFalse(gbr.verify_worker_host(self.home)["ok"])
        self.assertEqual((self.home / ".omnigent/config.yaml").read_text(), before)


if __name__ == "__main__":
    unittest.main()
