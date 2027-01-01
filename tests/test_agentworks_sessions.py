"""#212, #331 AgentWorks 0.1.6: ending only what a session owns, archive and expiry retirement, and reclaim.

The process table is fabricated, except in one test that starts its own processes and refuses to signal any
other. The broker and the server's lifecycle code are real; GitHub, the identity provider and Omnigent's
conversation store are stand-ins.
"""

import asyncio
import importlib.util
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "docker/omnigent/enforcement"))
import rootedops_lifecycle as lifecycle  # noqa: E402


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ps = _load("sessions_under_test", "scripts/agentworks_sessions.py")
reclaim = _load("reclaim_under_test", "scripts/agentworks_reclaim.py")
fx = _load("sessions_launch_fixtures", "tests/test_omnigent_launch.py")


class FakeHost(ps.Host):
    """A process table on disk; signalling removes the process unless it ignores that signal."""

    def __init__(self, root):
        self.root, self.sent, self.stubborn, self.reused = Path(root), [], set(), {}
        self.root.mkdir(parents=True, exist_ok=True)
        super().__init__(self.root, pidfd_open=self._open, send=self._send, close=lambda h: None,
                         sleep=lambda s: None)

    def add(self, pid, uid, cwd="/", env=None, name="python3", start=100, command=None, state="S"):
        base = self.root / str(pid)
        shutil.rmtree(base, ignore_errors=True)
        base.mkdir()
        (base / "status").write_text(f"Name:\t{name}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (base / "stat").write_text(f"{pid} (a) b) {state} " + " ".join(["0"] * 18) + f" {start} 0\n")
        (base / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in (env or {}).items()))
        (base / "cmdline").write_bytes(b"\0".join(c.encode() for c in (command or [name])))
        (base / "comm").write_text(name + "\n")
        os.symlink(cwd, base / "cwd")

    def alive(self):
        return sorted(int(p.name) for p in self.root.iterdir())

    def _open(self, pid):
        if pid in self.reused:  # the PID now belongs to somebody else
            self.add(pid, **self.reused.pop(pid))
        if not (self.root / str(pid)).exists():
            raise ProcessLookupError
        return pid

    def _send(self, pid, number):
        self.sent.append((pid, number))
        if pid not in self.stubborn or number == signal.SIGKILL:
            shutil.rmtree(self.root / str(pid))


def marker(session, **extra):
    return {"OMNIGENT_SESSION_ID": session, **extra}


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.host = FakeHost(tmp.name)
        self.ws = "/home/w/omnigent-workspaces/managed/ui-1"
        self.target = {"uid": 1001, "session": "conv_mine", "workspace": self.ws,
                       "other_sessions": ["conv_theirs"],
                       "other_workspaces": ["/home/w/omnigent-workspaces/managed/ui-2"]}

    def populate(self):
        add = self.host.add
        add(10, 1001, self.ws, marker("conv_mine"), "claude")
        add(11, 1001, "/tmp", marker("conv_mine"), "python3")            # detached, elsewhere
        add(12, 1001, self.ws + "/One/pgdata", {}, "postgres")          # cleared environment, inside
        add(20, 1001, "/home/w/omnigent-workspaces/managed/ui-2", marker("conv_theirs"), "claude")
        add(21, 1001, self.ws, marker("conv_theirs"), "bash")           # another session standing in it
        add(22, 1001, "/home/w", {}, "omnigent", command=["python3", "/venv/bin/omnigent", "host"])
        add(23, 1001, self.ws, {}, "omnigent", command=["/venv/bin/omnigent", "host", "connect"])
        add(24, 1001, "/home/w", {}, "bash")
        add(25, 2002, self.ws, marker("conv_mine"), "claude")           # another account
        add(26, 1001, self.ws + "-other", {}, "python3")
        add(27, 1001, self.ws, {}, "systemd")

    def test_only_positive_evidence_selects_and_a_preview_signals_nothing(self):
        self.populate()
        found = ps.end(self.host, self.target)
        self.assertEqual([p["pid"] for p in found["owned"]], [10, 11, 12])
        self.assertEqual([p["pid"] for p in found["foreign"]], [21])
        self.assertEqual((found["result"], self.host.sent), ("residual", []))

    def test_another_runner_that_inherited_the_marker_is_not_selected(self):
        self.host.add(30, 1001, "/tmp", marker("conv_mine", OMNIGENT_RUNNER_PRIMARY_SESSION_ID="conv_unassigned"))
        self.host.add(31, 1001, self.ws, marker("conv_child", OMNIGENT_RUNNER_PRIMARY_SESSION_ID="conv_mine"))
        found = ps.end(self.host, self.target, apply=True, grace=0)
        self.assertEqual(found["signalled"], [31])
        self.assertEqual(self.host.alive(), [30])

    def test_apply_ends_what_is_owned_and_nothing_else(self):
        self.populate()
        self.host.stubborn = {12}
        before = set(self.host.alive())
        found = ps.end(self.host, self.target, apply=True, grace=0)
        self.assertEqual(found["signalled"], [10, 11, 12])
        self.assertEqual(before - set(self.host.alive()), {10, 11, 12})
        self.assertIn((12, signal.SIGKILL), self.host.sent)
        self.assertEqual(found["result"], "unconfirmed")  # a foreign process still works in the workspace
        shutil.rmtree(self.host.root / "21")
        again = ps.end(self.host, self.target, apply=True, grace=0)
        self.assertEqual((again["result"], again["signalled"]), ("absent", []))

    def test_a_reused_pid_is_not_signalled(self):
        self.host.add(10, 1001, "/tmp", marker("conv_mine"))
        self.host.reused = {10: {"uid": 1001, "cwd": "/tmp", "env": marker("conv_mine"), "start": 999}}
        found = ps.end(self.host, self.target, apply=True, grace=0)
        # The newcomer is judged afresh in the next round, never on the old process's evidence.
        self.assertNotIn((10, signal.SIGTERM), self.host.sent)
        self.assertEqual(found["result"], "absent")

    def test_missing_evidence_and_unreadable_processes_are_never_absence(self):
        self.host.add(30, 1001, self.ws, {})
        no_workspace = dict(self.target, workspace=None)
        self.assertEqual(ps.end(self.host, no_workspace, apply=True)["owned"], [])
        os.unlink(self.host.root / "30" / "cwd")
        (self.host.root / "30" / "cwd").write_text("not a link")  # readlink fails as it would without permission
        self.assertEqual(ps.end(self.host, no_workspace)["result"], "unconfirmed")
        self.assertEqual(self.host.sent, [])

    def test_a_zombie_uses_nothing_and_a_withdrawn_permission_stops_signals(self):
        self.host.add(10, 1001, self.ws, marker("conv_mine"), state="Z")
        self.assertEqual(ps.end(self.host, self.target)["result"], "absent")
        self.host.add(11, 1001, self.ws, marker("conv_mine"))
        found = ps.end(self.host, self.target, apply=True, allowed=lambda: False)
        self.assertEqual((found["aborted"], self.host.sent), (True, []))

    def test_only_an_exact_managed_workspace_counts(self):
        with tempfile.TemporaryDirectory() as home:
            home = os.path.realpath(home)
            base = os.path.join(home, "omnigent-workspaces", "managed")
            os.makedirs(os.path.join(base, "ui-1", "One"))
            os.symlink(home, os.path.join(base, "escape"))
            self.assertTrue(ps.managed_workspace(os.path.join(base, "ui-1"), home))
            for path in (home, base, base + "/ui-1/One", base + "/escape", base + "/..", base + "/.reclaiming-x",
                         home + "/GitHub/repo", None):
                self.assertIsNone(ps.managed_workspace(path, home), path)

    @unittest.skipUnless(hasattr(os, "pidfd_open") and os.path.isdir("/proc/self"), "Linux pidfd only")
    def test_real_processes_started_here(self):
        session = f"conv_test_{os.getpid()}_{time.time_ns()}"
        # This test may itself run inside a worker session, whose markers must not be inherited.
        inherited = {k: v for k, v in os.environ.items() if k not in ps.SESSION_KEYS + ("CODEX_HOME",)}
        with tempfile.TemporaryDirectory() as tmp:
            def start(value):
                child = subprocess.Popen([sys.executable, "-c", "import time; print(1, flush=True); time.sleep(60)"],
                                         cwd=tmp, env={**inherited, "OMNIGENT_SESSION_ID": value},
                                         stdout=subprocess.PIPE)
                self.addCleanup(lambda: (child.kill(), child.wait(), child.stdout.close()))
                child.stdout.readline()
                return child

            mine, other = start(session), start(session + "_other")

            def guarded(handle, number):
                with open(f"/proc/self/fdinfo/{handle}") as info:
                    pid = int(next(line for line in info if line.startswith("Pid:")).split()[1])
                assert pid == mine.pid, "the test would have signalled a process it did not mean to"
                signal.pidfd_send_signal(handle, number)

            target = {"uid": os.getuid(), "session": session, "workspace": None}
            found = ps.end(ps.Host(send=guarded), target, apply=True, grace=5)
            self.assertEqual(found["signalled"], [mine.pid])
            self.assertEqual(mine.wait(5), -signal.SIGTERM)
            self.assertIsNone(other.poll())


class Conversations:
    def __init__(self):
        self.rows, self.live = {}, {}

    def add(self, session, archived=False):
        self.rows[session] = types.SimpleNamespace(id=session, archived=archived)

    def get_conversation(self, session):
        return self.rows.get(session)

    def get_session_activity(self, ids):
        return {i: types.SimpleNamespace(live_status=self.live.get(i)) for i in ids if i in self.rows}


class RetirementTests(fx.LaunchMixin, fx.fx.Base):
    def setUp(self):
        super().setUp()
        self.procs = FakeHost(self.root / "proc")
        self.clock = [time.time()]
        self.broker = self.make(host=self.procs, clock=lambda: self.clock[0])
        self.broker.config["lifecycle"] = {"archive": True, "terminate_residual": True}
        self.store = Conversations()
        outbox = tempfile.TemporaryDirectory()
        self.addCleanup(outbox.cleanup)
        self.watch = lifecycle.Lifecycle(self.store, lifecycle.Outbox(outbox.name), self.call, archive_delay=0)

    def call(self, op, args):
        return {"ok": True, "result": self.broker.launch({"op": op, "args": args})}

    def uid(self):
        return next(u for u, n in self.broker.workers.items() if n == "ai-rooted")

    def worker_for(self, session, pid):
        result = self.approve(self.preview())
        held = result["assignment"]
        self.launch("bind", id=held["id"], bind_token=result["bind_token"], session_id=session)
        Path(held["workspace"]).mkdir(parents=True)
        self.store.add(session)
        self.procs.add(pid, self.uid(), held["workspace"], marker(session), "claude")
        return held

    def archive(self, session):
        self.store.rows[session].archived = True

        async def run():
            self.watch.watch(session)
            await asyncio.gather(*list(self.watch.tasks))
        asyncio.run(run())

    def state(self, held):
        return self.broker.assignment(held["id"])["state"]

    def report(self):
        return {s["assignment"]: s for s in self.admin("lifecycle")["sessions"]}

    def test_archive_revokes_ends_its_processes_and_is_complete_only_without_a_workspace(self):
        gone, kept = self.worker_for("conv_one", 10), self.worker_for("conv_two", 20)
        self.archive("conv_one")
        self.assertEqual((self.state(gone), self.state(kept)), ("revoked", "active"))
        self.assertEqual(self.report()[gone["id"]]["execution"], "pending")
        self.broker.process_retirements()
        self.assertEqual(self.procs.alive(), [20])
        row = self.report()[gone["id"]]
        self.assertEqual((row["access"], row["execution"], row["workspace"], row["complete"]),
                         ("ended", "absent", "retained", False))
        shutil.rmtree(gone["workspace"])
        self.assertTrue(self.report()[gone["id"]]["complete"])
        self.assertTrue(Path(kept["workspace"]).is_dir())

    def test_unarchive_within_the_window_or_a_running_turn_changes_nothing_yet(self):
        held = self.worker_for("conv_one", 10)

        async def undone():
            self.store.rows["conv_one"].archived = True
            self.watch.watch("conv_one")
            self.store.rows["conv_one"].archived = False
            await asyncio.gather(*list(self.watch.tasks))
        asyncio.run(undone())
        self.assertEqual(self.state(held), "active")
        self.store.live["conv_one"] = "running"

        async def finishing():
            self.store.rows["conv_one"].archived = True
            self.watch.watch("conv_one")
            for _ in range(5):
                await asyncio.sleep(0.01)
            self.assertEqual(self.state(held), "active")
            self.store.live["conv_one"] = "idle"
            await asyncio.gather(*list(self.watch.tasks))
        asyncio.run(finishing())
        self.assertEqual(self.state(held), "revoked")

    def test_unarchive_restores_no_access_and_an_archive_during_downtime_is_found(self):
        held = self.worker_for("conv_one", 10)
        self.store.rows["conv_one"].archived = True

        async def restart():
            await self.watch.reconcile()
            await asyncio.gather(*list(self.watch.tasks))
        asyncio.run(restart())
        self.assertEqual(self.state(held), "revoked")
        self.store.rows["conv_one"].archived = False
        asyncio.run(restart())
        self.assertEqual(self.state(held), "revoked")

    def test_nothing_changes_until_the_operator_turns_it_on(self):
        self.broker.config.pop("lifecycle")
        held = self.worker_for("conv_one", 10)
        self.archive("conv_one")
        self.assertEqual(self.state(held), "active")
        self.launch("session-ended", session_ids=["conv_one"])  # deletion still revokes, and now only reports
        self.broker.process_retirements()
        self.assertEqual((self.procs.sent, self.report()[held["id"]]["execution"]), ([], "residual"))

    def test_expiry_reports_what_remains_and_ends_it_only_after_an_archive(self):
        held = self.worker_for("conv_one", 10)
        self.clock[0] += 13 * 3600
        self.broker.expire()
        self.broker.process_retirements()
        self.assertEqual((self.procs.sent, self.report()[held["id"]]["execution"]), ([], "residual"))
        self.archive("conv_one")
        self.broker.process_retirements()
        self.assertEqual(self.report()[held["id"]]["execution"], "absent")

    def test_a_later_assignment_for_the_same_session_protects_its_processes(self):
        held = self.worker_for("conv_one", 10)
        self.admin("revoke", id=held["id"])
        self.admin("assign", id="again", account="ai-rooted", workspace=held["workspace"],
                   repositories={fx.ONE: ["read"]})
        self.admin("bind", id="again", session_id="conv_one")
        found = self.broker.handle(0, 0, {"op": "end-execution", "args": {"id": held["id"], "apply": True}})
        self.assertEqual((found["owned"], self.procs.sent), ([], []))

    def test_workers_may_not_end_processes_and_learn_only_their_own_workspace_state(self):
        held = self.worker_for("conv_one", 10)
        for op in ("end-execution", "lifecycle"):
            self.denied("operator", self.broker.handle, self.uid(), 1, {"op": op, "args": {"id": held["id"]}})
        with self.assertRaisesRegex(fx.Refused, "Only the Omnigent server"):
            self.broker.launch({"op": "launch-session-archived", "args": {"session_ids": ["conv_one"]}},
                               uid=self.uid())
        found = self.worker("workspace-state", path=held["workspace"])
        self.assertEqual(found, {"assignments": [{"id": held["id"], "state": "active"}]})
        self.denied("inside the caller", self.worker, "workspace-state", path="/etc")


def git(path, *args):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@invalid", *args],
                   check=True, capture_output=True, env=env)


ENDED = {"assignments": [{"id": "ui-1", "state": "revoked"}]}


class ReclaimTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(os.path.realpath(tmp.name))
        self.ws = self.home / "omnigent-workspaces/managed/ui-1"
        self.other = self.home / "omnigent-workspaces/managed/ui-2"
        self.other.mkdir(parents=True)
        (self.other / "keep.txt").write_text("another worker")
        self.repo = self.ws / "One"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("published\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "one")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "remote", "add", "origin", "https://example.invalid/One.git")

    def inspect(self, state=ENDED, busy=lambda: set(), path=None):
        return reclaim.inspect(str(path or self.ws), str(self.home), state, busy)

    def run_apply(self, report):
        return reclaim.apply(report, report["approval"], str(self.home), self.home / "state")

    def test_published_work_is_copied_then_deleted_and_neighbours_are_untouched(self):
        os.symlink(self.other, self.ws / "shortcut")
        os.symlink(self.other / "keep.txt", self.repo / "link")
        git(self.repo, "add", "link")
        git(self.repo, "commit", "-q", "-m", "link")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        report = self.inspect()
        self.assertEqual((report["action"], report["blockers"]), ("delete", []))
        receipt = self.run_apply(report)
        self.assertFalse(self.ws.exists())
        self.assertEqual((self.other / "keep.txt").read_text(), "another worker")
        self.assertTrue(list(Path(receipt["recovery"]).glob("One-*/all.bundle")))

    def test_unpublished_commits_branches_and_files_are_quarantined_whole(self):
        git(self.repo, "switch", "-q", "-c", "local")
        (self.repo / "b.txt").write_text("only here\n")
        git(self.repo, "add", "b.txt")
        git(self.repo, "commit", "-q", "-m", "two")
        (self.ws / "notes.md").write_text("deliverable")
        report = self.inspect()
        self.assertEqual(report["action"], "quarantine")
        receipt = self.run_apply(report)
        moved = Path(receipt["moved_to"])
        self.assertEqual((moved / "notes.md").read_text(), "deliverable")
        self.assertTrue((moved / "One/b.txt").exists() and not self.ws.exists())

    def test_anything_ambiguous_keeps_the_workspace_where_it_is(self):
        cases = {"open assignment": {"state": {"assignments": [{"id": "ui-1", "state": "active"}]}},
                 "unknown to the broker": {"state": {"assignments": []}},
                 "busy": {"busy": lambda: {str(self.repo)}},
                 "processes unknown": {"busy": lambda: None}}
        for name, kwargs in cases.items():
            self.assertEqual(self.inspect(**kwargs)["action"], "retain", name)
        (self.repo / ".env").write_text("K=v")
        self.assertIn("secrets", " ".join(self.inspect()["blockers"]))
        (self.repo / ".env").unlink()
        (self.repo / "vendor").mkdir()
        git(self.repo / "vendor", "init", "-q")
        report = self.inspect()
        self.assertIn("nested repository", " ".join(report["blockers"]))
        with self.assertRaisesRegex(reclaim.ReclaimError, "retained"):
            self.run_apply(report)
        self.assertTrue(self.ws.is_dir())

    def test_any_mount_inside_keeps_the_workspace_even_a_bind_mount_in_a_cache(self):
        table = self.home / "mountinfo"
        table.write_text(f"1 0 8:1 / / rw - ext4 /dev/a rw\n2 1 8:1 /x {self.repo}/node_modules/a\\040b rw - ext4 /dev/a rw\n")
        report = reclaim.inspect(str(self.ws), str(self.home), ENDED, lambda: set(),
                                 lambda: reclaim.mount_points(table))
        self.assertEqual((report["action"], report["blockers"]), ("retain", ["mount point: One/node_modules/a b"]))
        unknown = reclaim.inspect(str(self.ws), str(self.home), ENDED, lambda: set(), lambda: None)
        self.assertEqual(unknown["action"], "retain")

    def test_a_changed_workspace_voids_the_approval(self):
        approval = self.inspect()["approval"]
        (self.repo / "new.txt").write_text("written since")
        with self.assertRaisesRegex(reclaim.ReclaimError, "approval"):
            reclaim.apply(self.inspect(), approval, str(self.home), self.home / "state")

    def test_other_paths_are_refused_and_an_interrupted_deletion_is_finished(self):
        os.symlink(self.other, self.ws.parent / "ui-3")
        for path in (self.home, self.ws.parent, self.repo, self.ws.parent / "ui-3",
                     f"{self.ws}/../ui-2", "/etc"):
            with self.assertRaises(reclaim.ReclaimError):
                self.inspect(path=path)
        leftover = self.ws.parent / ".reclaiming-ui-9-abc"
        leftover.mkdir()
        self.assertEqual(reclaim.finish(str(self.home))["finished"], [str(leftover)])
        self.assertTrue(self.ws.is_dir() and self.other.is_dir())


if __name__ == "__main__":
    unittest.main()
