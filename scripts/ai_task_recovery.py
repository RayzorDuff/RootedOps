#!/usr/bin/env python3
"""Interrupted-task recovery and reassignment for Omnigent workers (#216).

When a native worker stops mid-task (allowance exhaustion, disconnection,
crash), its unpublished work lives only in its workspace. This utility turns
that workspace into a verified, published checkpoint and hands the *task*
(never the conversation) to a replacement worker, using the durable
orchestration store (``ai_worker_orchestration``) rather than a second state
machine.

Steps, each recorded in the store and the recovery receipt:

1. identify the task and its native attempt; record the structured failure
   (for example ``usage_limit_reached``) that ended it;
2. establish quiescence: the native session is ended or idle, no process of
   this account holds the workspace, and two inventories taken apart agree;
3. inventory the workspace: repository, branch, base ancestry, committed but
   unpublished commits, staged, unstaged and untracked files, stashes, and
   sensitive-looking paths (by name and content pattern; contents never logged);
4. snapshot it without touching the worktree or its index: a restricted
   directory (patches, untracked archive, receipt) and a local Git snapshot
   commit built from a temporary index, kept under ``refs/rootedops/recovery/``;
5. publish the reviewed snapshot to the task branch (fast-forward only, never
   forced), verify it with ``git ls-remote`` and record a checkpoint receipt;
6. record incomplete or uncertain external effects (never replayed);
7. release the previous reservation (ending the attempt consumes it), feed the
   task's quota failures into routing and prepare the orchestration handoff,
   which recalculates replacements (free and local tiers first, metered never);
8. write a continuation handoff for the replacement worker; with operator
   authorization, reserve, approve and provision the replacement workspace at
   the exact recovered commit.

Publication, quiescence attestation and replacement require an operator-issued
``rootedops.recovery_authorization`` scoped to the task and account. A dry run
(``plan``) inspects and reports without writing anything. One recovery per
task runs at a time (enforced by the database); a repeated request for the same
attempt and workspace state returns the earlier receipt. Nothing here launches
a session: dispatch stays a supervised operator step.
"""

import argparse
import contextlib
import datetime as dt
import fnmatch
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

_HERE = Path(__file__).resolve().parent


def _load(name, filename):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _HERE / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


orch = _load("ai_worker_orchestration", "ai_worker_orchestration.py")
cleanup = _load("ai_workspace_cleanup", "ai_workspace_cleanup.py")
routing = orch.routing

SCHEMA_VERSION = 1
INVENTORY_KIND = "rootedops.recovery_inventory"
PLAN_KIND = "rootedops.recovery_plan"
RECEIPT_KIND = "rootedops.recovery_receipt"
CONTINUATION_KIND = "rootedops.continuation_handoff"
AUTHORIZATION_KIND = "rootedops.recovery_authorization"
ACTIONS = ("publish", "attest_quiescent", "exclude_sensitive", "handoff", "provision")
SESSION_ENDED = ("ended", "closed", "failed", "quota_exhausted", "idle", "not_found")
SESSION_ACTIVE = ("running", "active", "starting", "awaiting_input")
DEFAULT_MIN_IDLE_SECONDS = 120
MAX_SCAN_BYTES = 512 * 1024
REF_PREFIX = "refs/rootedops/recovery"
SENSITIVE_NAMES = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", ".netrc",
                   "credentials*.json", "*secret*", "*.kdbx", "auth.json", "plugin-secrets.json")
SENSITIVE_CONTENT = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|gsk_[A-Za-z0-9]{40,}|sk-or-v1-[A-Za-z0-9]{32,}|AIza[0-9A-Za-z_\-]{35}"
    r"|nvapi-[A-Za-z0-9_\-]{40,}|gh[pousr]_[A-Za-z0-9]{36,}|xox[abpr]-[A-Za-z0-9-]{20,}|sk-ant-[A-Za-z0-9_\-]{40,}"
    r"|AKIA[0-9A-Z]{16}")
IN_PROGRESS_MARKERS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG")

RECOVERY_SCHEMA = """
CREATE TABLE IF NOT EXISTS recoveries (
  recovery_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  attempt_id TEXT,
  state TEXT NOT NULL,
  record TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_recovery ON recoveries(task_id) WHERE state = 'in_progress';
"""


class RecoveryError(orch.OrchestrationError):
    pass


def _require(condition, code, detail, **facts):
    if not condition:
        raise RecoveryError(code, detail, **facts)


def utc_now():
    return orch.utc_now()


iso = orch.iso
digest = orch.digest


# ------------------------------------------------------------------ git

def git(path, *args, check=True, env=None, input_=None):
    base = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    base.pop("GIT_DIR", None)
    base.pop("GIT_INDEX_FILE", None)
    base.update(env or {})
    proc = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=path, env=base, capture_output=True,
                          input=input_, check=False)
    if check and proc.returncode:
        raise RecoveryError("git_failed", f"git {args[0]} failed", stderr=proc.stderr.decode(errors="replace")[-400:])
    return proc


def _text(proc):
    return proc.stdout.decode("utf-8", errors="replace").strip()


GIT_PROBE_FILE = re.compile(r"^(?:.*/)?mtime-test-[A-Za-z0-9]{6}/(?:newfile|new-dir/new)$")


def _git_probe_leftover(path, name):
    """Scratch files of ``git update-index --test-untracked-cache``, left when the probe is interrupted.

    Omnigent's runner starts that probe in every workspace, so stopping a session can leave them behind.
    """
    if not GIT_PROBE_FILE.match(name):
        return False
    try:
        info = os.lstat(os.path.join(path, name))
    except FileNotFoundError:
        return True  # the probe removed it between the listing and here
    return stat.S_ISREG(info.st_mode) and info.st_size <= 16


def _status_entries(path):
    """Porcelain v1 -z entries: (index_status, worktree_status, path)."""
    raw = git(path, "status", "--porcelain=v1", "-z", "--untracked-files=all").stdout.decode("utf-8", "replace")
    parts, out, i = raw.split("\0"), [], 0
    while i < len(parts):
        item = parts[i]
        if len(item) < 4:
            i += 1
            continue
        x, y, name = item[0], item[1], item[3:]
        if not (x == "?" and _git_probe_leftover(path, name)):
            out.append((x, y, name))
        i += 2 if x in "RC" else 1  # renames carry the original path next
    return out


def _sensitive(path, rel):
    name = os.path.basename(rel)
    if any(fnmatch.fnmatch(name, pat) for pat in SENSITIVE_NAMES):
        return "name"
    full = os.path.join(path, rel)
    try:
        if os.path.islink(full) or not os.path.isfile(full) or os.path.getsize(full) > MAX_SCAN_BYTES:
            return None
        with open(full, "rb") as fh:
            data = fh.read(MAX_SCAN_BYTES)
    except OSError:
        return "unreadable"
    if b"\0" in data[:4096]:
        return None
    return "content" if SENSITIVE_CONTENT.search(data.decode("utf-8", "replace")) else None


def _file_digest(path, rel):
    full = os.path.join(path, rel)
    try:
        st = os.lstat(full)
    except FileNotFoundError:
        return [rel, "deleted"]
    if stat.S_ISLNK(st.st_mode):
        return [rel, "link", os.readlink(full)]
    if stat.S_ISDIR(st.st_mode):
        return [rel, "dir"]
    h = hashlib.sha256()
    with open(full, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return [rel, oct(st.st_mode & 0o777), h.hexdigest()]


def _is_git_probe(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as handle:
            argv = handle.read().split(b"\0")
    except FileNotFoundError:
        return True  # already gone
    except OSError:
        return False
    return os.path.basename(argv[0]) == b"git" and b"update-index" in argv and b"--test-untracked-cache" in argv


def _wait_for_git_probes(path, uid, *, timeout=60, sleep=time.sleep):
    """Let git's untracked-cache probe finish when it is the only thing still holding the workspace.

    It outlives the Omnigent runner that started it by a few seconds. Any other process is left to refuse.
    """
    deadline = time.monotonic() + timeout
    while True:
        pids = cleanup.collect_process_references([path], uid).get(os.path.realpath(path), [])
        if not pids or not all(_is_git_probe(pid) for pid in pids) or time.monotonic() >= deadline:
            return
        sleep(1)


def inventory_workspace(path, *, base_sha=None, remote_branch_sha=None, current_uid=None, process_refs=None):
    """Read-only inventory of a previous attempt's workspace.

    ``remote_branch_sha`` is the task branch's published head (from ``git
    ls-remote``) or None when it was never published. ``process_refs`` is
    injectable for tests; by default this account's /proc is inspected.
    """
    current_uid = os.getuid() if current_uid is None else current_uid
    if process_refs is None and os.path.isdir(path):
        _wait_for_git_probes(path, current_uid)  # before listing files: the probe creates and removes its own
    out = {"kind": INVENTORY_KIND, "schema_version": SCHEMA_VERSION, "path": path, "observed_at": iso(utc_now()),
           "status": "ok", "problems": []}
    try:
        st = os.stat(path)
    except FileNotFoundError:
        out.update(status="missing")
        out["problems"].append(routing.reason("workspace_missing", "the previous workspace does not exist"))
        return out
    except PermissionError:
        out.update(status="inaccessible")
        out["problems"].append(routing.reason("workspace_inaccessible", "the workspace cannot be read by this account"))
        return out
    out["owner_uid"] = st.st_uid
    if st.st_uid != current_uid:
        out.update(status="cross_account")
        out["problems"].append(routing.reason(
            "cross_account_refused", "the workspace belongs to another account; run recovery as that worker "
            "account (worker-side invocation), never by reading or copying across accounts",
            owner_uid=st.st_uid))
        return out
    if not os.access(path, os.R_OK | os.X_OK):
        out.update(status="inaccessible")
        out["problems"].append(routing.reason("workspace_inaccessible", "the workspace cannot be read"))
        return out
    top = git(path, "rev-parse", "--show-toplevel", check=False)
    if top.returncode or os.path.realpath(_text(top)) != os.path.realpath(path):
        out.update(status="not_git")
        out["problems"].append(routing.reason("workspace_not_git", "the path is not the root of a Git worktree"))
        return out
    git_dir = _text(git(path, "rev-parse", "--absolute-git-dir"))
    head = _text(git(path, "rev-parse", "--verify", "-q", "HEAD", check=False)) or None
    branch = _text(git(path, "symbolic-ref", "-q", "--short", "HEAD", check=False)) or None
    remote_url = _text(git(path, "config", "--get", "remote.origin.url", check=False)) or None
    entries = _status_entries(path)
    staged = sorted({n for x, y, n in entries if x not in " ?!"})
    unstaged = sorted({n for x, y, n in entries if y not in " ?!" and x != "?"})
    untracked = sorted({n for x, y, n in entries if x == "?"})
    stashes = _text(git(path, "stash", "list", check=False)).splitlines()
    in_progress = [m for m in IN_PROGRESS_MARKERS if os.path.exists(os.path.join(git_dir, m))]
    changed = sorted(set(staged) | set(unstaged) | set(untracked))
    sensitive = [{"path": rel, "basis": basis} for rel in changed if (basis := _sensitive(path, rel))]
    base_ok = ahead = None
    if base_sha and head:
        known = git(path, "cat-file", "-e", f"{base_sha}^{{commit}}", check=False).returncode == 0
        base_ok = known and git(path, "merge-base", "--is-ancestor", base_sha, head, check=False).returncode == 0
        if base_ok:
            ahead = int(_text(git(path, "rev-list", "--count", f"{base_sha}..{head}")))
    unpublished, own_snapshot = None, False
    if head and remote_branch_sha:
        present = git(path, "cat-file", "-e", f"{remote_branch_sha}^{{commit}}", check=False).returncode == 0
        own_snapshot = present and bool(_text(git(path, "for-each-ref", "--points-at", remote_branch_sha,
                                                  REF_PREFIX, check=False))) \
            and git(path, "merge-base", "--is-ancestor", head, remote_branch_sha, check=False).returncode == 0
        if own_snapshot:
            unpublished = 0  # an earlier recovery of this workspace published everything up to HEAD
        elif present and git(path, "merge-base", "--is-ancestor", remote_branch_sha, head,
                             check=False).returncode == 0:
            unpublished = int(_text(git(path, "rev-list", "--count", f"{remote_branch_sha}..{head}")))
        else:
            out["problems"].append(routing.reason("remote_diverged", "the published task branch is not an ancestor "
                                                  "of the workspace head"))
    elif head:
        unpublished = ahead
    mtimes = []
    for rel in changed:
        with contextlib.suppress(OSError):
            mtimes.append(os.lstat(os.path.join(path, rel)).st_mtime)
    refs = process_refs if process_refs is not None else \
        cleanup.collect_process_references([path], current_uid).get(os.path.realpath(path), [])
    state_digest = digest({"head": head, "branch": branch, "staged": staged,
                           "files": [_file_digest(path, rel) for rel in changed], "stashes": stashes})
    out.update({
        "realpath": os.path.realpath(path), "git_dir": git_dir, "repository": cleanup.normalize_repository_id(remote_url),
        "branch": branch, "detached_head": branch is None, "head_rev": head, "base_rev": base_sha,
        "base_is_ancestor": base_ok, "commits_ahead_of_base": ahead, "remote_branch_rev": remote_branch_sha,
        "unpublished_commits": unpublished, "remote_is_recovery_snapshot": own_snapshot, "staged": staged, "unstaged": unstaged, "untracked": untracked,
        "stash_count": len(stashes), "in_progress_operations": in_progress, "sensitive_paths": sensitive,
        "last_write": iso(dt.datetime.fromtimestamp(max(mtimes), dt.timezone.utc)) if mtimes else None,
        "process_references": list(refs), "state_digest": state_digest,
        "has_unpublished_work": bool(changed or stashes or (unpublished or 0) > 0),
    })
    if in_progress:
        out["problems"].append(routing.reason("git_operation_in_progress", "a merge, rebase or similar operation is "
                                              "unfinished; resolve it by hand", operations=in_progress))
    if stashes:
        out["problems"].append(routing.reason("stash_present", "stashes are not published automatically; apply or "
                                              "export them by hand", count=len(stashes)))
    return out


# ------------------------------------------------------------ quiescence

def assess_quiescence(first, second, session, *, now, min_idle_seconds=DEFAULT_MIN_IDLE_SECONDS, attestation=None):
    """Decide whether the previous execution can no longer modify the workspace.

    ``session`` is the native session observation: ``{"status", "active_turn",
    "observed_at"}``. ``attestation`` is the validated authorization when the
    operator attests quiescence for an uncertain session.
    """
    blockers, basis = [], []
    status = (session or {}).get("status", "unknown")
    if status in SESSION_ACTIVE or (session or {}).get("active_turn"):
        blockers.append(routing.reason("session_active", "the native session reports an active turn",
                                       status=status))
    elif status in SESSION_ENDED:
        basis.append(f"native session {status}")
    elif attestation and "attest_quiescent" in attestation["actions"]:
        basis.append(f"operator attestation {attestation['authorization_id']}")
    else:
        blockers.append(routing.reason("session_state_uncertain", "the native session state is unknown; observe it "
                                       "or obtain an operator attestation", status=status))
    for inv in (first, second):
        if inv.get("process_references"):
            blockers.append(routing.reason("workspace_in_use", "a process of this account holds the workspace",
                                           pids=inv["process_references"]))
            break
    if first.get("state_digest") != second.get("state_digest"):
        blockers.append(routing.reason("workspace_changing", "the workspace changed between two inventories"))
    else:
        basis.append("two inventories agree")
    last = orch.parse_time(second.get("last_write"))
    if min_idle_seconds > 0 and last and (now - last).total_seconds() < min_idle_seconds:
        blockers.append(routing.reason("recent_writes", "files were written too recently",
                                       last_write=second.get("last_write"), min_idle_seconds=min_idle_seconds))
    return {"quiescent": not blockers, "blockers": blockers, "basis": basis, "session_status": status}


# ---------------------------------------------------------- authorization

def validate_authorization(auth, *, task_id, account, now, need=()):
    """An operator-issued authorization scoped to one task and worker account."""
    if auth is None:
        _require(not need, "recovery_authorization_required", "this step needs an operator recovery authorization",
                 actions=list(need))
        return None
    _require(isinstance(auth, dict) and auth.get("kind") == AUTHORIZATION_KIND, "recovery_authorization_invalid",
             "not a rootedops.recovery_authorization")
    for key in ("authorization_id", "operator", "approval_ref", "task_id", "linux_account", "expires_at"):
        _require(isinstance(auth.get(key), str) and auth[key], "recovery_authorization_invalid",
                 f"authorization {key} is required")
    actions = auth.get("actions")
    _require(isinstance(actions, list) and set(actions) <= set(ACTIONS), "recovery_authorization_invalid",
             "authorization actions are invalid", allowed=list(ACTIONS))
    _require(auth["task_id"] == task_id, "recovery_authorization_scope", "authorization is for another task")
    _require(auth["linux_account"] == account, "recovery_authorization_scope",
             "authorization is for another worker account")
    expires = orch.parse_time(auth["expires_at"])
    _require(expires is not None and expires > now, "recovery_authorization_expired", "authorization has expired")
    missing = [a for a in need if a not in actions]
    _require(not missing, "recovery_authorization_scope", "authorization does not cover this step", missing=missing)
    return auth


# -------------------------------------------------------------- snapshot

def snapshot(inventory, *, task_id, attempt_id, recovery_root, recovery_id, exclude=()):
    """Preserve everything: restricted copy plus a local Git snapshot commit.

    The worktree and its real index are never modified. Excluded (sensitive)
    paths are kept only in the restricted directory, never in the commit.
    """
    path = inventory["realpath"]
    root = Path(recovery_root) / task_id / recovery_id
    ref = f"{REF_PREFIX}/{task_id}/{recovery_id}"
    existing = git(path, "rev-parse", "--verify", "-q", ref, check=False)
    receipt_path = root / "snapshot.json"
    if existing.returncode == 0 and receipt_path.is_file():
        record = json.loads(receipt_path.read_text())
        if record.get("state_digest") == inventory["state_digest"]:
            return dict(record, reused=True)
    old = os.umask(0o077)
    try:
        root.mkdir(parents=True, exist_ok=True)
        os.chmod(root, 0o700)
        for parent in list(root.parents)[:2]:
            with contextlib.suppress(OSError):
                os.chmod(parent, 0o700)
        (root / "tracked.patch").write_bytes(git(path, "diff", "--binary", "HEAD").stdout
                                             if inventory["head_rev"] else b"")
        (root / "staged.patch").write_bytes(git(path, "diff", "--cached", "--binary").stdout)
        untracked = inventory["untracked"]
        if untracked:
            subprocess.run(["tar", "--null", "-T", "-", "-cf", str(root / "untracked.tar")], cwd=path,
                           input="\0".join(untracked).encode(), check=True, capture_output=True)
        (root / "inventory.json").write_text(json.dumps(inventory, indent=2, sort_keys=True))
        with tempfile.TemporaryDirectory(prefix="recovery-index-") as tmp:
            index = os.path.join(tmp, "index")
            real_index = os.path.join(inventory["git_dir"], "index")
            if os.path.exists(real_index):
                with open(real_index, "rb") as src, open(index, "wb") as dst:
                    dst.write(src.read())
            env = {"GIT_INDEX_FILE": index}
            git(path, "add", "-A", "--", ".", env=env)
            for rel in exclude:
                git(path, "rm", "-q", "--cached", "--ignore-unmatch", "--", rel, env=env)
            tree = _text(git(path, "write-tree", env=env))
        identity = {"GIT_AUTHOR_NAME": "rootedops-recovery", "GIT_AUTHOR_EMAIL": "recovery@invalid",
                    "GIT_COMMITTER_NAME": "rootedops-recovery", "GIT_COMMITTER_EMAIL": "recovery@invalid"}
        message = (f"Recovery checkpoint for {task_id} ({recovery_id})\n\nPreserved from attempt {attempt_id} "
                   f"after it stopped.\nWorkspace state digest {inventory['state_digest']}.\n")
        # Chain onto an earlier published recovery snapshot of this workspace so publication fast-forwards.
        parent = inventory["remote_branch_rev"] if inventory.get("remote_is_recovery_snapshot") \
            else inventory["head_rev"]
        parents = ["-p", parent] if parent else []
        commit = _text(git(path, "commit-tree", tree, *parents, env=identity, input_=message.encode()))
        git(path, "update-ref", ref, commit)
        files = sorted(set(_text(git(path, "diff", "--name-only", inventory["head_rev"], commit)).splitlines())) \
            if inventory["head_rev"] else []
        record = {"recovery_id": recovery_id, "snapshot_commit": commit, "snapshot_tree": tree, "snapshot_ref": ref,
                  "restricted_dir": str(root), "state_digest": inventory["state_digest"],
                  "excluded_paths": sorted(exclude), "files_in_commit": files, "reused": False}
        sums = []
        for item in sorted(root.iterdir()):
            if item.is_file() and item.name not in ("SHA256SUMS", "snapshot.json"):
                sums.append(f"{hashlib.sha256(item.read_bytes()).hexdigest()}  {item.name}")
        (root / "SHA256SUMS").write_text("\n".join(sums) + "\n")
        receipt_path.write_text(json.dumps(record, indent=2, sort_keys=True))
    finally:
        os.umask(old)
    return record


# --------------------------------------------------------------- publish

def publish(path, commit, *, remote, branch, ls_remote=None):
    """Fast-forward the task branch to ``commit``; never force. Returns the verified remote SHA."""
    _require(orch.BRANCH.fullmatch(branch or ""), "invalid_branch", "invalid task branch")
    ls_remote = ls_remote or remote_lookup(path)
    current = ls_remote(remote, branch)
    if current == commit:
        return {"remote_verified_rev": commit, "pushed": False}
    if current:
        present = git(path, "cat-file", "-e", f"{current}^{{commit}}", check=False).returncode == 0
        _require(present and git(path, "merge-base", "--is-ancestor", current, commit, check=False).returncode == 0,
                 "remote_diverged", "the published task branch has commits the recovery does not contain; "
                 "reconcile by hand (never force-pushed)", remote_rev=current)
    proc = git(path, "push", "--porcelain", remote, f"{commit}:refs/heads/{branch}", check=False)
    observed = ls_remote(remote, branch)
    _require(proc.returncode == 0 and observed == commit, "publication_failed",
             "the push was refused or not observed on the remote", observed=observed,
             stderr=proc.stderr.decode(errors="replace")[-300:])
    return {"remote_verified_rev": observed, "pushed": True}


# ------------------------------------------------------- store helpers

def _ensure_schema(store):
    with store.transaction() as db:
        for statement in [s for s in RECOVERY_SCHEMA.split(";") if s.strip()]:
            db.execute(statement)


def _begin(store, recovery_id, task_id, attempt_id, now):
    """Claim the task's single recovery slot, or return the earlier completed receipt."""
    with store.transaction() as db:
        row = db.execute("SELECT * FROM recoveries WHERE recovery_id=?", (recovery_id,)).fetchone()
        if row and row["state"] == "completed":
            return json.loads(row["record"])
        try:
            if row:
                db.execute("UPDATE recoveries SET state='in_progress', updated_at=? WHERE recovery_id=?",
                           (iso(now), recovery_id))
            else:
                db.execute("INSERT INTO recoveries VALUES (?,?,?,?,?,?,?)",
                           (recovery_id, task_id, attempt_id, "in_progress", "{}", iso(now), iso(now)))
        except sqlite3.IntegrityError:
            raise RecoveryError("recovery_in_progress", "another recovery of this task is running") from None
        store.note(task_id, "recovery_started", now, actor="recovery",
                   payload={"recovery_id": recovery_id, "attempt_id": attempt_id})
    return None


def _finish(store, recovery_id, task_id, state, record, now):
    with store.transaction() as db:
        db.execute("UPDATE recoveries SET state=?, record=?, updated_at=? WHERE recovery_id=?",
                   (state, orch._dumps(record), iso(now), recovery_id))
        store.note(task_id, "recovery_" + state, now, actor="recovery",
                   payload={"recovery_id": recovery_id, "error": record.get("error")})


def _record_effects(store, task_id, attempt_id, effects, now):
    """Effects the previous attempt started but did not confirm become uncertain (never replayed)."""
    ids = []
    with store.transaction() as db:
        for effect in effects or []:
            _require(isinstance(effect, dict) and isinstance(effect.get("kind"), str)
                     and isinstance(effect.get("idempotency_key"), str), "invalid_effect",
                     "an effect needs kind and idempotency_key")
            effect_id = "eff-" + digest([task_id, effect["idempotency_key"]])[:20]
            row = db.execute("SELECT state FROM effects WHERE effect_id=?", (effect_id,)).fetchone()
            if row is None:
                db.execute("INSERT INTO effects VALUES (?,?,?,?,?,?)",
                           (effect_id, task_id, attempt_id, "uncertain",
                            orch._dumps(dict(effect, source="recovery")), iso(now)))
                store.append_event(task_id, "effect_uncertain", now, actor="recovery",
                                   payload={"effect_id": effect_id, "kind": effect["kind"]})
            ids.append(effect_id)
    return ids


def _routing_failures(store, task_id, routing_state, now):
    """Add this task's native quota/auth/context failures, tied to their workers, to routing input."""
    events = list(routing_state.get("failures", ()))
    for row in store.db.execute("SELECT f.record, a.worker FROM failures f LEFT JOIN attempts a "
                                "ON a.attempt_id=f.attempt_id WHERE f.task_id=?", (task_id,)):
        rec, worker = json.loads(row["record"]), json.loads(row["worker"]) if row["worker"] else None
        if worker and rec.get("code") in routing.FAILURE_CODES:
            event = routing.classify_failure({"code": rec["code"], "worker_id": worker["worker_id"],
                                              "occurred_at": rec.get("occurred_at")}, now=now)
            if event not in events:
                events.append(event)
    return dict(routing_state, failures=events)


# --------------------------------------------------------------- recover

def _same_repository(found, expected):
    """``github.com/OWNER/REPO`` or a local ``file://.../OWNER/REPO`` checkout of ``OWNER/REPO``."""
    return bool(found) and (found == expected or found.endswith("/" + expected))


def remote_lookup(path):
    """``git ls-remote`` run inside the workspace, so a remote name resolves against it."""
    cwd = path if path and os.path.isdir(path) and os.access(path, os.R_OK | os.X_OK) else None
    return lambda remote, branch: orch.ls_remote(remote, branch, runner=lambda argv, **kw: subprocess.run(
        argv, cwd=cwd, **kw))


def _attempt_path(attempt, workspace):
    receipt = json.loads(attempt["workspace_receipt"]) if attempt["workspace_receipt"] else {}
    return workspace or receipt.get("path")


def _target_attempt(store, task_id, attempt_id):
    if attempt_id:
        row = store.attempt(attempt_id)
        _require(row["task_id"] == task_id, "attempt_not_found", "the attempt belongs to another task")
        return row
    row = store.db.execute("SELECT * FROM attempts WHERE task_id=? AND started_at IS NOT NULL "
                           "ORDER BY number DESC LIMIT 1", (task_id,)).fetchone()
    return row or store.latest_attempt(task_id)


def plan(store, task_id, *, workspace=None, attempt_id=None, session=None, remote_branch_sha=None,
         now=None, current_uid=None, process_refs=None, second_inventory=None,
         min_idle_seconds=DEFAULT_MIN_IDLE_SECONDS):
    """Dry run: inventory and blockers, with no writes to the store, workspace or remote."""
    now = now or utc_now()
    task = store.task(task_id)
    attempt = _target_attempt(store, task_id, attempt_id)
    _require(attempt is not None, "attempt_not_found", "the task has no attempt to recover")
    worker = json.loads(attempt["worker"])
    ws_receipt = json.loads(attempt["workspace_receipt"]) if attempt["workspace_receipt"] else None
    path = workspace or (ws_receipt or {}).get("path")
    _require(path, "workspace_unknown", "no workspace path is recorded for the attempt; give --workspace")
    blockers = []
    if ws_receipt and workspace and os.path.realpath(workspace) != os.path.realpath(ws_receipt["path"]):
        blockers.append(routing.reason("workspace_mismatch", "the given workspace is not the attempt's recorded "
                                       "workspace", recorded=ws_receipt["path"]))
    inv = inventory_workspace(path, base_sha=task.get("source_revision"), remote_branch_sha=remote_branch_sha,
                              current_uid=current_uid, process_refs=process_refs)
    blockers += inv["problems"]
    if inv["status"] == "ok" and task.get("repository"):
        if not _same_repository(inv["repository"], task["repository"]):
            blockers.append(routing.reason("repository_mismatch", "the workspace is a checkout of another repository",
                                           found=inv["repository"], expected=task["repository"]))
        if inv["branch"] != task.get("task_branch"):
            blockers.append(routing.reason("checkout_mismatch", "the workspace is not on the task branch",
                                           found=inv["branch"], expected=task.get("task_branch")))
        if inv["base_is_ancestor"] is not True:
            blockers.append(routing.reason("checkout_mismatch", "the task's source revision is not an ancestor of "
                                           "the workspace head", source_revision=task.get("source_revision")))
    quiet = None
    if inv["status"] == "ok":
        quiet = assess_quiescence(inv, second_inventory or inv, session, now=now, min_idle_seconds=min_idle_seconds)
    active = attempt["state"] in orch.ACTIVE_ATTEMPT_STATES
    return {"kind": PLAN_KIND, "schema_version": SCHEMA_VERSION, "task_id": task_id, "task_state": task["state"],
            "attempt_id": attempt["attempt_id"], "attempt_state": attempt["state"], "worker": worker,
            "session_id": attempt["session_id"], "workspace": path, "inventory": inv, "quiescence": quiet,
            "blockers": blockers + ((quiet or {}).get("blockers") or []), "workspace_blockers": blockers,
            "attempt_must_end": active, "unresolved_effects": orch._unresolved_effects(store, task_id),
            "steps": ["record failure" if active else "attempt already ended", "snapshot", "publish task branch",
                      "record checkpoint receipt", "record uncertain effects", "prepare handoff",
                      "write continuation", "optionally reserve, approve and provision replacement"]}


def recover(store, task_id, *, recovery_root, routing_state, remote="origin", workspace=None, attempt_id=None,
            failure_event=None, session=None, authorization=None, effects=(), replacement=None, provisioner=None,
            now=None, current_uid=None, process_refs=None, second_inventory=None, ls_remote=None,
            min_idle_seconds=DEFAULT_MIN_IDLE_SECONDS, settle_seconds=0, sleep=None):
    """Run the recovery. Every refusal leaves the workspace and remote untouched."""
    now = now or utc_now()
    _ensure_schema(store)
    task = store.task(task_id)
    _require(task["state"] not in orch.TERMINAL, "task_terminal", "the task is terminal")
    attempt = _target_attempt(store, task_id, attempt_id)
    _require(attempt is not None, "attempt_not_found", "the task has no attempt to recover")
    worker = json.loads(attempt["worker"])
    need = ["publish"] if task.get("repository") else []
    auth = validate_authorization(authorization, task_id=task_id, account=worker["linux_account"], now=now, need=need)
    ls_remote = ls_remote or remote_lookup(_attempt_path(attempt, workspace))
    remote_sha = ls_remote(remote, task["task_branch"]) if task.get("repository") else None
    report = plan(store, task_id, workspace=workspace, attempt_id=attempt["attempt_id"], session=session,
                  remote_branch_sha=remote_sha, now=now, current_uid=current_uid, process_refs=process_refs,
                  second_inventory=second_inventory, min_idle_seconds=min_idle_seconds)
    inv = report["inventory"]
    if second_inventory is None and settle_seconds > 0 and inv["status"] == "ok":
        (sleep or __import__("time").sleep)(settle_seconds)
        second_inventory = inventory_workspace(inv["realpath"], base_sha=task.get("source_revision"),
                                               remote_branch_sha=remote_sha, current_uid=current_uid,
                                               process_refs=process_refs)
    hard = report["workspace_blockers"]  # quiescence is decided below, where an attestation may apply
    _require(not hard, hard[0]["code"] if hard else "", "recovery refused", blockers=hard)
    quiet = assess_quiescence(inv, second_inventory or inv, session, now=now, min_idle_seconds=min_idle_seconds,
                              attestation=auth if auth and "attest_quiescent" in auth["actions"] else None)
    _require(quiet["quiescent"], quiet["blockers"][0]["code"] if quiet["blockers"] else "", "not quiescent",
             blockers=quiet["blockers"])
    recovery_id = "rec-" + digest([task_id, attempt["attempt_id"], inv["state_digest"]])[:20]
    earlier = _begin(store, recovery_id, task_id, attempt["attempt_id"], now)
    if earlier is not None:
        return dict(earlier, duplicate=True)
    try:
        record = _run(store, task, attempt, worker, inv, quiet, auth, recovery_id, now=now, remote=remote,
                      recovery_root=recovery_root, routing_state=routing_state, failure_event=failure_event,
                      session=session, effects=effects, replacement=replacement, provisioner=provisioner,
                      ls_remote=ls_remote)
    except orch.OrchestrationError as exc:
        _finish(store, recovery_id, task_id, "failed", {"error": exc.code, "facts": exc.facts}, now)
        raise
    _finish(store, recovery_id, task_id, "completed", record, now)
    return dict(record, duplicate=False)


def _run(store, task, attempt, worker, inv, quiet, auth, recovery_id, *, now, remote, recovery_root, routing_state,
         failure_event, session, effects, replacement, provisioner, ls_remote):
    task_id, attempt_id = task["task_id"], attempt["attempt_id"]
    steps = []
    if attempt["state"] in orch.ACTIVE_ATTEMPT_STATES:
        _require(failure_event is not None, "attempt_active",
                 "the attempt is still active; supply the structured failure that ended it")
        out = orch.record_failure(store, task_id, failure_event, now=now, actor="recovery")
        steps.append({"step": "failure_recorded", "category": out["failure"]["category"],
                      "failure_id": out["failure"]["failure_id"]})
        _require(store.attempt(attempt_id)["state"] == "ended", "attempt_active",
                 "this failure does not end the attempt (for example a rate limit); wait or record its end",
                 category=out["failure"]["category"])
    else:
        steps.append({"step": "attempt_already_ended"})
    exclude = [s["path"] for s in inv["sensitive_paths"]]
    if exclude:
        steps.append({"step": "sensitive_paths_withheld", "paths": exclude})
    snap = snapshot(inv, task_id=task_id, attempt_id=attempt_id, recovery_root=recovery_root,
                    recovery_id=recovery_id, exclude=exclude)
    steps.append({"step": "snapshot", "commit": snap["snapshot_commit"], "reused": snap["reused"]})
    checkpoint = None
    if task.get("repository"):
        pub = publish(inv["realpath"], snap["snapshot_commit"], remote=remote, branch=task["task_branch"],
                      ls_remote=ls_remote)
        steps.append({"step": "published", **pub})
        acknowledged = bool(auth and "exclude_sensitive" in auth["actions"])
        ws_receipt = json.loads(attempt["workspace_receipt"]) if attempt["workspace_receipt"] else {}
        receipt = {"kind": orch.CHECKPOINT_RECEIPT_KIND, "repository": task["repository"],
                   "branch": task["task_branch"], "commit_sha": snap["snapshot_commit"], "remote": remote,
                   "remote_verified_rev": pub["remote_verified_rev"],
                   "dirty_count": 0, "stash_count": inv["stash_count"], "unpublished_commits": 0,
                   "untracked_count": 0 if acknowledged or not exclude else len(exclude),
                   "workspace_id": ws_receipt.get("workspace_id"), "verified_at": iso(now),
                   "recovery": {"recovery_id": recovery_id, "snapshot_ref": snap["snapshot_ref"],
                                "restricted_dir": snap["restricted_dir"], "withheld_paths": exclude,
                                "withheld_acknowledged": acknowledged}}
        commits = _text(git(inv["realpath"], "log", "--format=%H %s",
                            f"{task['source_revision']}..{snap['snapshot_commit']}")).splitlines()
        checkpoint = orch.record_checkpoint(store, task_id, {
            "receipt": receipt, "completed": [f"recovered: {c}" for c in commits],
            "tests": [], "outstanding": ["review recovered changes and rerun tests"],
            "known_failures": [{"code": "interrupted", "detail": f"attempt {attempt_id} stopped before publication"}],
            "dependencies": []}, now=now, actor="recovery", remote_check=pub["remote_verified_rev"])
        steps.append({"step": "checkpoint_recorded", **{k: checkpoint[k] for k in ("checkpoint_id", "verified")}})
    effect_ids = _record_effects(store, task_id, attempt_id, effects, now)
    if effect_ids:
        steps.append({"step": "effects_recorded_uncertain", "effects": effect_ids})
    reason = store.task(task_id).get("handoff_reason") or "session_ended"
    rs = _routing_failures(store, task_id, routing_state, now)
    handoff = orch.prepare_handoff(store, task_id, reason, now=now, actor="recovery", routing_state=rs)
    steps.append({"step": "handoff_prepared", "handoff_id": handoff["handoff_id"],
                  "authorizable": handoff["authorizable"]})
    continuation = continuation_handoff(task, attempt, worker, handoff, snap, checkpoint, session)
    out_dir = Path(snap["restricted_dir"])
    (out_dir / "continuation.json").write_text(json.dumps(continuation, indent=2, sort_keys=True))
    (out_dir / "continuation.md").write_text(render_continuation(continuation))
    reservation = provisioned = None
    if replacement:
        validate_authorization(auth, task_id=task_id, account=worker["linux_account"], now=now, need=["handoff"])
        _require(handoff["authorizable"], "handoff_blocked", "the handoff is not authorizable",
                 blockers=handoff["blockers"])
        reservation = orch.authorize_handoff(store, task_id, handoff["handoff_id"], replacement, rs, now=now,
                                             actor="recovery")
        steps.append({"step": "replacement_reserved", "worker_id": replacement})
        if provisioner is not None:
            validate_authorization(auth, task_id=task_id, account=worker["linux_account"], now=now,
                                   need=["provision"])
            orch.approve(store, task_id, auth["approval_ref"], now=now, actor=auth["operator"])
            provisioned = orch.provision(store, task_id, provisioner, now=now, actor="recovery")
            steps.append({"step": "replacement_provisioned", "workspace_id": provisioned["workspace_id"]})
    return {"kind": RECEIPT_KIND, "schema_version": SCHEMA_VERSION, "recovery_id": recovery_id, "task_id": task_id,
            "recovered_at": iso(now), "previous": {"attempt_id": attempt_id, "worker": worker,
                                                   "session_id": attempt["session_id"],
                                                   "session_preserved": True},
            "quiescence": quiet, "inventory": {k: inv[k] for k in (
                "realpath", "repository", "branch", "head_rev", "base_rev", "unpublished_commits", "staged",
                "unstaged", "untracked", "stash_count", "sensitive_paths", "state_digest")},
            "snapshot": snap, "checkpoint": checkpoint, "uncertain_effects": handoff["uncertain_effects"],
            "handoff": {k: handoff[k] for k in ("handoff_id", "authorizable", "blockers", "proposed_replacement",
                                                "exclusions")},
            "reservation": reservation, "provisioned": provisioned, "continuation": continuation,
            "task_state": store.task(task_id)["state"], "steps": steps,
            "authorization": auth and {k: auth[k] for k in ("authorization_id", "operator", "approval_ref",
                                                             "actions")}}


def continuation_handoff(task, attempt, worker, handoff, snap, checkpoint, session):
    """What the replacement worker needs, independent of any native conversation."""
    return {"kind": CONTINUATION_KIND, "schema_version": SCHEMA_VERSION, "task_id": task["task_id"],
            "handoff_id": handoff["handoff_id"], "transfer": "task", "conversation_transfer": False,
            "repository": task.get("repository"), "issue": task.get("issue"), "branch": task.get("task_branch"),
            "start_from": (checkpoint or {}).get("verified") and snap["snapshot_commit"] or task.get("source_revision"),
            "objectives": task["objectives"], "outstanding_acceptance": handoff["outstanding_acceptance"],
            "recovered_files": snap["files_in_commit"], "withheld_paths": snap["excluded_paths"],
            "known_failures": handoff["known_failures"], "uncertain_effects": handoff["uncertain_effects"],
            "instructions": [
                "Start a new session in a new workspace at start_from on the task branch; the previous workspace "
                "is not reused.",
                "Review the recovered changes before building on them; they were preserved, not reviewed for "
                "correctness, and may be mid-edit.",
                "Run the affected tests first and record the result in the next checkpoint.",
                "Do not repeat any uncertain external effect; the operator resolves it first.",
                "Publish checkpoints to the task branch; never force-push."],
            "history": {"previous_attempt": attempt["attempt_id"], "previous_worker": worker["worker_id"],
                        "previous_session_id": attempt["session_id"],
                        "previous_session_status": (session or {}).get("status"),
                        "note": "The previous native conversation is preserved untouched for reference only."}}


def render_continuation(c):
    lines = [f"# Continuation of {c['task_id']}", "",
             f"- Repository: {c['repository']} (issue {c['issue']})", f"- Branch: `{c['branch']}`",
             f"- Start from: `{c['start_from']}`", f"- Previous: attempt {c['history']['previous_attempt']} on "
             f"{c['history']['previous_worker']} (session {c['history']['previous_session_id']})", "",
             "## Objectives", *[f"- {o}" for o in c["objectives"]], "",
             "## Outstanding acceptance", *([f"- {a}" for a in c["outstanding_acceptance"]] or ["- none"]), "",
             "## Recovered files", *([f"- `{f}`" for f in c["recovered_files"]] or ["- none"]), ""]
    if c["withheld_paths"]:
        lines += ["## Withheld (restricted copy only)", *[f"- `{p}`" for p in c["withheld_paths"]], ""]
    if c["uncertain_effects"]:
        lines += ["## Uncertain external effects (do not repeat)", *[f"- {e}" for e in c["uncertain_effects"]], ""]
    lines += ["## Instructions", *[f"- {i}" for i in c["instructions"]], ""]
    return "\n".join(lines)


# ------------------------------------------------------------------- CLI

def _read(path):
    return json.loads(Path(path).read_text()) if path else None


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--db", default=str(orch.DEFAULT_DB))
    sub = p.add_subparsers(dest="command", required=True)
    insp = sub.add_parser("inspect", help="read-only workspace inventory (no store needed)")
    insp.add_argument("workspace")
    insp.add_argument("--base-sha")
    insp.add_argument("--remote-branch-sha")
    for name in ("plan", "recover"):
        s = sub.add_parser(name)
        s.add_argument("task_id")
        s.add_argument("--workspace")
        s.add_argument("--attempt")
        s.add_argument("--session", help="native session observation JSON {status, active_turn, observed_at}")
        s.add_argument("--remote", default="origin")
        if name == "recover":
            s.add_argument("--failure", help="structured failure event JSON that ended the attempt")
            s.add_argument("--authorization", help="rootedops.recovery_authorization JSON")
            s.add_argument("--effects", help="JSON list of unconfirmed external effects")
            s.add_argument("--recovery-root", default=str(Path.home() / ".local/state/rootedops/recovery"))
            s.add_argument("--replacement", help="worker ID to reserve for the continuation")
            s.add_argument("--policy", required=True)
            s.add_argument("--state", required=True, help="ingested routing state JSON")
            s.add_argument("--min-idle-seconds", type=int, default=DEFAULT_MIN_IDLE_SECONDS)
            s.add_argument("--settle-seconds", type=int, default=15,
                           help="interval between the two inventories that must agree")
    args = p.parse_args(argv)
    try:
        if args.command == "inspect":
            out = inventory_workspace(args.workspace, base_sha=args.base_sha, remote_branch_sha=args.remote_branch_sha)
        else:
            store = orch.Store(args.db, create=False)
            if args.command == "plan":
                task = store.task(args.task_id)
                attempt = _target_attempt(store, args.task_id, args.attempt)
                lookup = remote_lookup(_attempt_path(attempt, args.workspace) if attempt else args.workspace)
                remote_sha = lookup(args.remote, task["task_branch"]) if task.get("repository") else None
                out = plan(store, args.task_id, workspace=args.workspace, attempt_id=args.attempt,
                           session=_read(args.session), remote_branch_sha=remote_sha)
            else:
                state = _read(args.state)
                rs = {"policy": routing.validate_policy(_read(args.policy)), "state": state, "failures": []}
                out = recover(store, args.task_id, recovery_root=args.recovery_root, routing_state=rs,
                              remote=args.remote, workspace=args.workspace, attempt_id=args.attempt,
                              failure_event=_read(args.failure), session=_read(args.session),
                              authorization=_read(args.authorization), effects=_read(args.effects) or (),
                              replacement=args.replacement, min_idle_seconds=args.min_idle_seconds,
                              settle_seconds=args.settle_seconds)
    except orch.OrchestrationError as exc:
        print(json.dumps({"error": exc.as_dict()}, indent=2, sort_keys=True))
        return 2
    print(json.dumps(out, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
