"""Unit tests for scripts/ai_session_workspace.py using synthetic local repositories only.

These are unit tests: no Omnigent runtime, provider, network or other Linux account is involved.
Cross-account transfer is simulated with two separate workspace roots under one test account.
"""

import concurrent.futures
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ai_session_workspace.py"
spec = importlib.util.spec_from_file_location("ai_session_workspace", SCRIPT)
sw = importlib.util.module_from_spec(spec)
sys.modules["ai_session_workspace"] = sw
spec.loader.exec_module(sw)

IDENT = {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "T",
         "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, env={**os.environ, **IDENT}, check=True, capture_output=True,
                          text=True).stdout.strip()


def make_remote(base, name, files=None):
    """A synthetic 'authorized remote' with two commits and a tag; returns (path, sha1, sha2)."""
    path = Path(base) / f"{name}-remote"
    path.mkdir()
    sh(path, "git", "init", "-q", "-b", "main")
    (path / "README.md").write_text(f"{name} one\n")
    sh(path, "git", "add", "-A")
    sh(path, "git", "commit", "-q", "-m", "one")
    first = sh(path, "git", "rev-parse", "HEAD")
    sh(path, "git", "tag", "v1")
    (path / "README.md").write_text(f"{name} two\n")
    sh(path, "git", "commit", "-qam", "two")
    return path, first, sh(path, "git", "rev-parse", "HEAD")


def policy_for(remotes, forbidden=()):
    return {"kind": sw.POLICY_KIND, "schema_version": 1, "branch_prefix": "omnigent/",
            "forbidden_paths": list(forbidden),
            "repositories": {n: {"url": str(p), "default_branch": "main"} for n, p in remotes.items()},
            "projects": {"demo": {"repositories": list(remotes), "default_repository": next(iter(remotes))}}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sw-test-")
        self.addCleanup(lambda: subprocess.run(["chmod", "-R", "u+rwX", self.tmp]) and shutil.rmtree(self.tmp, True))
        self.remote_a, self.a1, self.a2 = make_remote(self.tmp, "Alpha")
        self.remote_b, self.b1, self.b2 = make_remote(self.tmp, "Beta")
        self.shared = Path(self.tmp) / "shared-project-checkout"
        sh(self.tmp, "git", "clone", "-q", str(self.remote_a), str(self.shared))
        self.policy = policy_for({"Alpha": self.remote_a, "Beta": self.remote_b}, forbidden=[self.shared])
        self.mgr = self.manager("root1")
        os.environ.update(IDENT)

    def manager(self, name, policy=None):
        return sw.Manager(Path(self.tmp) / name, policy or self.policy)

    def prov(self, sid="s1", **kw):
        kw.setdefault("repositories", ["Alpha"])
        kw.setdefault("worker", {"harness": "codex", "model": "m", "host": "h"})
        return self.mgr.provision(sid, "demo", assignment="do the thing", **kw)

    def repo(self, sid="s1", name="Alpha", mgr=None):
        return Path((mgr or self.mgr).session_dir(sid)) / "repositories" / name


class ProvisioningTests(Base):
    def test_layout_independence_and_start_revision(self):
        out = self.prov()
        repo = self.repo()
        self.assertTrue(out["launch_permitted"] and not out["reused"])
        self.assertEqual(sh(repo, "git", "rev-parse", "HEAD"), self.a2)
        self.assertEqual(sh(repo, "git", "branch", "--show-current"), "omnigent/s1")
        self.assertTrue((repo / ".git").is_dir())
        self.assertFalse((repo / ".git/objects/info/alternates").exists())
        self.assertEqual(sh(repo, "git", "config", "--get", "remote.origin.url"), str(self.remote_a))
        sdir = self.mgr.session_dir("s1")
        for name in ("workspace.json", "assignment.md", "evidence", "artifacts", "repositories"):
            self.assertTrue((sdir / name).exists(), name)
        self.assertEqual((sdir / "assignment.md").read_text(), "do the thing")
        self.assertTrue((self.mgr.cache_dir("Alpha") / "HEAD").exists())
        self.assertFalse((self.mgr.cache_dir("Alpha") / "refs/heads/omnigent").exists())
        self.assertEqual(sh(self.mgr.cache_dir("Alpha"), "git", "rev-parse", "--is-bare-repository"), "true")
        record = self.mgr.load("s1")
        self.assertEqual(record["worker"]["harness"], "codex")
        self.assertEqual(record["repositories"][0]["start_revision"], self.a2)
        self.assertEqual(os.stat(sdir).st_mode & 0o777, 0o700)

    def test_cache_stays_pristine_and_independent_of_clone(self):
        self.prov()
        repo = self.repo()
        (repo / "x.txt").write_text("x")
        sh(repo, "git", "add", "x.txt")
        sh(repo, "git", "commit", "-qm", "work")
        cache = self.mgr.cache_dir("Alpha")
        self.assertEqual(sh(cache, "git", "for-each-ref", "--format=%(refname)", "refs/heads"), "refs/heads/main")
        shutil.rmtree(cache)  # clone remains fully usable without the cache
        self.assertTrue(sh(repo, "git", "log", "--oneline"))
        sh(repo, "git", "fsck", "--no-dangling")

    def test_historical_revisions(self):
        self.prov("old", revisions={"Alpha": self.a1})
        self.assertEqual(sh(self.repo("old"), "git", "rev-parse", "HEAD"), self.a1)
        self.prov("tag", revisions={"Alpha": "v1"})
        self.assertEqual(sh(self.repo("tag"), "git", "rev-parse", "HEAD"), self.a1)
        self.prov("br", revisions={"Alpha": "origin/main"})
        self.assertEqual(sh(self.repo("br"), "git", "rev-parse", "HEAD"), self.a2)

    def test_resolves_against_current_remote_not_stale_cache(self):
        self.prov("first")
        (self.remote_a / "new.txt").write_text("n")
        sh(self.remote_a, "git", "add", "-A")
        sh(self.remote_a, "git", "commit", "-qm", "three")
        a3 = sh(self.remote_a, "git", "rev-parse", "HEAD")
        self.prov("second")
        self.assertEqual(sh(self.repo("second"), "git", "rev-parse", "HEAD"), a3)
        self.assertEqual(sh(self.repo("first"), "git", "rev-parse", "HEAD"), self.a2)

    def test_bad_revisions_fail_closed(self):
        for rev, code in (("nope", "revision_not_found"), (self.a1[:8], "revision_ambiguous"),
                          ("f" * 40, "revision_not_found")):
            with self.assertRaises(sw.SessionWorkspaceError) as cm:
                self.prov("bad", revisions={"Alpha": rev})
            self.assertEqual(cm.exception.code, code)
            self.assertFalse(self.mgr.session_dir("bad").exists())

    def test_unreachable_commit_in_cache_is_refused(self):
        self.prov("x")
        cache = self.mgr.cache_dir("Alpha")
        orphan = sh(cache, "git", "commit-tree", "-m", "orphan", sh(cache, "git", "rev-parse", "main^{tree}"))
        with self.assertRaises(sw.SessionWorkspaceError) as cm:
            self.prov("y", revisions={"Alpha": orphan})
        self.assertEqual(cm.exception.code, "revision_not_on_remote")

    def test_unreachable_remote_fails_closed_without_fallback(self):
        policy = policy_for({"Alpha": Path(self.tmp) / "does-not-exist"})
        mgr = self.manager("root-bad", policy)
        with self.assertRaises(sw.SessionWorkspaceError):
            mgr.provision("s", "demo")
        self.assertEqual(list((mgr.root / "sessions").iterdir()), [])

    def test_idempotent_and_conflicting_requests(self):
        first = self.prov()
        again = self.prov()
        self.assertTrue(again["reused"])
        self.assertEqual(first["launch_directory"], again["launch_directory"])
        with self.assertRaises(sw.SessionWorkspaceError) as cm:
            self.prov(revisions={"Alpha": self.a1})
        self.assertEqual(cm.exception.code, "session_exists_conflict")

    def test_concurrent_distinct_sessions_are_independent(self):
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            results = list(pool.map(lambda i: self.prov(f"c{i}"), range(6)))
        self.assertTrue(all(r["launch_permitted"] for r in results))
        paths = {r["launch_directory"] for r in results}
        self.assertEqual(len(paths), 6)
        inodes = {os.stat(self.repo(f"c{i}") / ".git").st_ino for i in range(6)}
        self.assertEqual(len(inodes), 6)
        self.assertEqual(len(self.mgr.inventory()["sessions"]), 6)

    def test_concurrent_same_session_creates_one_workspace(self):
        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            results = list(pool.map(lambda _: self.prov("same"), range(5)))
        self.assertEqual(sum(1 for r in results if not r["reused"]), 1)
        self.assertEqual(len({r["launch_directory"] for r in results}), 1)

    def test_interrupted_provisioning_leaves_no_workspace_and_is_retryable(self):
        self.mgr._fault = "after_clone"
        with self.assertRaises(sw.SessionWorkspaceError):
            self.prov("f")
        self.assertFalse(self.mgr.session_dir("f").exists())
        self.assertEqual([p.name for p in (self.mgr.root / "sessions").iterdir()], [])
        self.mgr._fault = None
        stale = self.mgr.root / "sessions" / ".staging-f-dead"
        stale.mkdir()
        inv = self.mgr.inventory()
        self.assertEqual(inv["problems"][0]["code"], "interrupted_provisioning")
        self.assertTrue(self.prov("f")["launch_permitted"])
        self.assertFalse(stale.exists())

    def test_multi_repository_and_add_repo(self):
        out = self.prov("m", repositories=["Alpha", "Beta"], revisions={"Beta": self.b1})
        self.assertEqual({r["name"] for r in out["repositories"]}, {"Alpha", "Beta"})
        self.assertEqual(sh(self.repo("m", "Beta"), "git", "rev-parse", "HEAD"), self.b1)
        self.prov("one")
        added = self.mgr.add_repository("one", "Beta")
        self.assertTrue(added["added"])
        self.assertEqual(sh(self.repo("one", "Beta"), "git", "rev-parse", "HEAD"), self.b2)
        self.assertFalse(self.mgr.add_repository("one", "Beta")["added"])
        self.assertEqual(len(self.mgr.load("one")["repositories"]), 2)

    def test_unauthorized_repository_refused(self):
        policy = self.policy
        policy["repositories"]["Gamma"] = {"url": str(self.remote_a)}
        policy["projects"]["other"] = {"repositories": ["Gamma"]}
        mgr = self.manager("rootg", policy)
        with self.assertRaises(sw.SessionWorkspaceError) as cm:
            mgr.provision("g", "demo", repositories=["Gamma"])
        self.assertEqual(cm.exception.code, "repository_not_authorized")
        self.prov("a")
        with self.assertRaises(sw.SessionWorkspaceError):
            self.mgr.add_repository("a", "Gamma")

    def test_policy_rejects_credentialed_url_and_bad_names(self):
        bad = policy_for({"Alpha": self.remote_a})
        bad["repositories"]["Alpha"]["url"] = "https://user:token@example.invalid/x.git"
        path = Path(self.tmp) / "bad.json"
        path.write_text(json.dumps(bad))
        with self.assertRaises(sw.SessionWorkspaceError):
            sw.load_policy(path)
        for name in ("../x", "a/b", "", ".x", "a..b"):
            with self.assertRaises(sw.SessionWorkspaceError):
                self.mgr.session_dir(name)

    def test_existing_branch_on_remote_refused(self):
        sh(self.remote_a, "git", "branch", "omnigent/taken")
        with self.assertRaises(sw.SessionWorkspaceError) as cm:
            self.prov("taken")
        self.assertEqual(cm.exception.code, "branch_exists_on_remote")


class VerificationTests(Base):
    def test_cwd_must_be_inside_session_workspace(self):
        self.prov()
        ok = self.mgr.verify("s1", cwd=str(self.repo()))
        self.assertTrue(ok["ok"])
        for cwd, code in ((str(self.shared), "shared_project_checkout"),
                          (str(self.mgr.cache_dir("Alpha")), "repository_cache"),
                          (self.tmp, "cwd_outside_workspace"), (None, "cwd_not_supplied")):
            res = self.mgr.verify("s1", cwd=cwd)
            self.assertFalse(res["ok"])
            self.assertIn(code, [p["code"] for p in res["problems"]])

    def test_live_process_cwd_and_session_json(self):
        self.prov()
        proc = subprocess.Popen(["sleep", "30"], cwd=self.repo())
        self.addCleanup(lambda: (proc.kill(), proc.wait()))
        self.assertTrue(self.mgr.verify("s1", pid=proc.pid)["ok"])
        wrong = subprocess.Popen(["sleep", "30"], cwd=self.shared)
        self.addCleanup(lambda: (wrong.kill(), wrong.wait()))
        self.assertFalse(self.mgr.verify("s1", pid=wrong.pid)["ok"])
        js = Path(self.tmp) / "session.json"
        js.write_text(json.dumps({"workspace": str(self.shared)}))
        self.assertFalse(self.mgr.verify("s1", session_json=str(js))["ok"])
        js.write_text(json.dumps({"workspace": str(self.repo())}))
        self.assertTrue(self.mgr.verify("s1", session_json=str(js))["ok"])

    def test_detects_tampering_and_lost_independence(self):
        self.prov()
        repo = self.repo()
        sh(repo, "git", "remote", "set-url", "origin", "https://example.invalid/other.git")
        res = self.mgr.verify("s1", cwd=str(repo))
        self.assertIn("remote_changed", [p["code"] for p in res["problems"]])
        sh(repo, "git", "remote", "set-url", "origin", str(self.remote_a))
        (repo / ".git/objects/info").mkdir(exist_ok=True)
        (repo / ".git/objects/info/alternates").write_text(str(self.shared / ".git/objects"))
        self.assertIn("shared_objects", [p["code"] for p in self.mgr.verify("s1", cwd=str(repo))["problems"]])
        (repo / ".git/objects/info/alternates").unlink()
        rec_path = self.mgr.session_dir("s1") / "workspace.json"
        data = json.loads(rec_path.read_text())
        data["repositories"][0]["start_revision"] = self.a1
        rec_path.write_text(json.dumps(data))
        with self.assertRaises(sw.SessionWorkspaceError) as cm:
            self.mgr.verify("s1", cwd=str(repo))
        self.assertEqual(cm.exception.code, "record_tampered")

    def test_shared_checkout_policy_blocks_provisioning_overlap(self):
        policy = dict(self.policy, forbidden_paths=[str(self.mgr.root / "sessions")])
        mgr = sw.Manager(self.mgr.root, policy)
        out = mgr.provision("ov", "demo")
        self.assertFalse(out["launch_permitted"])


class LifecycleTests(Base):
    def test_resume_uses_existing_workspace_and_state_machine(self):
        self.prov()
        (self.repo() / "wip.txt").write_text("wip")
        res = self.mgr.resume("s1")
        self.assertEqual(res["state"], "active")
        self.assertTrue((self.repo() / "wip.txt").exists())
        self.mgr.set_state("s1", "interrupted")
        self.assertEqual(self.mgr.resume("s1")["launch_directory"], str(self.repo()))
        with self.assertRaises(sw.SessionWorkspaceError):
            self.mgr.set_state("s1", "in_review")
        with self.assertRaises(sw.SessionWorkspaceError):
            self.mgr.set_state("s1", "bogus")
        self.assertEqual([h["to"] for h in self.mgr.load("s1")["state_history"]],
                         ["provisioned", "active", "interrupted", "active"])

    def test_fork_requires_explicit_checkpoint_and_is_independent(self):
        self.prov()
        repo = self.repo()
        (repo / "a.txt").write_text("a")
        sh(repo, "git", "add", "a.txt")
        sh(repo, "git", "commit", "-qm", "c1")
        c1 = sh(repo, "git", "rev-parse", "HEAD")
        (repo / "b.txt").write_text("b")
        sh(repo, "git", "add", "b.txt")
        sh(repo, "git", "commit", "-qm", "c2")
        c2 = sh(repo, "git", "rev-parse", "HEAD")
        with self.assertRaises(sw.SessionWorkspaceError) as cm:
            self.mgr.fork("s1", "f1", {})
        self.assertEqual(cm.exception.code, "checkpoint_required")
        with self.assertRaises(sw.SessionWorkspaceError):
            self.mgr.fork("s1", "f1", {"Alpha": "abc"})
        out = self.mgr.fork("s1", "f1", {"Alpha": c1})
        fork = self.repo("f1")
        self.assertTrue(out["launch_permitted"])
        self.assertEqual(sh(fork, "git", "rev-parse", "HEAD"), c1)
        self.assertTrue((fork / "a.txt").exists() and not (fork / "b.txt").exists())
        self.assertNotEqual(os.stat(fork / ".git").st_ino, os.stat(repo / ".git").st_ino)
        self.assertEqual(self.mgr.load("f1")["fork_of"]["session"], "s1")
        self.assertEqual(sh(fork, "git", "branch", "--show-current"), "omnigent/f1")
        self.assertEqual(sh(repo, "git", "rev-parse", "HEAD"), c2)
        self.assertTrue((repo / "b.txt").exists())

    def test_evidence_is_collected_from_git_not_worker_narrative(self):
        self.prov()
        repo = self.repo()
        (repo / "README.md").write_text("changed")
        (repo / "new.txt").write_text("new")
        sh(repo, "git", "commit", "-qam", "edit")
        (repo / "dirty.txt").write_text("d")
        check = self.mgr.run_check("s1", "Alpha", [sys.executable, "-c", "print('tests ok')"])
        self.assertEqual(check["exit_code"], 0)
        ev = self.mgr.evidence("s1")
        r = ev["repositories"][0]
        self.assertEqual(r["starting_revision"], self.a2)
        self.assertNotEqual(r["current_revision"], self.a2)
        self.assertEqual(r["changed_files"], ["M\tREADME.md"])
        self.assertIn("dirty.txt", r["untracked_files"])
        self.assertEqual(r["publication"], "unpublished_commits")
        self.assertTrue(any(f["file"].endswith("checks.jsonl") for f in ev["test_and_check_files"]))
        self.assertTrue((self.mgr.session_dir("s1") / ev["file"]).exists())

    def test_inventory_reports_operator_fields(self):
        self.prov("inv")
        (self.repo("inv") / "u.txt").write_text("u")
        s = self.mgr.inventory()["sessions"][0]
        self.assertEqual((s["session_id"], s["project"], s["state"]), ("inv", "demo", "provisioned"))
        self.assertTrue(s["dirty"])
        self.assertEqual(s["publication"], "dirty")
        self.assertGreater(s["disk_bytes"], 0)
        self.assertEqual(s["worker"]["harness"], "codex")
        self.assertEqual(s["repositories"][0]["start_revision"], self.a2)
        self.assertIsNotNone(s["last_activity"])
        self.assertEqual(s["archives"], [])

    def test_pushed_branch_counts_as_published(self):
        self.prov()
        repo = self.repo()
        sh(self.remote_a, "git", "config", "receive.denyCurrentBranch", "ignore")
        (repo / "p.txt").write_text("p")
        sh(repo, "git", "add", "p.txt")
        sh(repo, "git", "commit", "-qm", "p")
        self.assertEqual(self.mgr.session_summary("s1")["publication"], "unpublished_commits")
        sh(repo, "git", "push", "-q", "origin", "omnigent/s1")
        self.assertEqual(self.mgr.session_summary("s1")["publication"], "published")


class ArchiveDeleteTests(Base):
    def make(self):
        self.prov()
        repo = self.repo()
        (repo / "w.txt").write_text("work")
        sh(repo, "git", "add", "w.txt")
        sh(repo, "git", "commit", "-qm", "work")
        (repo / "scratch.txt").write_text("scratch")
        (self.mgr.session_dir("s1") / "artifacts" / "out.log").write_text("log")
        self.mgr.set_state("s1", "interrupted")
        return repo

    def test_delete_blocked_then_authorized_never_touches_cache(self):
        self.make()
        plan = self.mgr.delete("s1")
        codes = {b["code"] for b in plan["data_loss_blockers"]}
        self.assertEqual(codes, {"unpublished_commits", "untracked_files", "unreviewed_artifacts"})
        self.assertFalse(plan["applied"])
        with self.assertRaises(sw.SessionWorkspaceError) as cm:
            self.mgr.delete("s1", apply=True)
        self.assertEqual(cm.exception.code, "delete_not_authorized")
        with self.assertRaises(sw.SessionWorkspaceError):
            self.mgr.delete("s1", apply=True, authorization="delete:s1:0000")
        self.assertTrue(self.mgr.session_dir("s1").exists())
        done = self.mgr.delete("s1", apply=True, authorization=plan["authorization_token"])
        self.assertTrue(done["applied"])
        self.assertFalse(self.mgr.session_dir("s1").exists())
        self.assertTrue(self.mgr.cache_dir("Alpha").exists())
        self.assertTrue(list((self.mgr.root / "archive" / "tombstones").glob("s1-*.json")))

    def test_token_is_bound_to_observed_state(self):
        self.make()
        token = self.mgr.delete("s1")["authorization_token"]
        (self.repo() / "more.txt").write_text("changed after review")
        with self.assertRaises(sw.SessionWorkspaceError):
            self.mgr.delete("s1", apply=True, authorization=token)

    def test_reviewed_artifacts_no_longer_block(self):
        self.prov()
        (self.mgr.session_dir("s1") / "artifacts" / "r.txt").write_text("r")
        self.assertIn("unreviewed_artifacts", [b["code"] for b in self.mgr.delete("s1")["data_loss_blockers"]])
        self.mgr.review_artifacts("s1", "looked at it")
        self.assertEqual(self.mgr.delete("s1")["data_loss_blockers"], [])
        (self.mgr.session_dir("s1") / "artifacts" / "r.txt").write_text("changed")
        self.assertIn("unreviewed_artifacts", [b["code"] for b in self.mgr.delete("s1")["data_loss_blockers"]])

    def test_active_session_cannot_be_deleted_or_archived(self):
        self.prov()
        self.mgr.resume("s1")
        with self.assertRaises(sw.SessionWorkspaceError):
            self.mgr.delete("s1", apply=True)
        with self.assertRaises(sw.SessionWorkspaceError):
            self.mgr.archive("s1")

    def test_process_in_workspace_blocks_deletion(self):
        self.prov()
        proc = subprocess.Popen(["sleep", "30"], cwd=self.repo())
        self.addCleanup(lambda: (proc.kill(), proc.wait()))
        plan = self.mgr.delete("s1")
        self.assertIn("workspace_in_use", [b["code"] for b in plan["hard_blockers"]])

    def test_archive_verify_delete_restore_roundtrip(self):
        repo = self.make()
        head = sh(repo, "git", "rev-parse", "HEAD")
        out = self.mgr.archive("s1")
        self.assertEqual(self.mgr.load("s1")["state"], "archived")
        tar = Path(out["archive"]).name
        self.assertTrue(self.mgr.verify_archive("s1", tar))
        plan = self.mgr.delete("s1")
        self.assertTrue(plan["waived_by_verified_archive"])
        self.assertTrue(self.mgr.delete("s1", apply=True)["applied"])
        res = self.mgr.restore("s1", tar)
        self.assertTrue(res["state_digest_matches_archive"])
        self.assertEqual(self.mgr.load("s1")["state"], "interrupted")
        self.assertEqual(sh(repo, "git", "rev-parse", "HEAD"), head)
        self.assertEqual((repo / "scratch.txt").read_text(), "scratch")
        self.assertTrue(self.mgr.verify("s1", cwd=str(repo))["ok"])
        with self.assertRaises(sw.SessionWorkspaceError) as cm:
            self.mgr.restore("s1", tar)
        self.assertEqual(cm.exception.code, "restore_target_exists")

    def test_corrupt_archive_detected_and_not_trusted_for_delete(self):
        self.make()
        out = self.mgr.archive("s1")
        tar = Path(out["archive"])
        with open(tar, "r+b") as fh:
            fh.seek(2000)
            fh.write(b"corrupt!")
        self.assertFalse(self.mgr.list_archives("s1")[0]["verified"])
        with self.assertRaises(sw.SessionWorkspaceError):
            self.mgr.verify_archive("s1", tar.name)
        with self.assertRaises(sw.SessionWorkspaceError):
            self.mgr.restore("s1", tar.name)
        self.assertFalse(self.mgr.delete("s1")["waived_by_verified_archive"])

    def test_archive_after_change_does_not_waive_new_work(self):
        self.make()
        self.mgr.archive("s1")
        (self.repo() / "late.txt").write_text("late")
        plan = self.mgr.delete("s1")
        self.assertFalse(plan["waived_by_verified_archive"])

    def test_archive_member_traversal_is_rejected(self):
        import io
        import tarfile
        self.prov()
        adir = self.mgr.root / "archive" / "evil"
        adir.mkdir()
        tar = adir / "evil-1.tar"
        with tarfile.open(tar, "w") as tf:
            info = tarfile.TarInfo("evil/../../escape.txt")
            info.size = 1
            tf.addfile(info, io.BytesIO(b"x"))
        man = sw.seal({"kind": sw.ARCHIVE_KIND, "archive_file": tar.name, "archive_sha256": sw.file_sha256(tar),
                       "entries": []})
        (adir / "evil-1.manifest.json").write_text(json.dumps(man))
        with self.assertRaises(sw.SessionWorkspaceError) as cm:
            self.mgr.restore("evil", "evil-1.tar")
        self.assertEqual(cm.exception.code, "archive_unsafe")
        self.assertFalse((self.mgr.root / "escape.txt").exists())


class RecoveryTests(Base):
    def work(self):
        self.prov()
        repo = self.repo()
        (repo / "committed.txt").write_text("c")
        sh(repo, "git", "add", "committed.txt")
        sh(repo, "git", "commit", "-qm", "local commit")
        (repo / "README.md").write_text("unstaged edit\n")
        (repo / "staged.txt").write_text("s")
        sh(repo, "git", "add", "staged.txt")
        (repo / "notes.txt").write_text("reviewed note")
        (repo / "other.txt").write_text("unreviewed")
        (repo / ".env").write_text("TOKEN=abc")
        (repo / "key.txt").write_text("-----BEGIN RSA PRIVATE KEY-----\nxx\n")
        (self.mgr.session_dir("s1") / "evidence" / "notes.md").write_text("continuation notes")
        (self.mgr.session_dir("s1") / "evidence" / "auth.json").write_text("{}")
        (self.mgr.session_dir("s1") / "evidence" / "leak.txt").write_text("sk-or-v1-" + "a" * 40)
        self.mgr.set_state("s1", "interrupted")
        return repo

    def export(self, **kw):
        out = Path(self.tmp) / "export"
        kw.setdefault("include_untracked", {"Alpha": {"notes.txt"}})
        return out, self.mgr.recover_export("s1", out, **kw)

    def test_export_without_worker_cooperation_and_cross_account_import(self):
        repo = self.work()
        before = sh(repo, "git", "status", "--porcelain"), sh(repo, "git", "rev-parse", "HEAD")
        out, res = self.export()
        self.assertFalse(res["source_workspace_modified"])
        self.assertEqual((sh(repo, "git", "status", "--porcelain"), sh(repo, "git", "rev-parse", "HEAD")), before)
        self.assertEqual(self.mgr.load("s1")["state"], "recovering")
        man = json.loads((out / "manifest.json").read_text())
        exported = {f["path"] for f in man["files"]}
        self.assertIn("repositories/Alpha/untracked/notes.txt", exported)
        self.assertFalse([p for p in exported if any(s in p for s in (".env", "key.txt", "auth.json", "leak.txt", "other.txt"))])
        self.assertTrue({"evidence/auth.json", "evidence/leak.txt"} <= set(man["evidence_files_skipped"]))
        self.assertIn("evidence/notes.md", exported)
        left = {u["path"]: u["sensitive"] for u in man["repositories"][0]["untracked_left_in_source"]}
        self.assertEqual(left, {".env": True, "key.txt": True, "other.txt": False})
        self.assertFalse(man["credentials_transferred"])
        # destination "account": a separate root; the operator transfers the export
        dest = self.manager("root2")
        moved = Path(self.tmp) / "moved"
        shutil.copytree(out, moved)
        res2 = dest.recover_import(moved, "d1", worker={"harness": "codex", "model": "m"})
        self.assertTrue(res2["imported"] and res2["verified_diff_digests"])
        drepo = Path(dest.session_dir("d1")) / "repositories" / "Alpha"
        self.assertEqual(sh(drepo, "git", "rev-parse", "HEAD"), man["repositories"][0]["head_revision"])
        self.assertEqual((drepo / "README.md").read_text(), "unstaged edit\n")
        self.assertEqual(sh(drepo, "git", "diff", "--cached", "--name-only"), "staged.txt")
        self.assertEqual((drepo / "notes.txt").read_text(), "reviewed note")
        for name in (".env", "key.txt", "other.txt"):
            self.assertFalse((drepo / name).exists(), name)
        self.assertTrue(dest.verify("d1", cwd=str(drepo))["ok"])
        self.assertTrue((repo / ".env").exists())  # original untouched
        self.assertEqual(dest.load("d1")["state"], "interrupted")
        again = dest.recover_import(moved, "d1")
        self.assertTrue(again["already_imported"])
        self.assertEqual(self.mgr.recover_confirm("s1")["original_preserved"], True)

    def test_active_worker_requires_explicit_attestation_and_stable_snapshot(self):
        self.work()
        self.mgr.set_state("s1", "active")
        with self.assertRaises(sw.SessionWorkspaceError) as cm:
            self.export()
        self.assertEqual(cm.exception.code, "worker_possibly_active")
        self.assertFalse((Path(self.tmp) / "export").exists())
        proc = subprocess.Popen(["sleep", "30"], cwd=self.repo())
        self.addCleanup(lambda: (proc.kill(), proc.wait()))
        self.mgr.set_state("s1", "interrupted")
        with self.assertRaises(sw.SessionWorkspaceError):
            self.export()
        out, res = self.export(attest_quiescent="worker host powered off", settle_seconds=0.05)
        self.assertTrue(json.loads((out / "manifest.json").read_text())["quiescence"]["attestation"])

    def test_sensitive_selection_and_dirty_inventory_refused(self):
        self.work()
        with self.assertRaises(sw.SessionWorkspaceError) as cm:
            self.export(include_untracked={"Alpha": {".env"}})
        self.assertEqual(cm.exception.code, "sensitive_file_refused")

    def test_tampered_or_sensitive_export_rejected_at_destination(self):
        self.work()
        out, _ = self.export()
        dest = self.manager("root2")
        (out / "repositories/Alpha/unstaged.patch").write_text("tampered")
        with self.assertRaises(sw.SessionWorkspaceError) as cm:
            dest.recover_import(out, "t1")
        self.assertEqual(cm.exception.code, "export_corrupt")
        self.assertFalse(dest.session_dir("t1").exists())
        os.chmod(out, 0o777)
        with self.assertRaises(sw.SessionWorkspaceError) as cm:
            dest.recover_import(out, "t1")
        self.assertEqual(cm.exception.code, "export_unsafe")

    def test_recovery_is_not_a_publication(self):
        repo = self.work()
        self.export()
        self.assertEqual(sh(self.remote_a, "git", "branch", "--list", "omnigent/*"), "")
        self.assertEqual(self.mgr.session_summary("s1")["recovery"], "exported")
        self.assertEqual(sh(repo, "git", "branch", "--show-current"), "omnigent/s1")

    def test_recover_import_interrupted_midway_is_not_left_half_provisioned_only_if_provision_fails(self):
        self.work()
        out, _ = self.export()
        dest = self.manager("root2")
        dest._fault = "after_clone"
        with self.assertRaises(sw.SessionWorkspaceError):
            dest.recover_import(out, "i1")
        self.assertFalse(dest.session_dir("i1").exists())
        dest._fault = None
        self.assertTrue(dest.recover_import(out, "i1")["imported"])


class CliTests(Base):
    def test_cli_provision_verify_inventory(self):
        policy = Path(self.tmp) / "policy.json"
        policy.write_text(json.dumps(self.policy, default=str))
        base = [sys.executable, str(SCRIPT), "--root", str(self.mgr.root), "--policy", str(policy)]
        run = lambda *a: subprocess.run([*base, *a], capture_output=True, text=True, env={**os.environ, **IDENT})  # noqa: E731
        res = run("provision", "--session-id", "cli1", "--project", "demo", "--harness", "claude", "--model", "x")
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        out = json.loads(res.stdout)
        self.assertTrue(out["launch_permitted"])
        bad = run("verify", "--session-id", "cli1", "--cwd", str(self.shared))
        self.assertEqual(bad.returncode, 0)  # verify reports ok=false in JSON
        self.assertFalse(json.loads(bad.stdout)["ok"])
        err = run("provision", "--session-id", "cli2", "--project", "demo", "--revision", "Alpha=nope")
        self.assertEqual(err.returncode, 1)
        self.assertEqual(json.loads(err.stdout)["error"], "revision_not_found")
        inv = json.loads(run("inventory").stdout)
        self.assertEqual([s["session_id"] for s in inv["sessions"]], ["cli1"])


if __name__ == "__main__":
    unittest.main()
