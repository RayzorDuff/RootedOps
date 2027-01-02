"""AgentWorks deployment coordinator (#344), against a throwaway install root and home."""
import contextlib
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agentworks_coordinator as coordinator  # noqa: E402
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
        for name in ("docker-compose.omnigent-launch.yml", "docker-compose.omnigent-chat.yml",
                     "docker-compose.omnigent-isolation.yml"):
            shutil.copyfile(ROOT / "docker" / name, self.repo / "docker" / name)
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

    def test_deploying_never_turns_on_admission_that_is_only_on_disk(self):
        (self.root / deploy.BROKER_CONFIG).write_text('{"admission": {"policy": "/etc/agentworks/capacity.json"}}')
        answers = {"stdout": '{"ok": true, "admission": "off"}'}
        runner = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, answers["stdout"], "")
        deploying = coordinator.Coordinator(install_root=self.root, runner=runner)
        self.assertIn("does not enforce it", deploying.unactivated_admission()[0])
        answers["stdout"] = ""  # unreachable: what is running cannot be shown
        self.assertTrue(deploying.unactivated_admission())
        answers["stdout"] = '{"ok": true, "admission": "enforced"}'
        self.assertEqual(deploying.unactivated_admission(), [])
        (self.root / deploy.BROKER_CONFIG).write_text("{}")
        self.assertEqual(deploying.unactivated_admission(), [])

    def launch_settings(self, **changes):
        key = self.root / "etc/rootedops/github-broker/approval.pub.pem"
        private = self.tmp / "private.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(private), "2048"], check=True, capture_output=True)
        subprocess.run(["openssl", "rsa", "-in", str(private), "-pubout", "-out", str(key)], check=True,
                       capture_output=True)
        key.chmod(0o644)
        wanted = {"issuer": "https://id.example/o/a/", "client_id": "c",
                  "authorization_endpoint": "https://id.example/authorize",
                  "token_endpoint": "https://id.example/token",
                  "redirect_uri": "https://omnigent.example/agentworks/launch",
                  "public_key": "/etc/rootedops/github-broker/approval.pub.pem",
                  "approvers": ["subject"], "hosts": {"h1": "ai-rooted"}, **changes}
        (self.root / deploy.LAUNCH_SOURCE).parent.mkdir(parents=True, exist_ok=True)
        (self.root / deploy.LAUNCH_SOURCE).write_text(json.dumps(wanted))
        (self.root / deploy.BROKER_CONFIG).write_text(json.dumps({"worker_accounts": ["ai-rooted"]}))
        bad = self.root / "etc/rootedops/github-broker/not-a-key"
        bad.write_text("text")
        bad.chmod(0o644)
        return self.deployment("root").check_launch_config()

    def test_launch_settings_the_broker_would_refuse_are_found_before_applying(self):
        self.assertEqual(self.deployment("root").check_launch_config()[0], "not_applicable")
        self.assertEqual(self.launch_settings()[0], "pending")
        for changes, reason in (
                ({"approvers": []}, "lacks approvers"),
                ({"hosts": {"h1": "someone-else"}}, "configured worker accounts"),
                ({"hosts": ["h1"]}, "wrong type"),
                ({"token_endpoint": "http://id.example/token"}, "must use https"),
                ({"redirect_uri": "https://omnigent.example/"}, "launch page"),
                ({"public_key": "/etc/rootedops/github-broker/not-a-key"}, "not an RSA public key"),
                ({"public_key": "/nowhere"}, "root-owned")):
            state, detail = self.launch_settings(**changes)
            self.assertEqual(state, "blocked", changes)
            self.assertIn(reason, detail)

    def test_the_launch_section_is_added_without_touching_the_rest_of_the_configuration(self):
        self.launch_settings()
        d = self.deployment("root")
        d.apply_launch_config()
        written = json.loads((self.root / deploy.BROKER_CONFIG).read_text())
        self.assertEqual(written["worker_accounts"], ["ai-rooted"])
        self.assertEqual(d.check_launch_config()[0], "done")

    def test_the_launch_override_is_recognised_in_the_rollout_configuration(self):
        coordinator = deploy.coordinator.Coordinator(install_root=self.root)
        coordinator.config = {"operator": "op"}
        reply = subprocess.CompletedProcess([], 0, "{}", "")
        coordinator.accounts = lambda name: type("Entry", (), {"pw_dir": "/home/op", "pw_uid": 1000})()
        coordinator.run = lambda argv, **kw: reply
        for text, listed in (('{"compose_override_files": ["/r/docker/docker-compose.omnigent-launch.yml"]}', True),
                             ('{"compose_override_files": ["/r/other.yml"]}', False), ("{}", False),
                             ("not json", False), ("[]", False)):
            reply.stdout = text
            self.assertEqual(coordinator.launch_override_listed(), listed, text)

    def test_holding_launches_waits_for_a_restarted_broker(self):
        replies, waits = [1, 1, 0], []
        coordinator = deploy.coordinator.Coordinator(approved_sha=self.sha, install_root=self.root,
                                                     sleep=waits.append)
        coordinator.accounts = lambda name: type("Entry", (), {"pw_dir": "/home/op", "pw_uid": 1000})()
        coordinator.run = lambda argv, **kw: subprocess.CompletedProcess(argv, replies.pop(0), "", "not running")
        coordinator.hold_launches("op")
        self.assertEqual((replies, len(waits)), ([], 2))
        coordinator.run = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "not running")
        with self.assertRaisesRegex(deploy.coordinator.CoordinationError, "holding new launches"):
            coordinator.hold_launches("op", timeout=0)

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


class HostLauncherTests(unittest.TestCase):
    """A host keeps the launcher it loaded, so a deployment must be able to see that it is old (#380)."""

    def test_a_host_that_has_not_loaded_the_installed_launcher_is_not_current(self):
        import omnigent_github_client as client
        import omnigent_github_host as host
        with tempfile.TemporaryDirectory() as tmp:
            home, root = Path(tmp, "home"), Path(tmp, "root")
            libexec = root / deploy.LIBEXEC
            libexec.mkdir(parents=True)
            for name in ("omnigent_github_client.py", "omnigent_github_host.py"):
                shutil.copyfile(ROOT / "scripts" / name, libexec / name)

            proc = Path(tmp, "proc")

            def running(pid, command):
                (proc / str(pid)).mkdir(parents=True, exist_ok=True)
                (proc / str(pid) / "cmdline").write_bytes(command)

            def current():
                return client.host_current(home, client.code_id(libexec), proc)

            self.assertFalse(current())  # a host from before this record existed
            host.record_launcher(client, home)
            running(os.getpid(), b"python\0-P\0/usr/local/libexec/rootedops-github/omnigent_github_host.py\0")
            self.assertTrue(current())
            running(os.getpid(), b"something-else\0")  # the record outlived its process, as after a rollback
            self.assertFalse(current())
            running(os.getpid(), b"omnigent_github_host.py\0")
            with open(libexec / "omnigent_github_client.py", "a") as handle:
                handle.write("# upgraded\n")
            self.assertFalse(current())


class LaunchPageProbeTests(unittest.TestCase):
    """The public acceptance request: it names itself, and each failure reads differently (#379)."""

    def probe(self, status, body, listed=True):
        seen = []

        class Edge(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(dict(self.headers))
                refused = self.headers["User-Agent"].startswith("Python-urllib")
                self.send_response(403 if refused else status)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Edge)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        joint = coordinator.Coordinator()
        joint.launch_override_listed = lambda: listed
        try:
            joint.launch_page(f"http://127.0.0.1:{server.server_port}/agentworks/launch")
        except coordinator.CoordinationError as exc:
            return str(exc), seen
        return None, seen

    def test_only_the_page_itself_passes(self):
        failure, seen = self.probe(200, b"<h1>Start a worker</h1>")
        self.assertIsNone(failure)
        self.assertEqual(seen[0]["Accept"], "text/html")
        self.assertTrue(seen[0]["User-Agent"].startswith("RootedOps-AgentWorks/"))
        for status, listed, text in ((200, True, "can read docker/omnigent/enforcement"),
                                     (200, False, "compose_override_files"), (403, True, "firewall"),
                                     (404, True, "HTTP 404"), (502, True, "HTTP 502")):
            failure, _ = self.probe(status, b"<html>secret-marker</html>", listed)
            self.assertIn(text, failure)
            self.assertNotIn("secret-marker", failure)
            if listed:
                self.assertNotIn("compose_override_files", failure)


if __name__ == "__main__":
    unittest.main()
