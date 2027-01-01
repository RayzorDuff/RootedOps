"""Legacy workspace retirement (#344, #332) on synthetic repositories."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agentworks_retirement as ret  # noqa: E402


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@localhost", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class RetirementTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        self.work = self.clone("work")
        self.commit(self.work, "a.txt", "one\n")
        git(self.work, "push", "-q", "origin", "HEAD:main")
        git(self.work, "fetch", "-q")

    def clone(self, name):
        path = self.tmp / name
        subprocess.run(["git", "clone", "-q", str(self.origin), str(path)], check=True, capture_output=True)
        return path

    def test_a_directory_that_cannot_be_read_is_reported_and_kept(self):
        broken = self.tmp / "broken"
        broken.mkdir()
        (broken / ".git").write_text("gitdir: /nonexistent\n")
        records = ret.collect([str(broken), str(self.work)], [], busy=lambda: [])
        self.assertIn("error", records[0])
        self.assertFalse(records[1]["unique"])
        entry = ret.build_plan(records, [], lambda record: None)["entries"][0]
        self.assertEqual((entry["state"], entry["eligible"]), ("retained", False))

    def commit(self, path, name, text):
        (path / name).write_text(text)
        git(path, "add", name)
        git(path, "commit", "-qm", name)

    def look(self, path, references=()):
        return ret.collect([path], list(references), busy=lambda: set())[0]

    def test_squash_merged_and_deleted_branch_counts_as_published(self):
        git(self.work, "checkout", "-qb", "feature")
        self.commit(self.work, "b.txt", "two\n")
        other = self.clone("merger")
        self.commit(other, "b.txt", "two\n")  # the squashed result, under another commit
        git(other, "push", "-q", "origin", "HEAD:main")
        git(self.work, "fetch", "-q")
        record = self.look(self.work)
        self.assertEqual((record["unique"], record["branches"]), (False, {}))

    def test_every_kind_of_unpublished_content_is_found_and_preserved(self):
        git(self.work, "checkout", "-qb", "feature")
        self.commit(self.work, "c.txt", "only here\n")
        (self.work / "a.txt").write_text("edited\n")
        git(self.work, "stash", "-q")
        (self.work / "a.txt").write_text("edited again\n")
        (self.work / "notes").mkdir()
        (self.work / "notes/idea.md").write_text("idea\n")
        record = self.look(self.work)
        self.assertEqual(sorted(record["unpublished"]), ["a.txt", "notes/idea.md"])
        self.assertEqual((list(record["branches"]), record["stashes"]), (["refs/heads/feature"], 1))
        self.assertEqual(ret.build_plan([record], [], lambda r: None)["entries"][0]["state"], "retained")
        out = self.tmp / "kept"
        ret.preserve(record, out)
        kept = next(out.iterdir())
        self.assertTrue({"all.bundle", "unstaged.patch", "stash-0.patch", "files.tar.gz"}
                        <= {p.name for p in kept.iterdir()})
        entry = ret.build_plan([record], [out], lambda r: None)["entries"][0]
        self.assertEqual((entry["state"], entry["eligible"]), ("archived", True))
        (kept / "files.tar.gz").write_bytes(b"damaged")
        self.assertFalse(ret.build_plan([record], [out], lambda r: None)["entries"][0]["eligible"])

    def test_a_clone_without_a_remote_is_judged_against_a_reference(self):
        lonely = self.tmp / "lonely"
        lonely.mkdir()
        git(lonely, "init", "-q", "-b", "main")
        self.commit(lonely, "a.txt", "one\n")
        self.assertTrue(self.look(lonely)["unique"])
        self.assertFalse(self.look(lonely, [self.work])["unique"])

    def test_secrets_are_listed_never_copied_and_block_retirement(self):
        (self.work / ".env").write_text("SYNTHETIC=1\n")
        record = self.look(self.work)
        self.assertEqual((record["withheld"], record["unpublished"]), ([".env"], []))
        entry = ret.build_plan([record], [], lambda r: None)["entries"][0]
        self.assertFalse(entry["eligible"])

    def test_retire_moves_aside_only_what_was_approved_and_unchanged(self):
        second = self.clone("second")
        records = ret.collect([self.work, second], [], busy=lambda: set())
        plan = ret.build_plan(records, [], lambda r: None)
        with self.assertRaisesRegex(ret.RetirementError, "approval"):
            ret.retire(plan, "0" * 16, self.tmp / "retired", [], busy=lambda: set())
        (second / "late.txt").write_text("new work\n")
        receipt = ret.retire(plan, plan["approval"], self.tmp / "retired", [], busy=lambda: set())
        self.assertEqual([m["from"] for m in receipt["moved"]], [str(self.work)])
        self.assertEqual([s["path"] for s in receipt["skipped"]], [str(second)])
        self.assertTrue(second.is_dir())
        self.assertEqual((Path(receipt["moved"][0]["to"]) / "a.txt").read_text(), "one\n")

    def test_linked_worktree_and_installed_files_and_activity(self):
        tree = self.tmp / "tree"
        git(self.work, "worktree", "add", "-q", "-b", "side", str(tree))
        tool = self.tmp / "installed-tool"
        tool.write_text("#!/bin/sh\n")
        records = ret.collect([self.work, tree, tool], [], busy=lambda: {str(tree)})
        entries = {e["path"]: e for e in ret.build_plan(records, [], lambda r: None)["entries"]}
        self.assertEqual(entries[str(tree)]["state"], "active")
        self.assertIn("other worktrees", " ".join(entries[str(self.work)]["blockers"]))
        self.assertEqual(entries[str(tool)]["state"], "retained")
        ret.preserve(records[2], self.tmp / "kept")
        records = ret.collect([tree, tool], [], busy=lambda: set())
        plan = ret.build_plan(records, [self.tmp / "kept"], lambda r: None)
        receipt = ret.retire(plan, plan["approval"], self.tmp / "retired", [], busy=lambda: set())
        self.assertEqual(len(receipt["moved"]), 2, receipt)
        self.assertNotIn(str(tree) + "\n", git(self.work, "worktree", "list", "--porcelain") + "\n")


if __name__ == "__main__":
    unittest.main()
