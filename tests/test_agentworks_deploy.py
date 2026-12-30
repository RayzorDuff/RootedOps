"""AgentWorks deployment coordinator (#344), against a throwaway install root and home."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agentworks_deploy as deploy  # noqa: E402
import agentworks_release as release  # noqa: E402


class DeployTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root, self.home = self.tmp / "root", self.tmp / "home"
        (self.root / "etc/nginx").mkdir(parents=True)
        (self.root / deploy.BROKER_CONFIG).parent.mkdir(parents=True)
        (self.root / deploy.BROKER_CONFIG).write_text("{}")
        (self.home / ".omnigent").mkdir(parents=True)
        (self.home / ".omnigent/config.yaml").write_text(
            "server: https://omnigent.example\nhost:\n  host_id: h1\n  name: ai-rooted\n")
        # A clean synthetic checkout, so the tests do not depend on the state of this one.
        self.repo = self.tmp / "repo"
        for name in ("scripts", "config", "docs/agentworks", "docker/omnigent/enforcement"):
            shutil.copytree(ROOT / name, self.repo / name, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "docker/agentworks-workers", self.repo / "docker/agentworks-workers")
        shutil.copyfile(ROOT / ".env.example", self.repo / ".env.example")
        shutil.copyfile(ROOT / "docker/docker-compose.omnigent-launch.yml",
                        self.repo / "docker/docker-compose.omnigent-launch.yml")
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "r"]):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True)
        self.sha = release.identity(self.repo)["revision"]
        self.calls = []

    def runner(self, argv, **kw):
        self.calls.append(argv)
        if argv[0] == "env":  # the real installer, into the throwaway root
            return subprocess.run(argv, **kw)
        return subprocess.CompletedProcess(argv, 0, "", "")  # systemctl and the rollout are never really run

    def deployment(self, role, **kw):
        kw.setdefault("approved_sha", self.sha)
        return deploy.Deployment(role=role, repo=self.repo, install_root=self.root, home=self.home,
                                 db=self.tmp / "orchestration.sqlite3", runner=self.runner, **kw)

    def states(self, result):
        return {s["step"]: s["state"] for s in result["steps"]}

    def test_root_applies_its_steps_once_and_running_again_changes_nothing(self):
        before = self.states(self.deployment("root").status())
        self.assertEqual((before["broker_files"], before["boot_readiness"], before["worker_host"]),
                         ("pending", "pending", "unknown"))
        self.assertEqual(self.calls, [["systemctl", "is-active", deploy.UNIT]])
        first = self.deployment("root").apply()
        self.assertEqual(first["applied"], ["broker_files", "broker_service", "boot_readiness"])
        self.assertIn(["systemctl", "restart", deploy.UNIT], self.calls)
        self.assertEqual(self.deployment("root").apply()["applied"], [])

    def test_worker_drop_in_is_replaced_whole_and_can_be_rolled_back(self):
        target = self.home / deploy.gbr.DROPIN
        target.parent.mkdir(parents=True)
        target.write_text("[Service]\nExecStart=/old\n")
        out = self.deployment("worker").apply()
        self.assertEqual(out["applied"], ["worker_host"])
        self.assertIn("not restarted", out["next"])
        self.assertIn("--server https://omnigent.example", target.read_text())
        self.assertFalse([c for c in self.calls if "restart" in c])
        self.deployment("worker").rollback()
        self.assertEqual(target.read_text(), "[Service]\nExecStart=/old\n")

    def test_a_drop_in_that_cannot_be_rendered_leaves_the_live_one_alone(self):
        (self.home / ".omnigent/config.yaml").write_text("host:\n  host_id: h1\n  name: n\n")
        target = self.home / deploy.gbr.DROPIN
        target.parent.mkdir(parents=True)
        target.write_text("keep")
        with self.assertRaises(deploy.gbr.BrokerRecoveryError):
            self.deployment("worker").apply()
        self.assertEqual(target.read_text(), "keep")

    def test_wrong_or_dirty_source_changes_nothing(self):
        with self.assertRaisesRegex(deploy.DeployError, "not a clean"):
            self.deployment("root", approved_sha="0" * 40).apply()
        (self.repo / "stray").write_text("x")
        with self.assertRaisesRegex(deploy.DeployError, "not a clean"):
            self.deployment("root").apply()
        self.assertEqual(self.calls, [])

    def test_control_plane_apply_needs_held_work(self):
        store = deploy.orch.Store(self.tmp / "orchestration.sqlite3")
        rollout_fails = lambda argv, **kw: subprocess.CompletedProcess(argv, 1 if "verify" in argv else 0, "drift", "")
        d = self.deployment("operator")
        d.run = rollout_fails
        with self.assertRaisesRegex(deploy.DeployError, "hold new work"):
            d.apply()
        deploy.orch.set_maintenance_hold(store, "upgrade")
        with self.assertRaisesRegex(deploy.DeployError, "did not verify"):
            d.apply()

    def test_verify_reports_pending_with_its_own_exit_code(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = deploy.main(["verify", "--approved-sha", self.sha, "--role", "root"], repo=self.repo,
                               install_root=self.root, home=self.home, runner=self.runner)
        self.assertEqual((code, json.loads(out.getvalue())["ok"]), (3, False))

    def test_migration_is_all_or_nothing_and_a_newer_store_is_refused(self):
        db = self.tmp / "store.sqlite3"
        self.assertEqual(deploy.orch.migrate_store(db), {"from": None, "to": deploy.orch.SCHEMA_VERSION})
        failing = {1: ["CREATE TABLE extra (x)", "INSERT INTO missing VALUES (1)"]}
        with self.assertRaises(sqlite3.OperationalError):
            deploy.orch.migrate_store(db, target=2, migrations=failing)
        self.assertEqual(deploy.orch.stored_schema_version(db), 1)
        with contextlib.closing(sqlite3.connect(db)) as live:
            self.assertFalse(live.execute("SELECT 1 FROM sqlite_master WHERE name='extra'").fetchone())
        copy = deploy.coordinator.backup_database(db, self.tmp / "copy" / "store.sqlite3")
        self.assertEqual(deploy.orch.stored_schema_version(copy["path"]), 1)
        deploy.orch.migrate_store(db, target=2, migrations={1: ["CREATE TABLE extra (x)"]})
        with self.assertRaises(deploy.orch.OrchestrationError):
            deploy.orch.migrate_store(db)

    def test_an_exported_release_keeps_its_identity_without_git(self):
        export = self.tmp / "export"
        shutil.copytree(self.repo, export, ignore=shutil.ignore_patterns(".git"))
        (export / "REVISION").write_text(self.sha + "\n")
        self.assertEqual(release.identity(export), {"version": release.version(export), "revision": self.sha,
                                                    "clean": True})
        self.assertEqual(release.problems(export), [])


if __name__ == "__main__":
    unittest.main()
