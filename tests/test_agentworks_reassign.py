"""Cross-account reassignment of several repositories (#344), with the real recovery tool and real Git.

Only the account switch is replaced: every step runs as this account with its own synthetic HOME.
"""
import contextlib
import getpass
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agentworks_reassign as reassign  # noqa: E402
import ai_workspace_cleanup as cleanup  # noqa: E402


def git(path, *args, env=None):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True,
                          env=env).stdout.strip()


class ReassignTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        (self.home / ".gitconfig").write_text(
            f'[user]\n name = t\n email = t@localhost\n[url "file://{self.tmp}/remotes/"]\n'
            ' insteadOf = https://github.com/example/\n[safe]\n directory = *\n')
        # A managed host names its own global Git configuration, which would hide the fixture's.
        patched = mock.patch.dict(os.environ)
        patched.start()
        self.addCleanup(patched.stop)
        os.environ.pop("GIT_CONFIG_GLOBAL", None)
        self.env = dict(os.environ, HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1")
        self.source = {name: self.repository(name) for name in ("one", "two")}
        me = getpass.getuser()
        self.spec = {"task_id": "synthetic-task", "operator": me, "approval_ref": "test", "from_account": me,
                     "to_account": me, "harness": "codex", "session_id": "sess-1234",
                     "session_status": "ended", "destination_root": str(self.home / "continued"),
                     "grant": False, "settle_seconds": 0, "min_idle_seconds": 0,
                     "workspaces": [{"path": str(self.source["one"]), "include_untracked": ["new.txt"]},
                                    {"path": str(self.source["two"])}]}

    def repository(self, name):
        bare = self.tmp / "remotes" / f"{name}.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
        work = self.home / "src" / name
        subprocess.run(["git", "clone", "-q", f"https://github.com/example/{name}.git", str(work)], check=True,
                       env=self.env, capture_output=True)
        (work / "tracked.txt").write_text("base\n")
        git(work, "add", "-A", env=self.env)
        git(work, "commit", "-qm", "base", env=self.env)
        git(work, "push", "-q", "origin", "HEAD:main", env=self.env)
        git(work, "switch", "-qc", "task", env=self.env)
        (work / "committed.txt").write_text(f"{name} unpublished\n")
        git(work, "add", "-A", env=self.env)
        git(work, "commit", "-qm", "unpublished", env=self.env)
        (work / "tracked.txt").write_text(f"{name} uncommitted\n")
        if name == "one":
            (work / "new.txt").write_text("untracked\n")
        return work

    def reassignment(self):
        def runner(argv, **kw):
            self.assertEqual(argv[:2], ["runuser", "-u"])
            rest = argv[argv.index("-i") + 1:]
            while "=" in rest[0]:
                rest = rest[1:]
            kw.pop("check", None)
            return subprocess.run(rest, env=self.env, **kw)

        entry = types.SimpleNamespace(pw_uid=os.getuid(), pw_dir=str(self.home))
        return reassign.Reassignment(self.spec, runner=runner, accounts=lambda name: entry)

    def test_plan_changes_nothing_and_demands_every_untracked_file_is_reviewed(self):
        before = git(self.source["one"], "status", "--porcelain")
        planned = self.reassignment().plan()
        self.assertEqual([p["name"] for p in planned], ["one", "two"])
        self.assertEqual(git(self.source["one"], "status", "--porcelain"), before)
        (self.source["two"] / "surprise.txt").write_text("x")
        with self.assertRaisesRegex(reassign.ReassignError, "two:.*untracked"):
            self.reassignment().plan()
        self.assertFalse((self.home / "continued").exists())

    def test_every_repository_is_continued_and_the_source_is_kept(self):
        before = {n: git(p, "status", "--porcelain") for n, p in self.source.items()}
        out = self.reassignment().apply()
        self.assertEqual([r["name"] for r in out["repositories"]], ["one", "two"])
        for name in ("one", "two"):
            moved = self.home / "continued" / name
            self.assertEqual((moved / "committed.txt").read_text(), f"{name} unpublished\n")
            self.assertEqual((moved / "tracked.txt").read_text(), f"{name} uncommitted\n")
            self.assertEqual(git(moved, "branch", "--show-current"), f"continue/synthetic-task-{name}")
            self.assertEqual(git(self.source[name], "status", "--porcelain"), before[name])
        self.assertEqual((self.home / "continued/one/new.txt").read_text(), "untracked\n")
        again = self.reassignment().apply()  # an interrupted run is repeated safely
        self.assertEqual([r["head"] for r in again["repositories"]], [r["head"] for r in out["repositories"]])

    def test_sockets_of_other_processes_do_not_occupy_a_workspace(self):
        with socket.socket(), contextlib.chdir(self.source["two"]):
            holder = subprocess.Popen([sys.executable, "-c", "import socket,sys; s=socket.socket(); "
                                       "print(flush=True); sys.stdin.read()"], cwd="/", stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE)
            self.addCleanup(holder.communicate, b"")
            holder.stdout.readline()
            path = str(self.source["two"])
            self.assertNotIn(holder.pid, cleanup.collect_process_references([path], os.getuid())[path])

    def test_specification_refuses_a_destination_outside_the_destination_home(self):
        entry = types.SimpleNamespace(pw_uid=1000, pw_dir="/home/b")
        path = self.tmp / "spec.json"
        spec = dict(self.spec, from_account="a", to_account="b", operator="o", destination_root="/home/a/x")
        path.write_text(json.dumps(spec))
        with self.assertRaisesRegex(reassign.ReassignError, "destination account's home"):
            reassign.load_spec(path, accounts=lambda name: entry)


if __name__ == "__main__":
    unittest.main()
