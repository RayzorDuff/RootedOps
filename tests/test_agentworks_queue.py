"""#216 AgentWorks 0.1.6: work stays queued across waves and restarts, and is never dispatched twice.

The store and the launcher are real; the broker, worker and Omnigent server are stand-ins.
"""

import contextlib
import datetime as dt
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


smoke = _load("queue_smoke", "scripts/omnigent_cli_smoke.py")
orch = _load("queue_orchestration", "scripts/ai_worker_orchestration.py")
queue = _load("queue_under_test", "scripts/agentworks_queue.py")
sys.path.insert(0, str(ROOT / "scripts"))
import omnigent_wave_reports as reports  # noqa: E402
NOW = dt.datetime(2027, 1, 1, 12, tzinfo=dt.timezone.utc)
SHA = "a" * 40


def job(name, **extra):
    return {"id": name, "worker": "ai-rooted", "lease_hours": 2, "description": "job " + name, "handoff": "do " + name,
            "repositories": [{"name": "RayzorDuff/RootedOps", "branch": "main", "profiles": ["read"], "sha": SHA}],
            **extra}


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.store = self.open()

    def open(self):
        store = orch.Store(self.dir / "orchestration.db")
        self.addCleanup(store.close)
        return store

    def add(self, wave, *jobs, now=NOW, **kw):
        path = self.dir / (wave + ".json")
        path.write_text(json.dumps({"version": 1, "wave_id": wave, "sessions": list(jobs)}))
        return queue.enqueue(self.store, smoke.manifest_load(path, 12, queued=True), now, **kw)

    def keys(self, now=NOW):
        return [r["key"] for r in queue.eligible(self.store, now)]

    def state(self, key):
        return next(r["state"] for r in queue.rows(self.store) if r["key"] == key)

    def test_priority_age_and_dependencies_across_submissions_survive_a_restart(self):
        self.add("one", job("a"), job("b", priority="low"))
        self.add("two", job("c", priority="urgent", after=["one/a"]), job("d", priority="high"))
        self.store = self.open()
        self.assertEqual(self.keys(), ["two/d", "one/a", "one/b"])
        queue.claim(self.store, {"one/a": "cli-one-a"}, "/r")
        queue.settle(self.store, {"one/a": {"stage": "dispatched", "session": "conv_1"}})
        self.assertNotIn("two/c", self.keys())  # dispatched is not finished
        queue.finish(self.store, "one/a", "done")
        self.assertEqual(self.keys()[0], "two/c")

    def test_resubmission_is_idempotent_and_changed_or_dangling_work_is_refused(self):
        self.assertEqual(self.add("one", job("a"))["added"], ["one/a"])
        self.assertEqual(self.add("one", job("a")), {"added": [], "unchanged": ["one/a"]})
        with self.assertRaisesRegex(queue.QueueError, "other content"):
            self.add("one", job("a", handoff="something else"))
        with self.assertRaisesRegex(queue.QueueError, "not queued"):
            self.add("two", job("b"), job("c", after=["nowhere/x"]))
        self.assertEqual([r["key"] for r in queue.rows(self.store)], ["one/a"])  # nothing half-added

    def test_lapsed_and_cancelled_jobs_never_run_and_say_why_dependants_wait(self):
        self.add("one", job("a"), job("b"), days=1)
        self.add("two", job("c", after=["one/a"]))
        queue.finish(self.store, "one/a", "cancelled")
        status = queue.status(self.store, NOW + dt.timedelta(days=2))
        found = {r["key"]: r for r in status["jobs"]}
        self.assertEqual((found["one/b"]["state"], status["eligible"]), ("expired", []))
        self.assertIn("will never finish", found["two/c"]["blocked"])
        with self.assertRaisesRegex(queue.QueueError, "done applies to"):
            queue.finish(self.store, "one/b", "done")

    def test_a_crash_requeues_only_what_certainly_did_not_start(self):
        self.add("one", job("a"), job("b"), job("c"), job("d"))
        queue.claim(self.store, {f"one/{n}": n for n in "abc"}, "/r")
        queue.claim(self.store, {"one/d": "d"}, "/gone")  # stopped before any receipt was written
        with self.assertRaisesRegex(queue.QueueError, "not pending"):
            queue.claim(self.store, {"one/a": "again"}, "/other")
        stages = {"one/a": {"stage": "dispatched"}, "one/b": {"stage": "creating_session"},
                  "one/c": {"stage": "planned"}}
        queue.recover(self.open(), lambda path: stages if path == "/r" else {})
        self.assertEqual([self.state(f"one/{n}") for n in "abcd"],
                         ["dispatched", "uncertain", "pending", "pending"])
        self.assertEqual(self.keys(), ["one/c", "one/d"])

    def run_queue(self, *, apply=True, decide=lambda name: "admit", outcome="dispatched"):
        launched = []

        def broker(*args):
            if args[0] == "admit":
                requests = json.loads(args[args.index("--requests") + 1])
                return {"decisions": [{"id": r["id"], "decision": decide(r["id"]),
                                       "reasons": [{"code": "c", "detail": "d"}]} for r in requests]}
            return {"preview": True, "action": "create", "account": "ai-rooted",
                    "repositories": {"RayzorDuff/RootedOps": ["read"]}, "audit": []}

        def batch_apply(api, plan, path, home, schedule):
            receipt = {"version": 1, "plan": plan,
                       "jobs": {j["id"]: {"stage": "planned"} for j in plan["sessions"]}}
            for name in schedule["launch"]:
                launched.append(name)
                receipt["jobs"][name] = {"stage": outcome, "session": hashlib.md5(name.encode()).hexdigest()}
            smoke.save_receipt(path, receipt, initial=True)
            if outcome != "dispatched":
                raise smoke.Stop("synthetic failure")

        def answer(prompt):
            return prompt.split("(")[-1].split(")")[0]

        args = types.SimpleNamespace(apply=apply, permission_mode=None, failures=None)
        with mock.patch.dict(os.environ, {"HOME": str(self.dir)}), \
                mock.patch.object(smoke, "open_queue", lambda: (queue, self.store)), \
                mock.patch.object(smoke, "broker", broker), mock.patch.object(smoke, "batch_apply", batch_apply), \
                mock.patch.object(smoke, "utc_now", lambda: NOW), mock.patch("builtins.input", answer), \
                mock.patch.object(smoke.sys.stdin, "isatty", lambda: True), \
                contextlib.redirect_stdout(io.StringIO()):
            smoke.queue_main(args, {"repositories": {"RayzorDuff/RootedOps": {
                "accounts": ["ai-rooted"], "capabilities": ["read"]}}}, "/home/w", "host", "agent",
                {"_admission": "enforced"}, None)
        return launched

    def test_the_launcher_previews_dispatches_once_and_keeps_deferred_work(self):
        self.add("one", job("a"), job("b"))
        self.assertEqual(self.run_queue(apply=False), [])
        self.assertEqual(self.keys(), ["one/a", "one/b"])
        launched = self.run_queue(decide=lambda name: "defer" if name == "cli-one-b" else "admit")
        self.assertEqual(launched, ["one-a"])
        self.assertEqual((self.state("one/a"), self.state("one/b")), ("dispatched", "pending"))
        self.assertEqual(self.run_queue(), ["one-b"])
        with self.assertRaisesRegex(smoke.Stop, "Nothing queued"):
            self.run_queue()

    def receipts(self):
        return self.dir / ".local/state/rootedops/omnigent-cli"

    def test_queue_receipts_export_like_wave_receipts_and_keep_public_and_private_apart(self):
        self.add("w1-public", job("a"))
        self.add("w2-private", job("b"))
        self.add("w3-public", job("c"))
        self.assertEqual(self.run_queue(), ["w1-public-a", "w3-public-c"])  # the private wave waits its turn
        self.assertEqual(self.keys(), ["w2-private/b"])
        found = reports.select_jobs(self.receipts(), all_public=True)
        self.assertEqual([j["job"] for j in found], ["w1-public-a", "w3-public-c"])
        self.assertEqual(self.run_queue(), ["w2-private-b"])
        private = next(p.stem for p in self.receipts().glob("queue-2*.json"))
        self.assertEqual([j["job"] for j in reports.select_jobs(self.receipts(), wave=private, private=True)],
                         ["w2-private-b"])
        self.assertEqual(len(reports.select_jobs(self.receipts(), all_public=True)), 2)
        for name in ("w1-public", "w2-private", "publicity", "a-public-private"):
            self.assertEqual(smoke.public_wave(name), reports.public_wave(name), name)

    def test_a_failed_launch_is_uncertain_and_not_retried(self):
        self.add("one", job("a"))
        with self.assertRaises(smoke.Stop):
            self.run_queue(outcome="blocked")
        self.assertEqual(self.state("one/a"), "uncertain")
        with self.assertRaisesRegex(smoke.Stop, "Nothing queued"):
            self.run_queue()


if __name__ == "__main__":
    unittest.main()
