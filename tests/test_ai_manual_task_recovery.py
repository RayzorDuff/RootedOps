"""Synthetic regression tests for manual recovery of unregistered native tasks (#216, #212).

Every test uses disposable Git repositories with a local bare origin. Account
names are passed explicitly: a source account ("ai-dank") checkpoints and
publishes, a destination account ("ai-rooted") provisions. The real process
UID is the same, so these tests cover the account-binding rules, not
operating-system isolation; the cross-account permission case is simulated
with an unreadable directory and an injected owner UID.

The scenarios include those met in the observed 2026-12-19 recovery: no Git
author identity, literal placeholders in workspace and branch arguments,
commands relying on a failed directory change, the expected permission denial
on the private source workspace, and a clone that succeeded followed by a
failed fetch, leaving a partial destination that must be resumable.
"""

import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


mr = _load("ai_manual_task_recovery", ROOT / "scripts" / "ai_manual_task_recovery.py")
SOURCE, DEST = "ai-dank", "ai-rooted"
TASK = "issue-216"
RECOVERY_BRANCH = "recovery/216-agy-20261219T195137Z"
CONTINUATION = "continuation/216-agy-recovery"
IDENT = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@invalid", "GIT_COMMITTER_NAME": "t",
         "GIT_COMMITTER_EMAIL": "t@invalid"}


def sh(cwd, *args, check=True):
    env = dict(os.environ, **IDENT)
    return subprocess.run(["git", "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false", *args], cwd=cwd,
                          env=env, check=check, capture_output=True, text=True)


def out(cwd, *args):
    return sh(cwd, *args).stdout.strip()


def authorization(actions, *, destination=None, identity=None, task=TASK, account=SOURCE, minutes=60, **extra):
    auth = {"kind": "rootedops.recovery_authorization", "authorization_id": "auth-manual-1", "operator": "operator",
            "approval_ref": "issue-216#manual-recovery", "task_id": task, "linux_account": account,
            "actions": list(actions),
            "expires_at": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=minutes)).isoformat()}
    if destination:
        auth["destination_account"] = destination
    if identity:
        auth["local_git_identity"] = identity
    auth.update(extra)
    return auth


class ManualRecoveryBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.base = base
        # Hermetic Git: no system or global configuration, so no author identity exists by default.
        empty = base / "gitconfig"
        empty.write_text("")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_AUTHOR", "GIT_COMMITTER"))}
        env.update(GIT_CONFIG_GLOBAL=str(empty), GIT_CONFIG_NOSYSTEM="1")
        self.env_patch = patch.dict(os.environ, env, clear=True)
        self.env_patch.start()
        self.global_config = empty
        self.origin = base / "origin.git"
        sh(base, "init", "--bare", str(self.origin))
        self.url = f"file://{self.origin}"
        seed = base / "seed"
        sh(base, "clone", self.url, str(seed))
        (seed / "app.py").write_text("print('v1')\n")
        (seed / "config.env.example").write_text("TOKEN=\n")
        (seed / ".gitignore").write_text("*.log\n")
        sh(seed, "add", ".")
        sh(seed, "commit", "-m", "base")
        sh(seed, "push", "origin", "HEAD:refs/heads/main")
        sh(seed, "push", "origin", "HEAD:refs/heads/feature/216-web")
        self.source = base / "source-home" / "RootedOps-216"
        self.source.parent.mkdir()
        sh(base, "clone", "-b", "feature/216-web", self.url, str(self.source))
        self.root = base / "source-home" / "recovery"
        self.dest_parent = base / "dest-home" / "worktrees"
        self.dest_parent.mkdir(parents=True)
        self.dest = str(self.dest_parent / "issue-216-recovery")
        self.receipt_copy = base / "dest-home" / "receipt.json"

    def tearDown(self):
        self.env_patch.stop()
        for p in self.base.rglob("*"):
            with contextlib.suppress(OSError):
                if p.is_dir() and not p.is_symlink():
                    p.chmod(0o700)
        self.tmp.cleanup()

    # -- scenario helpers ----------------------------------------------------

    def interrupted_work(self):
        """Committed-but-unpublished merge, staged and unstaged edits, one reviewed untracked probe."""
        s = str(self.source)
        sh(s, "switch", "-c", "side")
        (self.source / "side.py").write_text("side\n")
        sh(s, "add", "side.py")
        sh(s, "commit", "-m", "side")
        sh(s, "switch", "feature/216-web")
        sh(s, "merge", "--no-ff", "-m", "Merge side", "side")  # unpublished merge, like d8a5f9b
        (self.source / "app.py").write_text("print('v2')\n")
        sh(s, "add", "app.py")
        (self.source / "app.py").write_text("print('v3')\n")  # staged and further unstaged
        (self.source / "tests").mkdir()
        (self.source / "tests" / "probe.py").write_text("probe\n")
        (self.source / "scratch.txt").write_text("notes\n")
        (self.source / "debug.log").write_text("ignored\n")

    def state(self):
        s = str(self.source)
        index = out(s, "ls-files", "--stage")  # staged entries (raw index bytes change with racy-Git smudging)
        return (out(s, "rev-parse", "HEAD"), out(s, "symbolic-ref", "HEAD"),
                sh(s, "status", "--porcelain=v1", "--untracked-files=all").stdout, index,
                out(s, "for-each-ref", "refs/heads"))

    def checkpoint(self, **kw):
        args = dict(task_id=TASK, harness="antigravity-native", session_id="conv-6073a3ac",
                    recovery_branch=RECOVERY_BRANCH, session_status="idle",
                    include_untracked=["tests/probe.py"], leave_untracked=["scratch.txt"],
                    objectives=["Complete F1, F2 and F3"], remaining=["Run make validate"],
                    uncertain_effects=[], recovery_root=self.root, apply=True, account=SOURCE,
                    process_refs=[], min_idle_seconds=0)
        args.update(kw)
        return mr.checkpoint(str(self.source), **args)

    def published(self, **kw):
        receipt = self.checkpoint(**kw)
        mr.publish(receipt["receipt_path"], authorization=authorization(["publish"]), apply=True, account=SOURCE)
        # The operator transfers only the receipt to the destination account.
        self.receipt_copy.write_bytes(Path(receipt["receipt_path"]).read_bytes())
        return mr.load_receipt(self.receipt_copy)

    def provision(self, **kw):
        args = dict(authorization=authorization(["provision"], destination=DEST, identity="Worker <w@localhost>"),
                    apply=True, account=DEST, git_identity="Worker <w@localhost>")
        args.update(kw)
        return mr.provision(str(self.receipt_copy), self.dest, CONTINUATION, **args)

    def assertRefused(self, code, fn, *args, **kw):
        # Refusals from the reused ai_task_recovery steps share the orchestration error base class.
        with self.assertRaises(mr.orch.OrchestrationError) as ctx:
            fn(*args, **kw)
        self.assertEqual(ctx.exception.code, code, ctx.exception.facts)
        return ctx.exception


class CrossAccountRecoveryTests(ManualRecoveryBase):
    def test_end_to_end_preserves_work_and_leaves_source_untouched(self):
        self.interrupted_work()
        before = self.state()
        head = before[0]
        receipt = self.published()
        self.assertEqual(self.state(), before)  # worktree, index, branch and branches unchanged
        commit = receipt["snapshot"]["commit"]
        self.assertEqual(out(str(self.source), "rev-parse", f"{commit}^"), head)  # descends from the merge
        files = set(out(str(self.source), "ls-tree", "-r", "--name-only", commit).splitlines())
        self.assertIn("tests/probe.py", files)
        self.assertNotIn("scratch.txt", files)  # reviewed and left in the source
        self.assertNotIn("debug.log", files)  # ignored files are never collected
        self.assertEqual(out(str(self.source), "show", f"{commit}:app.py"), "print('v3')")
        self.assertEqual(out(str(self.origin), "rev-parse", f"refs/heads/{RECOVERY_BRANCH}"), commit)
        self.assertEqual(out(str(self.origin), "rev-parse", "refs/heads/feature/216-web"),
                         out(str(self.origin), "rev-parse", "refs/heads/main"))  # task branch not touched
        src = receipt["source"]
        self.assertEqual((src["account"], src["harness"], src["session_id"], src["branch"], src["head_rev"]),
                         (SOURCE, "antigravity-native", "conv-6073a3ac", "feature/216-web", head))
        self.assertEqual(src["unpublished_commits"], 2)  # the side commit and the merge
        self.assertTrue(src["conversation_preserved"])
        self.assertEqual(receipt["state"], "published")
        restricted = Path(receipt["snapshot"]["restricted_dir"])
        self.assertEqual(stat.S_IMODE(restricted.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((restricted / "receipt.json").stat().st_mode), 0o600)
        self.assertIn("Complete F1, F2 and F3", (restricted / "continuation.md").read_text())

        result = self.provision()
        self.assertEqual((result["state"], result["head_rev"], result["state_found"]),
                         ("provisioned", commit, "absent"))
        self.assertEqual(out(self.dest, "symbolic-ref", "--short", "HEAD"), CONTINUATION)
        self.assertEqual(out(self.dest, "config", "--local", "user.email"), "w@localhost")
        self.assertEqual(sh(self.dest, "status", "--porcelain").stdout, "")
        self.assertEqual(sh(self.dest, "rev-parse", "--abbrev-ref", "@{u}", check=False).returncode, 128)  # no upstream
        final = mr.load_receipt(self.receipt_copy)
        self.assertEqual(final["state"], "provisioned")
        self.assertEqual(final["destination"]["account"], DEST)
        self.assertEqual([s["stage"] for s in final["stages"]],
                         ["checkpoint", "publish", "provision_started", "provision"])
        self.assertTrue(Path(result["continuation"]).read_text().startswith("# Continuation of issue-216"))

    def test_unauthorized_account_transition_is_refused_before_any_clone(self):
        self.interrupted_work()
        self.published()
        for auth in (authorization(["provision"], destination="ai-edanks"), authorization(["provision"]),
                     authorization(["publish"], destination=DEST)):
            with self.assertRaises(mr.orch.OrchestrationError):
                self.provision(authorization=auth, git_identity=None)
        self.assertFalse(os.path.exists(self.dest))
        self.assertRefused("recovery_authorization_scope", self.provision,
                           authorization=authorization(["provision"], destination=DEST, account="ai-edanks"))
        self.assertRefused("identity_not_authorized", self.provision,
                           authorization=authorization(["provision"], destination=DEST))
        self.assertFalse(os.path.exists(self.dest))

    def test_publish_runs_only_as_the_source_account_with_authorization(self):
        self.interrupted_work()
        receipt = self.checkpoint()
        path = receipt["receipt_path"]
        self.assertRefused("wrong_account", mr.publish, path, authorization=authorization(["publish"]), apply=True,
                           account=DEST)
        self.assertRefused("recovery_authorization_required", mr.publish, path, authorization=None, apply=True,
                           account=SOURCE)
        self.assertRefused("recovery_authorization_scope", mr.publish, path,
                           authorization=authorization(["handoff"]), apply=True, account=SOURCE)
        self.assertRefused("recovery_authorization_expired", mr.publish, path,
                           authorization=authorization(["publish"], minutes=-1), apply=True, account=SOURCE)
        dry = mr.publish(path, authorization=authorization(["publish"]), apply=False, account=SOURCE)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(sh(str(self.origin), "rev-parse", "--verify", "-q", f"refs/heads/{RECOVERY_BRANCH}",
                            check=False).returncode, 1)


class DirtyUntrackedAndSensitiveWorkTests(ManualRecoveryBase):
    def test_every_untracked_file_must_be_reviewed(self):
        self.interrupted_work()
        e = self.assertRefused("untracked_unreviewed", self.checkpoint, leave_untracked=[])
        self.assertEqual(e.facts["paths"], ["scratch.txt"])
        self.assertRefused("selection_unknown_path", self.checkpoint, include_untracked=["tests/probe.py", "nope.py"])
        self.assertRefused("invalid_selection", self.checkpoint, include_untracked=["../outside.py"])
        self.assertFalse(self.root.exists())

    def test_sensitive_untracked_file_is_never_preserved(self):
        self.interrupted_work()
        (self.source / ".env").write_text("OPENROUTER=sk-or-v1-" + "a" * 40 + "\n")
        self.assertRefused("sensitive_path_selected", self.checkpoint,
                           include_untracked=["tests/probe.py", ".env"])
        receipt = self.checkpoint(leave_untracked=["scratch.txt", ".env"])
        commit = receipt["snapshot"]["commit"]
        self.assertNotIn(".env", out(str(self.source), "ls-tree", "-r", "--name-only", commit).splitlines())
        restricted = Path(receipt["snapshot"]["restricted_dir"])
        for f in restricted.rglob("*"):
            if f.is_file():
                self.assertNotIn(b"sk-or-v1-", f.read_bytes(), f)
        self.assertTrue((self.source / ".env").exists())  # left in the original workspace

    def test_sensitive_tracked_change_must_be_left_and_keeps_the_committed_version(self):
        s = str(self.source)
        (self.source / "config.env.example").write_text("TOKEN=gsk_" + "b" * 48 + "\n")
        self.assertRefused("sensitive_tracked_change", self.checkpoint, include_untracked=[], leave_untracked=[])
        receipt = self.checkpoint(include_untracked=[], leave_untracked=[], leave_tracked=["config.env.example"])
        commit = receipt["snapshot"]["commit"]
        self.assertEqual(commit, out(s, "rev-parse", "HEAD"))  # nothing else changed: no snapshot commit
        self.assertFalse(receipt["snapshot"]["new_commit"])

    def test_staged_new_file_left_behind_is_not_committed(self):
        s = str(self.source)
        (self.source / "id_ed25519").write_text("-----BEGIN OPENSSH " + "PRIVATE KEY-----\nx\n")  # synthetic, split for scanners
        sh(s, "add", "id_ed25519")
        (self.source / "app.py").write_text("print('kept')\n")
        receipt = self.checkpoint(include_untracked=[], leave_untracked=[], leave_tracked=["id_ed25519"])
        files = out(s, "ls-tree", "-r", "--name-only", receipt["snapshot"]["commit"]).splitlines()
        self.assertNotIn("id_ed25519", files)
        self.assertEqual(out(s, "show", f"{receipt['snapshot']['commit']}:app.py"), "print('kept')")
        self.assertIn("id_ed25519", out(s, "diff", "--cached", "--name-only"))  # real index untouched


class ArtifactTests(ManualRecoveryBase):
    def setUp(self):
        super().setUp()
        self.session_dir = self.base / "source-home" / ".gemini" / "antigravity" / "brain" / "conv"
        self.session_dir.mkdir(parents=True)
        self.report = self.session_dir / "review-report.md"
        self.report.write_text("Findings F1-F3\x1b[31m red\x1b[0m. Contact reviewer@rootedops.test.\n")

    def test_selected_artifact_is_sanitized_and_inventoried(self):
        self.interrupted_work()
        receipt = self.checkpoint(artifacts=[str(self.report)])
        art = receipt["artifacts"][0]
        self.assertEqual((art["name"], art["redactions"]), ("review-report.md", {"email": 1, "control": 2}))
        copy = Path(receipt["snapshot"]["restricted_dir"]) / "artifacts" / "review-report.md"
        self.assertEqual(copy.read_text(), "Findings F1-F3 red. Contact [email redacted].\n")
        self.assertEqual(mr._sha256(copy.read_bytes()), art["sha256"])
        self.assertTrue(self.report.read_text().startswith("Findings F1-F3\x1b"))  # original untouched

    def test_missing_secret_or_forbidden_artifacts_are_refused_before_any_write(self):
        self.interrupted_work()
        self.assertRefused("artifact_missing", self.checkpoint, artifacts=[str(self.session_dir / "gone.md")])
        secret = self.session_dir / "notes.md"
        secret.write_text("key AIza" + "c" * 35 + "\n")
        self.assertRefused("artifact_contains_secret", self.checkpoint, artifacts=[str(secret)])
        for name in ("conversation.db", "state.sqlite3", "oauth_creds.json", "transcript.jsonl"):
            (self.session_dir / name).write_text("{}")
            self.assertRefused("artifact_forbidden", self.checkpoint, artifacts=[str(self.session_dir / name)])
        link = self.session_dir / "link.md"
        link.symlink_to(self.report)
        self.assertRefused("artifact_invalid", self.checkpoint, artifacts=[str(link)])
        self.assertRefused("artifact_invalid", self.checkpoint, artifacts=[str(self.session_dir)])
        self.assertFalse(self.root.exists())

    def test_credential_directories_are_never_artifacts(self):
        with patch.dict(os.environ, {"HOME": str(self.base / "source-home")}):
            ssh = self.base / "source-home" / ".ssh"
            ssh.mkdir()
            (ssh / "config").write_text("Host x\n")
            self.assertRefused("artifact_forbidden", mr.sanitize_artifact, str(ssh / "config"))

    def test_destination_verifies_transferred_artifacts(self):
        self.interrupted_work()
        receipt = self.published(artifacts=[str(self.report)])
        transfer = self.base / "dest-home" / "artifacts"
        transfer.mkdir()
        self.assertRefused("artifact_missing", self.provision, artifacts_dir=str(transfer))
        (transfer / "review-report.md").write_text("tampered\n")
        self.assertRefused("artifact_digest_mismatch", self.provision, artifacts_dir=str(transfer))
        self.assertFalse(os.path.exists(self.dest))
        restricted = Path(receipt["snapshot"]["restricted_dir"])
        (transfer / "review-report.md").write_bytes((restricted / "artifacts" / "review-report.md").read_bytes())
        self.assertEqual(self.provision(artifacts_dir=str(transfer))["artifacts"], "verified")
        self.assertEqual(mr.load_receipt(self.receipt_copy)["destination"]["artifacts_transferred"], "verified")

    def test_untransferred_artifacts_are_recorded_not_assumed(self):
        self.interrupted_work()
        self.published(artifacts=[str(self.report)])
        self.assertEqual(self.provision()["artifacts"], "not_transferred")


class PublicationConflictTests(ManualRecoveryBase):
    def test_diverged_task_branch_is_reported_but_recovery_goes_to_its_own_branch(self):
        self.interrupted_work()
        other = self.base / "other"
        sh(self.base, "clone", "-b", "feature/216-web", self.url, str(other))
        (other / "remote-only.txt").write_text("pushed elsewhere\n")
        sh(str(other), "add", ".")
        sh(str(other), "commit", "-m", "remote only")
        sh(str(other), "push", "origin", "HEAD:refs/heads/feature/216-web")
        plan = mr.plan(str(self.source), task_id=TASK, harness="antigravity-native", session_id="conv-1",
                       recovery_branch=RECOVERY_BRANCH, include_untracked=["tests/probe.py"],
                       leave_untracked=["scratch.txt"], account=SOURCE, process_refs=[])
        self.assertEqual(([b["code"] for b in plan["blockers"]], [w["code"] for w in plan["warnings"]]),
                         ([], ["remote_diverged"]))
        self.assertEqual(self.published()["state"], "published")


    def test_diverged_recovery_branch_is_refused_without_force(self):
        self.interrupted_work()
        other = self.base / "other"
        sh(self.base, "clone", self.url, str(other))
        (other / "unrelated.txt").write_text("someone else\n")
        sh(str(other), "add", ".")
        sh(str(other), "commit", "-m", "unrelated")
        sh(str(other), "push", "origin", f"HEAD:refs/heads/{RECOVERY_BRANCH}")
        theirs = out(str(other), "rev-parse", "HEAD")
        receipt = self.checkpoint()
        self.assertRefused("remote_diverged", mr.publish, receipt["receipt_path"],
                           authorization=authorization(["publish"]), apply=True, account=SOURCE)
        self.assertEqual(out(str(self.origin), "rev-parse", f"refs/heads/{RECOVERY_BRANCH}"), theirs)
        self.assertEqual(mr.load_receipt(receipt["receipt_path"])["state"], "checkpointed")

    def test_moved_recovery_branch_is_detected_at_provisioning_and_status(self):
        self.interrupted_work()
        self.published()
        other = self.base / "other"
        sh(self.base, "clone", "-b", RECOVERY_BRANCH, self.url, str(other))
        (other / "later.txt").write_text("later\n")
        sh(str(other), "add", ".")
        sh(str(other), "commit", "-m", "later")
        sh(str(other), "push", "origin", f"HEAD:refs/heads/{RECOVERY_BRANCH}")
        self.assertRefused("remote_revision_mismatch", self.provision)
        self.assertFalse(mr.status(str(self.receipt_copy), verify_remote=True)["remote_matches"])

    def test_deleted_recovery_branch_is_refused(self):
        self.interrupted_work()
        self.published()
        sh(str(self.origin), "update-ref", "-d", f"refs/heads/{RECOVERY_BRANCH}")
        self.assertRefused("remote_branch_missing", self.provision)


class DuplicateRecoveryTests(ManualRecoveryBase):
    def test_every_stage_is_repeatable(self):
        self.interrupted_work()
        first = self.checkpoint()
        again = self.checkpoint()
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["snapshot"]["commit"], first["snapshot"]["commit"])
        auth = authorization(["publish"])
        mr.publish(first["receipt_path"], authorization=auth, apply=True, account=SOURCE)
        self.assertTrue(mr.publish(first["receipt_path"], authorization=auth, apply=True, account=SOURCE)["duplicate"])
        self.receipt_copy.write_bytes(Path(first["receipt_path"]).read_bytes())
        self.provision()
        repeat = self.provision()
        self.assertTrue(repeat["duplicate"])
        self.assertEqual(len(mr.load_receipt(self.receipt_copy)["stages"]), 4)

    def test_changed_work_is_a_new_recovery(self):
        self.interrupted_work()
        first = self.checkpoint()
        (self.source / "tests" / "probe.py").write_text("probe v2\n")
        second = self.checkpoint()
        self.assertNotEqual(first["recovery_id"], second["recovery_id"])
        self.assertFalse(second["duplicate"])

    def test_tampered_receipt_is_refused(self):
        self.interrupted_work()
        self.published()
        data = json.loads(self.receipt_copy.read_text())
        data["publication"]["remote_verified_rev"] = "0" * 40
        self.receipt_copy.write_text(json.dumps(data))
        self.assertRefused("receipt_modified", self.provision)

    def test_second_destination_for_one_receipt_is_refused(self):
        self.interrupted_work()
        self.published()
        self.provision()
        other = str(self.dest_parent / "another")
        self.assertRefused("destination_conflict", mr.provision, str(self.receipt_copy), other, CONTINUATION,
                           authorization=authorization(["provision"], destination=DEST), apply=True, account=DEST)


class IncompleteMergeTests(ManualRecoveryBase):
    def test_unfinished_merge_is_refused_and_left_alone(self):
        s = str(self.source)
        sh(s, "switch", "-c", "side")
        (self.source / "app.py").write_text("side\n")
        sh(s, "commit", "-am", "side")
        sh(s, "switch", "feature/216-web")
        (self.source / "app.py").write_text("main\n")
        sh(s, "commit", "-am", "main")
        self.assertNotEqual(sh(s, "merge", "side", check=False).returncode, 0)  # conflict: MERGE_HEAD present
        before = self.state()
        plan = mr.plan(s, task_id=TASK, harness="antigravity-native", session_id="conv-1",
                       recovery_branch=RECOVERY_BRANCH, account=SOURCE, process_refs=[])
        self.assertEqual([b["code"] for b in plan["blockers"]], ["git_operation_in_progress"])
        self.assertRefused("git_operation_in_progress", self.checkpoint, include_untracked=[], leave_untracked=[])
        self.assertTrue((self.source / ".git" / "MERGE_HEAD").exists())
        self.assertEqual(self.state(), before)
        self.assertFalse(self.root.exists())

    def test_stash_is_refused(self):
        (self.source / "app.py").write_text("stashed\n")
        sh(str(self.source), "stash")
        self.assertRefused("stash_present", self.checkpoint, include_untracked=[], leave_untracked=[])


class PlaceholderAndArgumentTests(ManualRecoveryBase):
    def test_literal_placeholders_are_rejected_before_mutation(self):
        self.interrupted_work()
        for kw in ({"recovery_branch": "recovery/<branch>"}, {"recovery_branch": "recovery/216-agy-STAMP"},
                   {"recovery_branch": "recovery/$BRANCH"}, {"recovery_branch": "recovery/216-agy-YYYYMMDD"},
                   {"session_id": "<session-id>"}, {"session_id": "SESSION_ID"}, {"task_id": "ISSUE"},
                   {"harness": "{harness}"}, {"objectives": ["Finish <objective>"]},
                   {"recovery_branch": "feature/216-web"}):
            with self.assertRaises(mr.ManualRecoveryError, msg=kw):
                self.checkpoint(**kw)
        for path in ("<workspace>", "/home/ai-dank/WORKSPACE", "/home/$USER/RootedOps", "RootedOps-216",
                     str(self.source) + "/../RootedOps-216", "/home/ai-dank/.../RootedOps"):
            with self.assertRaises(mr.ManualRecoveryError, msg=path):
                mr.checkpoint(path, task_id=TASK, harness="antigravity-native", session_id="conv-1",
                              recovery_branch=RECOVERY_BRANCH, recovery_root=self.root, apply=True, account=SOURCE)
        self.assertFalse(self.root.exists())
        self.published()
        for dest, branch in (("<destination>", CONTINUATION), (self.dest, "continuation/<branch>"),
                             ("worktrees/issue-216-recovery", CONTINUATION), (self.dest, RECOVERY_BRANCH),
                             (self.dest, "continuation/216-STAMP")):
            with self.assertRaises(mr.ManualRecoveryError, msg=(dest, branch)):
                mr.provision(str(self.receipt_copy), dest, branch, apply=True, account=DEST,
                             authorization=authorization(["provision"], destination=DEST))
        self.assertFalse(os.path.exists(self.dest))

    def test_ordinary_names_are_not_mistaken_for_placeholders(self):
        for value, kind in (("/home/ai-rooted/RootedOps-project/README.md", "path"),
                            ("recovery/216-agy-20261219T195137Z", "branch"), ("feature/HEAD-fix", "branch"),
                            ("conv-6073a3ac", "label"), ("issue-216", "task")):
            self.assertEqual(mr.check_value("x", value, kind), value)

    def test_cli_does_not_depend_on_the_working_directory(self):
        """A failed 'cd' must not make the utility act on the wrong place."""
        self.interrupted_work()
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        cwd = os.getcwd()
        try:
            os.chdir(elsewhere)
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                rc = mr.main(["inspect", "--workspace", "RootedOps-216"])
            self.assertEqual((rc, json.loads(buf.getvalue())["error"]["error"]), (2, "relative_path_refused"))
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                rc = mr.main(["inspect", "--workspace", str(self.source)])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(buf.getvalue())["branch"], "feature/216-web")
        finally:
            os.chdir(cwd)


class IdentityTests(ManualRecoveryBase):
    def test_checkpoint_needs_no_configured_git_identity(self):
        self.interrupted_work()
        self.assertNotEqual(subprocess.run(["git", "config", "user.email"], cwd=self.source,
                                           capture_output=True).returncode, 0)
        receipt = self.checkpoint()
        email = out(str(self.source), "log", "-1", "--format=%ae", receipt["snapshot"]["commit"])
        self.assertEqual(email, "ai-dank@localhost")

    def test_provision_without_identity_is_refused_before_cloning(self):
        self.interrupted_work()
        self.published()
        self.assertRefused("git_identity_missing", self.provision, git_identity=None,
                           authorization=authorization(["provision"], destination=DEST))
        self.assertFalse(os.path.exists(self.dest))
        self.assertRefused("invalid_identity", self.provision, git_identity="no-email")

    def test_inherited_identity_is_used_without_local_configuration(self):
        self.interrupted_work()
        self.published()
        self.global_config.write_text("[user]\n\tname = Global\n\temail = g@localhost\n")
        self.provision(git_identity=None, authorization=authorization(["provision"], destination=DEST))
        self.assertNotEqual(sh(self.dest, "config", "--local", "user.email", check=False).returncode, 0)
        self.assertEqual(mr.load_receipt(self.receipt_copy)["destination"]["identity"], "inherited")


class SourceIsolationTests(ManualRecoveryBase):
    def test_unreadable_source_workspace_is_the_expected_isolation(self):
        if os.geteuid() == 0:
            self.skipTest("root bypasses directory permissions")
        self.source.parent.chmod(0o000)
        try:
            e = self.assertRefused("source_not_accessible", mr.inspect, str(self.source))
            self.assertIn("source account", e.detail)
        finally:
            self.source.parent.chmod(0o700)

    def test_workspace_owned_by_another_account_is_not_read(self):
        e = self.assertRefused("source_not_accessible", mr.inspect, str(self.source), current_uid=os.geteuid() + 1)
        self.assertEqual(e.facts["status"], "cross_account")


class QuiescenceTests(ManualRecoveryBase):
    def test_active_or_uncertain_source_is_not_checkpointed(self):
        self.interrupted_work()
        self.assertRefused("workspace_in_use", self.checkpoint, process_refs=[4242])
        self.assertRefused("session_state_uncertain", self.checkpoint, session_status="unknown")
        self.assertRefused("recent_writes", self.checkpoint, min_idle_seconds=3600)
        self.assertRefused("workspace_changing", self.checkpoint,
                           second_inventory=dict(mr.rec.inventory_workspace(str(self.source), process_refs=[]),
                                                 state_digest="different"))
        self.assertFalse(self.root.exists())

    def test_operator_attestation_covers_an_unknown_session(self):
        self.interrupted_work()
        receipt = self.checkpoint(session_status="unknown", authorization=authorization(["attest_quiescent"]))
        self.assertIn("operator attestation auth-manual-1", receipt["source"]["quiescence"]["basis"])

    def test_checkpoint_dry_run_writes_nothing(self):
        self.interrupted_work()
        before = self.state()
        report = self.checkpoint(apply=False)
        self.assertTrue(report["dry_run"])
        self.assertFalse(self.root.exists())
        self.assertEqual(self.state(), before)
        self.assertEqual(out(str(self.source), "for-each-ref", "refs/rootedops"), "")


class DestinationResumeTests(ManualRecoveryBase):
    def failing_fetch(self, *args):
        return subprocess.CompletedProcess(args, 128, b"", b"fatal: unable to access remote")

    def test_clone_then_failed_fetch_resumes_without_deleting(self):
        self.interrupted_work()
        receipt = self.published()
        self.assertRefused("fetch_failed", self.provision, fetch=self.failing_fetch)
        self.assertTrue((Path(self.dest) / ".git").is_dir())  # partial clone kept
        self.assertEqual(mr.load_receipt(self.receipt_copy)["state"], "provisioning")
        marker = Path(self.dest) / ".git" / "resume-marker"
        marker.write_text("kept")
        result = self.provision()
        self.assertEqual((result["state_found"], result["head_rev"]), ("repository", receipt["snapshot"]["commit"]))
        self.assertTrue(marker.exists())

    def test_operator_partial_clone_of_the_default_branch_is_resumed(self):
        self.interrupted_work()
        self.published()
        sh(self.base, "clone", self.url, self.dest)  # what the operator's manual clone left
        self.assertEqual(self.provision()["state"], "provisioned")

    def test_empty_destination_directory_is_used(self):
        self.interrupted_work()
        self.published()
        os.mkdir(self.dest)
        self.assertEqual(self.provision()["state_found"], "empty")

    def test_mismatched_dirty_or_foreign_destinations_are_refused_and_kept(self):
        self.interrupted_work()
        self.published()
        other = self.base / "other-origin.git"
        sh(self.base, "init", "--bare", str(other))
        sh(self.base, "clone", f"file://{other}", self.dest)
        self.assertRefused("destination_repository_mismatch", self.provision)
        sh(self.dest, "remote", "set-url", "origin", self.url)
        sh(self.dest, "fetch", "origin")
        sh(self.dest, "switch", "-c", "main", "origin/main")
        (Path(self.dest) / "uncommitted.txt").write_text("x\n")
        self.assertRefused("destination_dirty", self.provision)
        self.assertTrue((Path(self.dest) / "uncommitted.txt").exists())
        plain = self.dest_parent / "plain"
        plain.mkdir()
        (plain / "file").write_text("x")
        self.assertRefused("destination_not_repository", mr.provision, str(self.receipt_copy), str(plain),
                           "continuation/other", authorization=authorization(["provision"], destination=DEST),
                           apply=True, account=DEST, git_identity=None)
        self.assertTrue((plain / "file").exists())

    def test_unexpected_continuation_revision_is_refused(self):
        self.interrupted_work()
        self.published()
        sh(self.base, "clone", self.url, self.dest)
        sh(self.dest, "branch", CONTINUATION, "origin/main")
        self.assertRefused("unexpected_revision", self.provision)

    def test_continued_destination_is_reported_not_reset(self):
        self.interrupted_work()
        self.published()
        self.provision()
        (Path(self.dest) / "next.txt").write_text("continued\n")
        sh(self.dest, "add", ".")
        sh(self.dest, "commit", "-m", "continue")
        advanced = out(self.dest, "rev-parse", "HEAD")
        result = self.provision()
        self.assertEqual(out(self.dest, "rev-parse", "HEAD"), advanced)
        self.assertTrue(result.get("duplicate"))

    def test_destination_inside_the_source_or_owned_parent_rules(self):
        self.interrupted_work()
        self.published()
        self.assertRefused("destination_invalid", mr.provision, str(self.receipt_copy), str(self.source / "nested"),
                           CONTINUATION, authorization=authorization(["provision"], destination=DEST), apply=True,
                           account=DEST)
        self.assertRefused("destination_parent_invalid", mr.provision, str(self.receipt_copy),
                           str(self.base / "missing-parent" / "ws"), CONTINUATION,
                           authorization=authorization(["provision"], destination=DEST,
                                                       identity="Worker <w@localhost>"),
                           apply=True, account=DEST, git_identity="Worker <w@localhost>")


class CliStagesTests(ManualRecoveryBase):
    def run_cli(self, *argv):
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            rc = mr.main(list(argv))
        return rc, json.loads(buf.getvalue())

    def test_cli_stages_are_separate_and_default_to_dry_run(self):
        self.interrupted_work()
        common = ["--workspace", str(self.source), "--task-id", TASK, "--harness", "antigravity-native",
                  "--session-id", "conv-1", "--session-status", "idle", "--recovery-branch", RECOVERY_BRANCH,
                  "--include-untracked", "tests/probe.py", "--leave-untracked", "scratch.txt"]
        rc, plan = self.run_cli("plan", *common)
        self.assertEqual((rc, plan["recovery_branch"]), (0, RECOVERY_BRANCH))
        with patch.object(mr.cleanup, "collect_process_references", return_value={}):
            rc, dry = self.run_cli("checkpoint", *common, "--recovery-root", str(self.root),
                                   "--settle-seconds", "0", "--min-idle-seconds", "0")
            self.assertTrue(dry["dry_run"])
            self.assertFalse(self.root.exists())
            rc, done = self.run_cli("checkpoint", *common, "--recovery-root", str(self.root),
                                    "--settle-seconds", "0", "--min-idle-seconds", "0", "--apply")
        self.assertEqual((rc, done["state"]), (0, "checkpointed"))
        auth = self.base / "auth.json"
        auth.write_text(json.dumps(authorization(["publish"], account=mr.current_account())))
        rc, status = self.run_cli("status", "--receipt", done["receipt_path"])
        self.assertEqual((rc, status["stages"]), (0, ["checkpoint"]))
        rc, err = self.run_cli("publish", "--receipt", done["receipt_path"], "--authorization", "auth.json",
                               "--apply")
        self.assertEqual((rc, err["error"]["error"]), (2, "relative_path_refused"))


if __name__ == "__main__":
    unittest.main()
