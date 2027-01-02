"""#216, #368 AgentWorks 0.1.6: a configuration is checked before it is used, and activation can be undone."""

import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


br = _load("admission_broker", "scripts/omnigent_github_broker.py")
adm, capacity = br.admitting, br.capacity
POLICY = str(ROOT / "config/agentworks/capacity.json")
BASE = {"app_id": 7, "installation_id": 5, "private_key": "/k", "worker_accounts": ["ai-rooted"]}


class Runner:
    """systemctl and the broker behind it: ready unless the written configuration is ``unstartable``."""

    def __init__(self, path, unstartable=lambda config: False):
        self.path, self.unstartable, self.restarts, self.running = path, unstartable, 0, None

    def __call__(self, argv, **_):
        assert argv == ["systemctl", "restart", adm.SERVICE], argv
        self.restarts += 1
        config = json.loads(self.path.read_text())
        self.running = None if self.unstartable(config) else config
        return subprocess.CompletedProcess(argv, 0 if self.running else 1)

    def ping(self):
        if self.running is None:
            raise ConnectionRefusedError
        return {"ready": True, "admission": "enforced" if "admission" in self.running else "off"}


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / "config.json"
        self.path.write_text(json.dumps(BASE))

    def change(self, action="enable", runner=None, **kw):
        runner = runner or Runner(self.path)
        clock = iter(range(0, 10_000, 30))
        return runner, adm.change(action, self.path, capacity, runner.ping, policy=POLICY, runner=runner,
                                  sleep=lambda s: None, clock=lambda: next(clock), **kw)

    def test_problems_are_named_without_repeating_values(self):
        cases = {"not valid JSON at line 1": '{"app_id": "s3cret",}', "lacks installation_id": '{"app_id": 1}',
                 '"admission" must be': json.dumps(dict(BASE, admission=True)),
                 "absolute path": json.dumps(dict(BASE, admission={"policy": "s3cret.json"})),
                 "capacity policy is unreadable": json.dumps(dict(BASE, admission={"policy": "/nonexistent"})),
                 '"lifecycle" takes only': json.dumps(dict(BASE, lifecycle={"archive": "s3cret"})),
                 "must be a JSON object": "[]"}
        for expected, text in cases.items():
            self.path.write_text(text)
            found = " | ".join(adm.check(self.path, capacity))
            self.assertIn(expected, found)
            self.assertNotIn("s3cret", found)

    def test_preview_writes_nothing_and_apply_keeps_the_previous_file(self):
        before = self.path.read_text()
        runner, out = self.change()
        self.assertEqual((out["ok"], out["applied"], runner.restarts, self.path.read_text()), (True, False, 0, before))
        runner, out = self.change(apply=True)
        self.assertEqual((out["applied"], out["admission"], runner.restarts), (True, "enforced", 1))
        self.assertEqual(Path(out["backup"]).read_text(), before)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        running = Runner(self.path)
        running.running = {}  # started before the key was written, as after a hand edit without a restart
        _, out = self.change("disable", runner=running)
        self.assertEqual((out["on_disk"], out["running"]), (True, "off"))
        _, out = self.change("disable", apply=True)
        self.assertEqual(out["admission"], "off")
        self.assertEqual(json.loads(self.path.read_text()), BASE)

    def test_a_broker_that_does_not_come_back_gets_the_previous_configuration(self):
        before = self.path.read_text()
        runner = Runner(self.path, unstartable=lambda config: "admission" in config)
        _, out = self.change(runner=runner, apply=True)
        self.assertEqual((out["ok"], out["rolled_back"], out["broker_ready"]), (False, True, True))
        self.assertEqual((self.path.read_text(), runner.restarts), (before, 2))

    def test_an_invalid_start_is_never_written_over(self):
        self.path.write_text("{")
        runner, out = self.change(apply=True)
        self.assertEqual((out["ok"], runner.restarts, self.path.read_text()), (False, 0, "{"))

    def test_ready_is_sent_once_the_sockets_exist_and_the_unit_waits_for_it(self):
        address = str(self.dir / "notify")
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as server:
            server.bind(address)
            br.notify_ready({"NOTIFY_SOCKET": address})
            self.assertEqual(server.recv(64), b"READY=1")
        br.notify_ready({})
        unit = (ROOT / "config/omnigent/rootedops-github-broker.service").read_text()
        self.assertIn("\nType=notify\n", unit)
        source = (ROOT / "scripts/omnigent_github_broker.py").read_text()
        self.assertLess(source.index("launcher = Server("), source.index("notify_ready()  #"))

    def test_a_restarting_stopped_or_forbidden_socket_is_told_apart_with_the_next_step(self):
        missing = str(self.dir / "absent.sock")
        with self.assertRaises(FileNotFoundError) as caught:
            br.call("ping", path=missing)
        self.assertIn("does not exist", br.failure(caught.exception))
        stale = str(self.dir / "stale.sock")  # what a restart leaves in the preserved runtime directory
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(stale)
        with self.assertRaises(ConnectionError) as caught:
            br.call("ping", path=stale)
        self.assertIn("refuses connections", br.failure(caught.exception))
        self.assertIn("check-config", br.failure(PermissionError()))
        self.assertNotIn("s3cret", br.failure(KeyError("s3cret")))

    def test_the_installer_ships_every_module_the_broker_and_reclaim_load(self):
        installer = (ROOT / "scripts/install_omnigent_github_broker.sh").read_text()
        for name in ("omnigent_github_broker.py", "agentworks_reclaim.py"):
            source = (ROOT / "scripts" / name).read_text()
            import re
            for loaded in re.findall(r'_load\("\w+", "(\w+\.py)"\)', source):
                self.assertIn(loaded, installer, f"{name} loads {loaded}")


if __name__ == "__main__":
    unittest.main()
