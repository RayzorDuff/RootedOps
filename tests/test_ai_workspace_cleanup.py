"""Synthetic tests for scripts/ai_workspace_cleanup.py (RootedOps #212)."""

from __future__ import annotations

from contextlib import redirect_stdout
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
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ai_workspace_cleanup.py"
SPEC = importlib.util.spec_from_file_location("ai_workspace_cleanup", SCRIPT)
mod = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(mod)


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    full_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Fixture",
        "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_NAME": "Fixture",
        "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    }
    if env:
        full_env.update(env)
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=full_env,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


class WorkspaceCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="rootedops-ws-test-")
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir(mode=0o700)
        self.managed_root = self.home / "omnigent-workspaces"
        self.managed_root.mkdir(mode=0o700)
        self.registry_path = self.home / ".config" / "rootedops" / "workspace-registry.json"
        self.account = mod.pwd.getpwuid(os.geteuid()).pw_name
        self.uid = os.geteuid()
        self.policy = mod.default_policy(self.account, str(self.home))
        self.policy["discover_tmp"] = False
        self.policy["legacy_discovery_roots"] = [str(self.home / "GitHub")]
        self.policy["protected_paths"].append(str(self.home / "protected-prod"))
        self.policy["retention_days"] = {"worktree": 14, "clone": 30, "ephemeral": 3}
        self.policy["min_age_hours"] = 24
        self.old_epoch = int((dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)).timestamp())
        self.now = dt.datetime(2026, 12, 18, 21, 0, tzinfo=dt.timezone.utc)
        self.now_iso = self.now.isoformat()

        # Synthetic Omnigent conversation history that must never be touched.
        self.conv_dir = self.home / ".omnigent" / "antigravity-native" / "conv-123"
        self.conv_dir.mkdir(parents=True, mode=0o700)
        self.conv_file = self.conv_dir / "transcript.jsonl"
        self.conv_file.write_text('{"role":"user","text":"preserve-me"}\n', encoding="utf-8")
        self.auth_file = self.home / ".omnigent" / "auth_tokens.json"
        self.auth_file.write_text('{"token":"synthetic-never-print"}\n', encoding="utf-8")

        # Synthetic bare remote repo
        self.remote = self.root / "remote.git"
        self.remote.mkdir()
        _git(self.remote, "init", "--bare", "-b", "main")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _age_tree(self, target: Path, epoch: int) -> None:
        for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
            for name in filenames:
                p = os.path.join(dirpath, name)
                if not os.path.islink(p):
                    os.utime(p, (epoch, epoch))
            for name in dirnames:
                p = os.path.join(dirpath, name)
                if not os.path.islink(p):
                    os.utime(p, (epoch, epoch))
        os.utime(target, (epoch, epoch))

    def _make_clone(self, name: str, *, branch: str = "feat/clean-task",
                    parent: Path | None = None, push: bool = True,
                    age_epoch: int | None = None,
                    gitignore: str | None = None) -> Path:
        base = parent or self.managed_root
        base.mkdir(parents=True, exist_ok=True)
        dest = base / name
        _git(self.root, "clone", str(self.remote), str(dest))
        _git(dest, "checkout", "-B", "main")
        readme = dest / "README.md"
        if not readme.exists():
            readme.write_text("seed\n", encoding="utf-8")
            if gitignore:
                (dest / ".gitignore").write_text(gitignore, encoding="utf-8")
            _git(dest, "add", ".")
            env = {
                "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
                "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
            }
            _git(dest, "commit", "-m", "initial", env=env)
            _git(dest, "push", "-u", "origin", "main")
        if branch != "main":
            _git(dest, "checkout", "-B", branch)
            (dest / f"{name}.txt").write_text("work\n", encoding="utf-8")
            _git(dest, "add", ".")
            env = {
                "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
                "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
            }
            _git(dest, "commit", "-m", f"commit {branch}", env=env)
            if push:
                _git(dest, "push", "-u", "origin", branch)
        epoch = self.old_epoch if age_epoch is None else age_epoch
        self._age_tree(dest, epoch)
        return dest

    def _make_base_and_worktree(self, wt_name: str, *, branch: str = "feat/wt-task",
                                push: bool = True) -> tuple[Path, Path]:
        base = self._make_clone("base-repo", branch="main", push=True)
        wt_path = self.managed_root / wt_name
        _git(base, "worktree", "add", "-b", branch, str(wt_path), "HEAD")
        (wt_path / "wt.txt").write_text("wt change\n", encoding="utf-8")
        _git(wt_path, "add", "wt.txt")
        env = {
            "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
        }
        _git(wt_path, "commit", "-m", "wt commit", env=env)
        if push:
            _git(wt_path, "push", "-u", "origin", branch)
        self._age_tree(wt_path, self.old_epoch)
        self._age_tree(base, self.old_epoch)
        return base, wt_path

    def _eval(self, path: Path, *, sessions: list[dict] | None = None,
              verify_remote: bool = True, now: dt.datetime | None = None) -> dict:
        reg = mod.load_registry(self.registry_path, self.account, str(self.home), self.uid)
        return mod.evaluate_workspace(
            str(path),
            account=self.account,
            home=str(self.home),
            expected_uid=self.uid,
            policy=self.policy,
            registry=reg,
            sessions=sessions or [],
            now=now or self.now,
            verify_remote=verify_remote,
            proc_refs={},
        )

    def _write_policy_file(self) -> Path:
        p = self.root / "policy.json"
        p.write_text(json.dumps(self.policy), encoding="utf-8")
        return p

    def test_clean_published_clone_plan_dry_run_and_apply(self) -> None:
        clone = self._make_clone("clean-clone", branch="feat/clean-clone", push=True)
        rec = self._eval(clone)
        self.assertEqual(rec["classification"], "eligible_cleanup")
        self.assertTrue(rec["eligible_for_cleanup"])
        self.assertEqual(rec["removal_method"], "safe_rmtree")
        self.assertEqual(rec["remote_check_status"], "verified_published")

        inv = {"observed_at": self.now_iso, "linux_account": self.account, "workspaces": [rec]}
        plan = mod.build_plan(inv, self.policy)
        self.assertEqual(plan["summary"]["candidate_count"], 1)
        self.assertTrue(plan["approval_required"])
        self.assertFalse(plan["auto_delete_enabled"])

        receipt_dir = self.root / "receipts"
        receipt_dir.mkdir(mode=0o700)
        receipt_path = receipt_dir / "rcpt.json"

        # Default apply is dry-run: directory remains intact.
        dry = mod.apply_plan(
            plan, account=self.account, home=str(self.home), expected_uid=self.uid,
            policy=self.policy, registry_path=self.registry_path,
            execute=False, receipt_path=receipt_path, now_iso=self.now_iso,
        )
        self.assertEqual(dry["status"], "dry_run")
        self.assertTrue(clone.exists())

        # Execute without matching approve-plan-id fails closed.
        with self.assertRaises(mod.CleanupError):
            mod.apply_plan(
                plan, account=self.account, home=str(self.home), expected_uid=self.uid,
                policy=self.policy, registry_path=self.registry_path,
                execute=True, approve_plan_id="plan-wrong", now_iso=self.now_iso,
            )
        self.assertTrue(clone.exists())

        # Execute with matching plan approval removes clone and preserves Omnigent history.
        res = mod.apply_plan(
            plan, account=self.account, home=str(self.home), expected_uid=self.uid,
            policy=self.policy, registry_path=self.registry_path,
            execute=True, approve_plan_id=plan["plan_id"],
            receipt_path=receipt_path, now_iso=self.now_iso,
        )
        self.assertEqual(res["status"], "completed")
        self.assertFalse(clone.exists())
        self.assertEqual(res["summary"]["by_status"]["removed"], 1)
        self.assertEqual(stat.S_IMODE(receipt_path.stat().st_mode), 0o600)
        self.assertTrue(self.conv_file.exists())
        self.assertTrue(self.auth_file.exists())

        # Repeated execution is idempotent.
        again = mod.apply_plan(
            plan, account=self.account, home=str(self.home), expected_uid=self.uid,
            policy=self.policy, registry_path=self.registry_path,
            execute=True, approve_plan_id=plan["plan_id"],
            receipt_path=receipt_path, now_iso=self.now_iso,
        )
        self.assertEqual(again["status"], "completed")
        self.assertEqual(again["summary"]["by_status"]["already_absent"], 1)
        self.assertIn("previously_removed", again["entries"][0]["reasons"])

    def test_clean_published_worktree_uses_native_git_removal_and_protects_base(self) -> None:
        base, wt = self._make_base_and_worktree("clean-wt", branch="feat/clean-wt", push=True)
        base_rec = self._eval(base)
        self.assertEqual(base_rec["classification"], "protected")
        self.assertIn("base_repo_has_worktrees", base_rec["reasons"])
        self.assertIn("role_protected", base_rec["reasons"])

        wt_rec = self._eval(wt)
        self.assertEqual(wt_rec["classification"], "eligible_cleanup")
        self.assertEqual(wt_rec["removal_method"], "git_worktree_remove")

        inv = {"observed_at": self.now_iso, "linux_account": self.account, "workspaces": [base_rec, wt_rec]}
        plan = mod.build_plan(inv, self.policy)
        self.assertEqual(plan["summary"]["candidate_count"], 1)
        self.assertEqual(plan["summary"]["protected_count"], 1)

        res = mod.apply_plan(
            plan, account=self.account, home=str(self.home), expected_uid=self.uid,
            policy=self.policy, registry_path=self.registry_path,
            execute=True, approve_plan_id=plan["plan_id"], now_iso=self.now_iso,
        )
        self.assertEqual(res["summary"]["by_status"]["removed"], 1)
        self.assertFalse(wt.exists())
        self.assertTrue(base.exists())
        # Base repo git worktree list no longer contains removed worktree.
        wt_list = _git(base, "worktree", "list", "--porcelain")
        self.assertNotIn(str(wt), wt_list)

    def test_active_and_interrupted_sessions_and_process_protect_workspace(self) -> None:
        clone = self._make_clone("session-ws", branch="feat/session-ws", push=True)
        rec_active = self._eval(clone, sessions=[{
            "session_id": "sess-1", "status": "running", "workspace": str(clone),
        }])
        self.assertEqual(rec_active["classification"], "protected")
        self.assertIn("active_session", rec_active["reasons"])

        rec_int = self._eval(clone, sessions=[{
            "session_id": "sess-2", "status": "interrupted", "workspace": str(clone),
        }])
        self.assertEqual(rec_int["classification"], "protected")
        self.assertIn("interrupted_session", rec_int["reasons"])

        # Live process holding cwd inside workspace
        proc = subprocess.Popen(["sleep", "30"], cwd=str(clone))
        try:
            reg = mod.load_registry(self.registry_path, self.account, str(self.home), self.uid)
            rec_proc = mod.evaluate_workspace(
                str(clone), account=self.account, home=str(self.home),
                expected_uid=self.uid, policy=self.policy, registry=reg,
                sessions=[], now=self.now, verify_remote=True,
            )
            self.assertEqual(rec_proc["classification"], "protected")
            self.assertIn("active_process", rec_proc["reasons"])
            self.assertIn(proc.pid, rec_proc["active_pids"])
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_dirty_untracked_ignored_unique_and_cache(self) -> None:
        clone = self._make_clone(
            "artifacts-ws", branch="feat/artifacts-ws", push=True,
            gitignore="__pycache__/\n*.pyc\n.env.local\nnotes.secret\n",
        )
        # Regenerable Python cache alone does NOT block eligibility.
        pycache = clone / "__pycache__"
        pycache.mkdir()
        (pycache / "mod.pyc").write_bytes(b"\x00\x01")
        self._age_tree(clone, self.old_epoch)
        rec_cache = self._eval(clone)
        self.assertEqual(rec_cache["ignored_cache_count"], 1)
        self.assertEqual(rec_cache["ignored_unique_count"], 0)
        self.assertEqual(rec_cache["classification"], "eligible_cleanup")

        # Unique ignored artifact blocks cleanup.
        (clone / ".env.local").write_text("KEY=value\n", encoding="utf-8")
        self._age_tree(clone, self.old_epoch)
        rec_ign = self._eval(clone)
        self.assertEqual(rec_ign["classification"], "protected")
        self.assertIn("ignored_unique_artifacts", rec_ign["reasons"])
        (clone / ".env.local").unlink()

        # Untracked file blocks cleanup.
        (clone / "untracked.txt").write_text("draft\n", encoding="utf-8")
        self._age_tree(clone, self.old_epoch)
        rec_ut = self._eval(clone)
        self.assertEqual(rec_ut["classification"], "protected")
        self.assertIn("untracked_files", rec_ut["reasons"])
        (clone / "untracked.txt").unlink()

        # Dirty tracked file blocks cleanup even past retention.
        (clone / "README.md").write_text("modified\n", encoding="utf-8")
        self._age_tree(clone, self.old_epoch)
        rec_dirty = self._eval(clone)
        self.assertEqual(rec_dirty["classification"], "protected")
        self.assertIn("dirty_worktree", rec_dirty["reasons"])

    def test_unpublished_branch_and_standalone_extra_local_branch(self) -> None:
        unpushed = self._make_clone("unpushed", branch="feat/unpushed", push=False)
        rec_missing = self._eval(unpushed)
        self.assertEqual(rec_missing["classification"], "protected")
        self.assertIn("remote_branch_missing", rec_missing["reasons"])

        # Push branch, then add one more local commit without pushing.
        _git(unpushed, "push", "-u", "origin", "feat/unpushed")
        (unpushed / "extra.txt").write_text("unpushed\n", encoding="utf-8")
        _git(unpushed, "add", "extra.txt")
        _git(unpushed, "commit", "-m", "ahead")
        self._age_tree(unpushed, self.old_epoch)
        rec_ahead = self._eval(unpushed)
        self.assertEqual(rec_ahead["classification"], "protected")
        self.assertIn("unpublished_commits", rec_ahead["reasons"])
        self.assertEqual(rec_ahead["unpublished_commits"], 1)

        # Standalone clone with clean pushed HEAD but another unpushed local branch.
        multi = self._make_clone("multi-branch", branch="feat/multi-pub", push=True)
        _git(multi, "checkout", "-b", "feat/local-only")
        (multi / "local.txt").write_text("local\n", encoding="utf-8")
        _git(multi, "add", "local.txt")
        _git(multi, "commit", "-m", "local only")
        _git(multi, "checkout", "feat/multi-pub")
        self._age_tree(multi, self.old_epoch)
        rec_multi = self._eval(multi)
        self.assertEqual(rec_multi["classification"], "protected")
        self.assertIn("unpublished_commits", rec_multi["reasons"])
        self.assertIn("feat/local-only", rec_multi["unpublished_branches"])

    def test_detached_and_ambiguous_git_state(self) -> None:
        clone = self._make_clone("ambiguous-ws", branch="feat/ambiguous", push=True)
        head = _git(clone, "rev-parse", "HEAD")
        _git(clone, "checkout", "--detach", head)
        self._age_tree(clone, self.old_epoch)
        rec_det = self._eval(clone)
        self.assertEqual(rec_det["classification"], "protected")
        self.assertTrue(rec_det["detached_head"])
        self.assertIn("ambiguous_git_state", rec_det["reasons"])

        _git(clone, "checkout", "feat/ambiguous")
        (clone / ".git" / "MERGE_HEAD").write_text(head + "\n", encoding="utf-8")
        self._age_tree(clone, self.old_epoch)
        rec_merge = self._eval(clone)
        self.assertIn("merge_in_progress", rec_merge["ambiguous_states"])
        self.assertEqual(rec_merge["classification"], "protected")

    def test_missing_and_inaccessible_remote(self) -> None:
        no_rem = self._make_clone("no-remote", branch="feat/no-rem", push=False)
        _git(no_rem, "remote", "remove", "origin")
        self._age_tree(no_rem, self.old_epoch)
        rec_no = self._eval(no_rem)
        self.assertEqual(rec_no["classification"], "protected")
        self.assertIn("no_remote", rec_no["reasons"])

        bad_rem = self._make_clone("bad-remote", branch="feat/bad-rem", push=False)
        _git(bad_rem, "remote", "set-url", "origin", str(self.root / "nonexistent.git"))
        self._age_tree(bad_rem, self.old_epoch)
        rec_bad = self._eval(bad_rem)
        self.assertEqual(rec_bad["classification"], "protected")
        self.assertIn("remote_inaccessible", rec_bad["reasons"])

    def test_symlink_and_path_traversal_and_swap_between_plan_and_apply(self) -> None:
        target = self.root / "outside-precious"
        target.mkdir()
        (target / "keep.txt").write_text("keep\n", encoding="utf-8")
        link = self.managed_root / "symlink-ws"
        link.symlink_to(target)
        rec_link = self._eval(link)
        self.assertEqual(rec_link["classification"], "protected")
        self.assertIn("symlink_path", rec_link["reasons"])

        # Traversal path rejected
        traversal = str(self.managed_root / ".." / "outside-precious")
        rec_trav = self._eval(Path(traversal))
        self.assertEqual(rec_trav["classification"], "protected")
        self.assertIn("traversal_path", rec_trav["reasons"])

        # Swap real eligible directory for a symlink between plan and apply
        clone = self._make_clone("swap-ws", branch="feat/swap-ws", push=True)
        rec = self._eval(clone)
        self.assertTrue(rec["eligible_for_cleanup"])
        plan = mod.build_plan({"observed_at": self.now_iso, "linux_account": self.account, "workspaces": [rec]}, self.policy)
        moved = self.root / "moved-real"
        clone.rename(moved)
        clone.symlink_to(target)
        res = mod.apply_plan(
            plan, account=self.account, home=str(self.home), expected_uid=self.uid,
            policy=self.policy, registry_path=self.registry_path,
            execute=True, approve_plan_id=plan["plan_id"], now_iso=self.now_iso,
        )
        self.assertEqual(res["summary"]["by_status"]["skipped_symlink_or_traversal"], 1)
        self.assertTrue((target / "keep.txt").exists())

    def test_cross_account_ownership_mismatch(self) -> None:
        clone = self._make_clone("wrong-owner-ws", branch="feat/owner-ws", push=True)
        real_lstat = os.lstat

        def fake_lstat(path, *args, **kwargs):
            st = real_lstat(path, *args, **kwargs)
            if os.path.normpath(str(path)) == os.path.normpath(str(clone)):
                return SimpleNamespace(
                    st_mode=st.st_mode, st_uid=self.uid + 999,
                    st_dev=st.st_dev, st_ino=st.st_ino, st_mtime=st.st_mtime,
                )
            return st

        with patch.object(mod.os, "lstat", side_effect=fake_lstat):
            rec = self._eval(clone)
        self.assertEqual(rec["classification"], "protected")
        self.assertIn("wrong_owner", rec["reasons"])

        # Plan for another account rejected outright.
        good_rec = self._eval(clone)
        plan = mod.build_plan({"observed_at": self.now_iso, "linux_account": self.account, "workspaces": [good_rec]}, self.policy)
        with self.assertRaises(mod.CleanupError):
            mod.apply_plan(
                plan, account="ai-other", home=str(self.home), expected_uid=self.uid,
                policy=self.policy, registry_path=self.registry_path,
                execute=False, now_iso=self.now_iso,
            )

    def test_workspace_changed_between_plan_and_apply(self) -> None:
        clone = self._make_clone("changed-ws", branch="feat/changed-ws", push=True)
        rec = self._eval(clone)
        plan = mod.build_plan({"observed_at": self.now_iso, "linux_account": self.account, "workspaces": [rec]}, self.policy)

        # Push a brand new commit after planning -> snapshot_digest changes.
        (clone / "new.txt").write_text("new\n", encoding="utf-8")
        _git(clone, "add", "new.txt")
        env = {"GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"}
        _git(clone, "commit", "-m", "post-plan commit", env=env)
        _git(clone, "push", "origin", "feat/changed-ws")
        self._age_tree(clone, self.old_epoch)

        res = mod.apply_plan(
            plan, account=self.account, home=str(self.home), expected_uid=self.uid,
            policy=self.policy, registry_path=self.registry_path,
            execute=True, approve_plan_id=plan["plan_id"], now_iso=self.now_iso,
        )
        self.assertEqual(res["summary"]["by_status"]["skipped_changed_since_plan"], 1)
        self.assertTrue(clone.exists())

    def test_legacy_unregistered_and_explicit_adoption(self) -> None:
        legacy_root = self.home / "GitHub"
        legacy_clone = self._make_clone("legacy-clean", branch="feat/legacy", parent=legacy_root, push=True)
        rec_before = self._eval(legacy_clone)
        self.assertEqual(rec_before["classification"], "legacy_candidate_requires_adoption")
        self.assertFalse(rec_before["eligible_for_cleanup"])
        self.assertIn("unregistered", rec_before["reasons"])

        adopted = mod.adopt_workspaces(
            [str(legacy_clone)], "clone",
            account=self.account, home=str(self.home), expected_uid=self.uid,
            registry_path=self.registry_path, policy=self.policy,
            note="Reviewed legacy clone",
        )
        self.assertEqual(adopted["adopted_count"], 1)
        self.assertEqual(stat.S_IMODE(self.registry_path.stat().st_mode), 0o600)

        rec_after = self._eval(legacy_clone)
        self.assertTrue(rec_after["registered"])
        self.assertEqual(rec_after["classification"], "eligible_cleanup")

    def test_protected_216_and_omnigent_history_and_policy_guards(self) -> None:
        p216 = self._make_clone("task-216-work", branch="feature/216-worker-routing", push=True)
        rec_216 = self._eval(p216)
        self.assertEqual(rec_216["classification"], "protected")
        self.assertIn("protected_branch_pattern", rec_216["reasons"])
        self.assertIn("protected_path_pattern", rec_216["reasons"])

        rec_omni = self._eval(self.home / ".omnigent")
        self.assertEqual(rec_omni["classification"], "protected")
        self.assertIn("protected_path", rec_omni["reasons"])

        bad_policy = dict(self.policy, allow_age_only_deletion=True)
        with self.assertRaises(mod.CleanupError):
            mod.validate_policy(bad_policy, self.account, str(self.home))

        auto_policy = dict(self.policy, auto_delete_enabled=True)
        with self.assertRaises(mod.CleanupError):
            mod.validate_policy(auto_policy, self.account, str(self.home))

    def test_provision_idempotent_base_repo_and_worktree_and_216_contract(self) -> None:
        # Use a matching bare remote path so mismatch guard passes for valid requests
        # and still rejects mismatched URLs.
        repo_remote = self.root / "RayzorDuff" / "RootedOps.git"
        repo_remote.parent.mkdir(parents=True, exist_ok=True)
        repo_remote.mkdir()
        _git(repo_remote, "init", "--bare", "-b", "main")
        ws_request = {
            "repository": "RayzorDuff/RootedOps",
            "base_ref": "main",
            "owner_linux_account": self.account,
            "omnigent_host_name": self.account,
            "isolation": "omnigent-git-worktree",
            "branch": "omnigent/task-212-demo",
            "write_access": True,
        }
        # Mismatched clone URL is rejected fail-closed.
        with self.assertRaises(mod.CleanupError):
            mod.provision_workspace(
                account=self.account, home=str(self.home), expected_uid=self.uid,
                policy=self.policy, registry_path=self.registry_path,
                clone_url="file://" + str(self.remote), create_worktree=True,
                dry_run=True, workspace_request=ws_request,
            )
        # Dry-run creates nothing.
        dry = mod.provision_workspace(
            account=self.account, home=str(self.home), expected_uid=self.uid,
            policy=self.policy, registry_path=self.registry_path,
            clone_url="file://" + str(repo_remote), create_worktree=True,
            dry_run=True, workspace_request=ws_request,
        )
        self.assertEqual(dry["base_repo_status"], "planned_clone")
        self.assertEqual(dry["worktree_status"], "planned_worktree")
        self.assertFalse(Path(dry["base_repo_path"]).exists())
        self.assertFalse(self.registry_path.exists())

        # Seed remote main branch so clone + worktree succeed.
        seed = self.root / "seed-repo"
        _git(self.root, "clone", str(repo_remote), str(seed))
        _git(seed, "checkout", "-B", "main")
        (seed / "README.md").write_text("seed\n", encoding="utf-8")
        _git(seed, "add", ".")
        _git(seed, "commit", "-m", "initial")
        _git(seed, "push", "-u", "origin", "main")

        # First real provision clones base_repo and creates isolated worktree.
        res1 = mod.provision_workspace(
            account=self.account, home=str(self.home), expected_uid=self.uid,
            policy=self.policy, registry_path=self.registry_path,
            repository="RayzorDuff/RootedOps",
            clone_url="file://" + str(repo_remote),
            base_ref="main",
            branch="omnigent/task-212-demo",
            task_id="task-212-demo",
            project_id="proj-rootedops",
            create_worktree=True,
        )
        self.assertEqual(res1["base_repo_status"], "cloned")
        self.assertEqual(res1["worktree_status"], "created")
        self.assertTrue(res1["base_repo_protected"])
        self.assertFalse(res1["permission_contract"]["unattended_execution_authorized"])
        self.assertEqual(res1["permission_contract"]["mode"], "supervised_approval")

        # Base repo is strictly protected from cleanup!
        base_rec = self._eval(Path(res1["base_repo_path"]))
        self.assertEqual(base_rec["classification"], "protected")
        self.assertIn("role_protected", base_rec["reasons"])

        # Second call is idempotent and does not recreate or duplicate.
        res2 = mod.provision_workspace(
            account=self.account, home=str(self.home), expected_uid=self.uid,
            policy=self.policy, registry_path=self.registry_path,
            repository="RayzorDuff/RootedOps",
            clone_url="file://" + str(repo_remote),
            base_ref="main",
            branch="omnigent/task-212-demo",
            task_id="task-212-demo",
            project_id="proj-rootedops",
            create_worktree=True,
        )
        self.assertEqual(res2["base_repo_status"], "already_exists")
        self.assertEqual(res2["worktree_status"], "already_exists")
        self.assertEqual(res1["base_repo_path"], res2["base_repo_path"])
        self.assertEqual(res1["worktree_path"], res2["worktree_path"])

        # Cross-account workspace_request is refused.
        bad_req = dict(ws_request, owner_linux_account="ai-other")
        with self.assertRaises(mod.CleanupError):
            mod.provision_workspace(
                account=self.account, home=str(self.home), expected_uid=self.uid,
                policy=self.policy, registry_path=self.registry_path,
                clone_url="file://" + str(repo_remote),
                workspace_request=bad_req,
            )

    def test_sanitize_remote_credentials_and_operator_streaming_interface(self) -> None:
        self.assertEqual(
            mod.sanitize_remote_url("https://user:supersecret@github.com/RayzorDuff/RootedOps.git"),
            "https://***@github.com/RayzorDuff/RootedOps.git",
        )
        self.assertEqual(
            mod.normalize_repository_id("https://user:supersecret@github.com/RayzorDuff/RootedOps.git"),
            "github.com/RayzorDuff/RootedOps",
        )
        fake_report = {
            "schema_version": 1, "observed_at": self.now_iso,
            "linux_account": "ai-rooted", "status": "ok",
            "auto_delete_enabled": False,
            "summary": {"total_workspaces": 0, "total_bytes": 0, "reclaimable_bytes": 0, "by_classification": {}},
            "workspaces": [],
        }
        with patch.object(sys, "argv", ["ai_workspace_cleanup.py", "inventory", "--account", "ai-rooted", "--format", "text"]), \
             patch.object(mod, "invoke_worker_inventory", return_value=fake_report) as mock_inv, \
             redirect_stdout(io.StringIO()) as out:
            self.assertEqual(mod.main(), 0)
        mock_inv.assert_called_once()
        self.assertIn("Account: ai-rooted", out.getvalue())

    def test_interrupted_receipt_resumes_cleanly(self) -> None:
        c1 = self._make_clone("int-c1", branch="feat/int-c1", push=True)
        c2 = self._make_clone("int-c2", branch="feat/int-c2", push=True)
        r1, r2 = self._eval(c1), self._eval(c2)
        plan = mod.build_plan(
            {"observed_at": self.now_iso, "linux_account": self.account, "workspaces": [r1, r2]},
            self.policy,
        )
        receipt_dir = self.root / "int-rcpt"
        receipt_dir.mkdir(mode=0o700)
        receipt_path = receipt_dir / "rcpt.json"

        # Simulate prior interrupted run that removed c1 and stopped before c2.
        mod.apply_plan(
            plan, account=self.account, home=str(self.home), expected_uid=self.uid,
            policy=self.policy, registry_path=self.registry_path,
            execute=True, approve_plan_id=plan["plan_id"],
            workspace_ids=[r1["workspace_id"]],
            receipt_path=receipt_path, now_iso=self.now_iso,
        )
        self.assertFalse(c1.exists())
        self.assertTrue(c2.exists())

        # Re-running full plan idempotently completes c2 and reports c1 already_absent.
        res = mod.apply_plan(
            plan, account=self.account, home=str(self.home), expected_uid=self.uid,
            policy=self.policy, registry_path=self.registry_path,
            execute=True, approve_plan_id=plan["plan_id"],
            receipt_path=receipt_path, now_iso=self.now_iso,
        )
        self.assertEqual(res["status"], "completed")
        self.assertFalse(c2.exists())
        by_id = {e["workspace_id"]: e["status"] for e in res["entries"]}
        self.assertEqual(by_id[r1["workspace_id"]], "already_absent")
        self.assertEqual(by_id[r2["workspace_id"]], "removed")

    def test_stash_protects_and_provision_reuses_adopted_base_repo(self) -> None:
        clone = self._make_clone("stashed-ws", branch="feat/stashed", push=True)
        (clone / "README.md").write_text("stash me\n", encoding="utf-8")
        _git(clone, "stash", "push", "-m", "wip")
        self._age_tree(clone, self.old_epoch)
        rec_stash = self._eval(clone)
        self.assertEqual(rec_stash["classification"], "protected")
        self.assertIn("stash_present", rec_stash["reasons"])

        # Adopt an existing legacy base checkout and confirm provision reuses it.
        legacy_base = self.home / "RootedOps-project"
        _git(self.root, "clone", str(self.remote), str(legacy_base))
        _git(legacy_base, "checkout", "main")
        mod.adopt_workspaces(
            [str(legacy_base)], "base_repo",
            account=self.account, home=str(self.home), expected_uid=self.uid,
            registry_path=self.registry_path, policy=self.policy,
            note="Adopted legacy base repository",
        )
        reused = mod.provision_workspace(
            account=self.account, home=str(self.home), expected_uid=self.uid,
            policy=self.policy, registry_path=self.registry_path,
            clone_url="file://" + str(self.remote),
            base_ref="main",
            dry_run=True,
        )
        self.assertEqual(reused["base_repo_status"], "already_exists")
        self.assertEqual(reused["base_repo_path"], str(legacy_base.resolve()))
        self.assertTrue(reused["base_repo_protected"])


if __name__ == "__main__":
    unittest.main()
