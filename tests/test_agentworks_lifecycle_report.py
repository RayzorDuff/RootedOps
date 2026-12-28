import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agentworks_lifecycle_report as tool  # noqa: E402

REPO = "Example/project"


class FakeGitHub:
    repo = REPO

    def __init__(self, items, pulls=()):
        self.items = {i["number"]: i for i in items}
        self.pull_list, self.writes, self.fail_close = list(pulls), [], False

    def open_items(self):
        return [i for i in self.items.values() if i["state"] == "open"]

    def pulls(self):
        return self.pull_list

    def item(self, number):
        return dict(self.items[number])

    def comment(self, number, body):
        self.writes.append(("comment", number))
        self.items[number]["updated_at"] = "after-comment"

    def close(self, number, reason):
        if self.fail_close:
            raise tool.ReportError("network")
        self.writes.append(("close", number, reason))
        self.items[number]["state"] = "closed"


def issue(number, updated="t1"):
    return {"number": number, "title": f"issue {number}", "state": "open", "updated_at": updated}


def entry(number, kind="ready_for_closure", **extra):
    return dict({"number": number, "class": kind, "evidence": ["merged and accepted"], "comment": "Done.",
                 "assessed_updated_at": "t1"}, **extra)


class LifecycleReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def report(self, github, register=None, **kwargs):
        return tool.build_report(github, REPO, register or {}, **kwargs)

    def store(self, phase, accepted):
        path = self.root / "store.db"
        db = sqlite3.connect(path)
        db.executescript("CREATE TABLE lifecycle_assignments (assignment_id, task_id, phase, record);"
                         "CREATE TABLE checkpoints (task_id, seq, verified, record);"
                         "CREATE TABLE attempts (task_id);")
        record = {"project": {"repository": REPO}, "roles": {"primary": 1},
                  "acceptance": {"by": "operator"} if accepted else None}
        db.execute("INSERT INTO lifecycle_assignments VALUES ('a', 'task-1', ?, ?)", (phase, json.dumps(record)))
        db.commit()
        db.close()
        return path

    def test_a_merged_pull_request_alone_is_not_completion(self):
        github = FakeGitHub([issue(1)], [{"number": 9, "title": "Fixes #1", "body": "", "state": "closed",
                                          "merged_at": "x", "merge_commit_sha": "abc", "head": {"sha": "h"}}])
        row = self.report(github)["items"][0]
        self.assertEqual(row["class"], "unassessed")
        self.assertEqual(row["pulls"][0]["state"], "merged")
        with self.assertRaises(tool.ReportError):
            tool.make_plan(self.report(github), [1])

    def test_assignments_decide_without_a_register(self):
        github = FakeGitHub([issue(1)])
        self.assertEqual(self.report(github, store=self.store("running", False))["items"][0]["class"], "active")
        (self.root / "store.db").unlink()
        row = self.report(github, store=self.store("accepted", True))["items"][0]
        self.assertEqual(row["class"], "ready_for_closure")
        self.assertIn("no closing comment", row["blockers"])
        (self.root / "store.db").unlink()
        row = self.report(github, {1: entry(1)}, store=self.store("running", False))["items"][0]
        self.assertIn("an assignment is still open", row["blockers"])

    def test_stale_assessments_and_untransferred_residuals_block_closure(self):
        github = FakeGitHub([issue(1, "t2"), issue(2)])
        report = self.report(github, {1: entry(1), 2: entry(2, residual=["test a reboot"])})
        self.assertEqual(report["items"][0]["class"], "reassess")
        self.assertEqual(report["items"][1]["blockers"], ["residual requirements have no successor"])

    def test_close_needs_the_exact_digest_and_an_unchanged_batch(self):
        github = FakeGitHub([issue(1), issue(2)])
        plan = tool.make_plan(self.report(github, {1: entry(1), 2: entry(2, "duplicate")}), [2, 1])
        receipt = self.root / "receipt.json"
        with self.assertRaises(tool.ReportError):
            tool.close(github, plan, "yes", receipt)
        tampered = json.loads(json.dumps(plan))
        tampered["actions"][0]["comment"] = "something else"
        with self.assertRaises(tool.ReportError):
            tool.close(github, tampered, plan["digest"], receipt)
        github.items[2]["updated_at"] = "new comment arrived"
        with self.assertRaises(tool.ReportError):
            tool.close(github, plan, plan["digest"], receipt)
        self.assertEqual(github.writes, [], "a stale batch writes nothing")

    def test_interrupted_close_resumes_without_a_second_comment(self):
        github = FakeGitHub([issue(1)])
        plan = tool.make_plan(self.report(github, {1: entry(1)}), [1])
        receipt = self.root / "receipt.json"
        github.fail_close = True
        with self.assertRaises(tool.ReportError):
            tool.close(github, plan, plan["digest"], receipt)
        github.fail_close = False
        tool.close(github, plan, plan["digest"], receipt)
        tool.close(github, plan, plan["digest"], receipt)
        self.assertEqual(github.writes, [("comment", 1), ("close", 1, "completed")])
        self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)

    def test_private_output_is_never_written_into_a_checkout(self):
        (self.root / "clone" / ".git").mkdir(parents=True)
        with self.assertRaises(tool.ReportError):
            tool._write(self.root / "clone" / "docs" / "report.json", {})


if __name__ == "__main__":
    unittest.main()
