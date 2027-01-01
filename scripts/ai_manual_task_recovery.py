#!/usr/bin/env python3
"""Manual recovery of an interrupted native task that orchestration never registered (#216, #212).

A task launched by hand in Omnigent (for example an Antigravity session that
ran out of allowance) has no task record, attempt or workspace receipt, so
``ai_task_recovery.py`` cannot adopt it. This utility recovers such a task
in separately authorized stages, carrying a machine-readable receipt between
them. It reuses the workspace inventory, quiescence, authorization and
fast-forward publication of ``ai_task_recovery.py``.

Stages (each prints JSON; mutating stages are dry runs without ``--apply``):

``inspect``     source account, read-only: repository, branch, revision,
                unpublished commits, tracked changes, untracked and sensitive
                paths, unfinished Git operations and process references.
``plan``        source account, read-only: validates every argument and the
                reviewed selection, and reports what ``checkpoint`` would do.
``checkpoint``  source account: two inventories must agree and the session
                must be ended, idle or operator-attested quiet. Writes a
                restricted (0700) directory with the receipt, the snapshot
                patch and sanitized, explicitly selected session artifacts,
                and a local snapshot commit under ``refs/rootedops/``. The
                worktree, its index and its branches are never modified.
``publish``     source account, needs an authorization with ``publish``:
                pushes the snapshot to an independent recovery branch
                (fast-forward only, never forced), verifies it with ``git
                ls-remote`` and writes the continuation handoff.
``provision``   destination account, needs an authorization with
                ``provision`` naming that account: clones, or resumes a
                matching partial clone, verifies the published revision and
                creates the continuation branch at it.
``status``      read-only summary of a receipt, optionally re-verifying the
                remote revision.

Nothing here reads another account's files, copies credentials,
authentication databases, SSH keys or native session directories, changes
ownership or permissions of the source workspace, deletes a destination,
force-pushes or launches a session. Every argument is checked for literal
placeholders before anything is written.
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
import pwd
import re
import socket
import subprocess
import sys
import tempfile

_HERE = Path(__file__).resolve().parent


def _load(name, filename):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _HERE / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


rec = _load("ai_task_recovery", "ai_task_recovery.py")
orch = rec.orch
cleanup = rec.cleanup

SCHEMA_VERSION = 1
RECEIPT_KIND = "rootedops.manual_recovery_receipt"
CONTINUATION_KIND = "rootedops.continuation_handoff"
REF_PREFIX = "refs/rootedops/manual-recovery"
DEFAULT_ROOT = Path.home() / ".local" / "state" / "rootedops" / "manual-recovery"
STATES = ("checkpointed", "published", "provisioning", "provisioned")
SESSION_STATUSES = ("ended", "closed", "failed", "quota_exhausted", "idle", "not_found", "unknown")
MAX_ARTIFACT_BYTES = 1024 * 1024
TASK_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}")
IDENTITY = re.compile(r"([^<>\n]{1,100}) <([^<>\s@]{1,64}@[^<>\s@]{1,190})>")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
CONTROL = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Literal placeholders seen in copied instructions: <workspace>, {branch}, $BRANCH, `...`, YOUR_PATH.
PLACEHOLDER_CHARS = set("<>{}$`*?\"'\\")
PLACEHOLDER_WORDS = re.compile(r"(?i)placeholder|changeme|change-me|replace[-_]?me|your[-_]|\.\.\.|^todo$|^x{3,}$")
# An all-capitals word such as WORKSPACE, SOURCE_PATH or STAMP is an unexpanded variable, not a name.
UPPER_TOKEN = re.compile(r"[A-Z][A-Z_]{2,}")
# Never selectable as artifacts: credential and authentication stores, keys, native session databases.
FORBIDDEN_ARTIFACT_DIRS = (".ssh", ".gnupg", ".aws", ".config/gh", ".config/opencode-secrets",
                           ".local/share/opencode", ".omnigent", ".gemini/oauth", ".docker", ".kube")
FORBIDDEN_ARTIFACT_NAMES = rec.SENSITIVE_NAMES + ("*.db", "*.db-*", "*.sqlite", "*.sqlite3", "*token*", "*oauth*",
                                                  "*cookie*", "*.jsonl")


class ManualRecoveryError(orch.OrchestrationError):
    pass


def _require(condition, code, detail, **facts):
    if not condition:
        raise ManualRecoveryError(code, detail, **facts)


def now_utc():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def current_account():
    return pwd.getpwuid(os.geteuid()).pw_name


# ----------------------------------------------------------------- arguments

def _placeholder(value, kind="path"):
    """Unreplaced template text: <x>, {x}, $X, quotes, whitespace, '...', or an all-capitals variable word."""
    if any(ch in PLACEHOLDER_CHARS for ch in value) or any(ch.isspace() for ch in value):
        return True
    parts = [p for p in value.split("/") if p]
    if any(PLACEHOLDER_WORDS.search(p) or UPPER_TOKEN.fullmatch(p) for p in parts):
        return True
    if kind in ("branch", "task", "label"):
        # recovery/216-agy-STAMP; file names such as README.md are only checked as whole components above.
        return any(UPPER_TOKEN.fullmatch(t) and t != "HEAD" for p in parts for t in re.split(r"[-.:_]", p))
    return False


def check_value(name, value, kind):
    """Validate one operator argument before any mutation. Returns the value."""
    _require(isinstance(value, str) and value, "argument_missing", f"{name} is required", argument=name)
    _require(not _placeholder(value, kind), "placeholder_argument", f"{name} looks like an unreplaced placeholder",
             argument=name, value=value)
    if kind == "path":
        _require(os.path.isabs(value), "relative_path_refused", f"{name} must be an absolute path (commands are "
                 "not run relative to the current directory)", argument=name, value=value)
        _require(os.path.normpath(value) == value.rstrip("/") or value == "/", "path_not_normalized",
                 f"{name} must be normalized (no '..', '.' or doubled slashes)", argument=name, value=value)
    elif kind == "branch":
        _require(orch.BRANCH.fullmatch(value), "invalid_branch", f"{name} is not a valid branch name",
                 argument=name, value=value)
        ok = subprocess.run(["git", "check-ref-format", "--branch", value], capture_output=True).returncode == 0
        _require(ok, "invalid_branch", f"{name} is not a valid branch name", argument=name, value=value)
    elif kind == "task":
        _require(TASK_ID.fullmatch(value), "invalid_task_id", "task ID must be a lowercase slug such as issue-216",
                 value=value)
    elif kind == "label":
        _require(LABEL.fullmatch(value), "invalid_label", f"{name} must be a plain identifier", argument=name,
                 value=value)
    return value


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------- receipt

def _canonical(receipt):
    body = {k: v for k, v in receipt.items() if k != "receipt_sha256"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()


def seal(receipt):
    receipt["receipt_sha256"] = _sha256(_canonical(receipt))
    return receipt


def write_private_json(path, data):
    """Atomic 0600 write."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=".receipt-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def load_receipt(path):
    check_value("--receipt", str(path), "path")
    try:
        data = json.loads(Path(path).read_text())
    except FileNotFoundError:
        raise ManualRecoveryError("receipt_missing", "the receipt file does not exist", path=str(path)) from None
    except (OSError, ValueError) as exc:
        raise ManualRecoveryError("receipt_unreadable", f"cannot read the receipt: {type(exc).__name__}") from None
    _require(isinstance(data, dict) and data.get("kind") == RECEIPT_KIND, "receipt_invalid",
             "not a manual recovery receipt")
    _require(data.get("schema_version") == SCHEMA_VERSION, "receipt_invalid", "unsupported receipt schema")
    _require(data.get("receipt_sha256") == _sha256(_canonical(data)), "receipt_modified",
             "the receipt does not match its digest; use the file the previous stage wrote")
    _require(data.get("state") in STATES, "receipt_invalid", "unknown receipt state")
    return data


def _stage(receipt, stage, account, **result):
    receipt.setdefault("stages", []).append({"stage": stage, "at": now_utc().isoformat(), "account": account,
                                             **result})


# ------------------------------------------------------------------- inspect

def _published_head(workspace, ls_remote):
    """The workspace branch's head on origin (read-only ``git ls-remote``), or None."""
    if not os.access(workspace, os.R_OK | os.X_OK):
        return None
    branch = rec.git(workspace, "symbolic-ref", "-q", "--short", "HEAD", check=False)
    if branch.returncode or not orch.BRANCH.fullmatch(_text(branch)):
        return None
    with contextlib.suppress(orch.OrchestrationError, OSError):
        return (ls_remote or rec.remote_lookup(workspace))("origin", _text(branch))
    return None


def inspect(workspace, *, account=None, current_uid=None, process_refs=None, ls_remote=None):
    """Read-only inventory of the source workspace, run as the source account."""
    check_value("--workspace", workspace, "path")
    published = _published_head(workspace, ls_remote) if os.path.isdir(workspace) else None
    inv = rec.inventory_workspace(workspace, remote_branch_sha=published, current_uid=current_uid,
                                  process_refs=process_refs)
    if inv["status"] in ("inaccessible", "cross_account"):
        raise ManualRecoveryError(
            "source_not_accessible", "this account cannot read the source workspace. That is the expected account "
            "isolation: run inspect, plan, checkpoint and publish in the source account's own login shell; the "
            "destination account never reads the source workspace", status=inv["status"],
            account=account or current_account())
    _require(inv["status"] == "ok", "workspace_" + inv["status"], "the source workspace cannot be recovered",
             problems=inv["problems"])
    out = dict(inv)
    out["account"] = account or current_account()
    out["recovery_supported"] = not inv["in_progress_operations"] and not inv["stash_count"]
    return out


def _selection(inv, include_untracked, leave_untracked, leave_tracked):
    """Every untracked path must be reviewed: included or explicitly left in the original workspace."""
    for name, paths in (("--include-untracked", include_untracked), ("--leave-untracked", leave_untracked),
                        ("--leave-tracked", leave_tracked)):
        for rel in paths:
            _require(rel and not os.path.isabs(rel) and ".." not in rel.split("/") and not _placeholder(rel),
                     "invalid_selection", f"{name} takes workspace-relative paths", path=rel)
    untracked, tracked = set(inv["untracked"]), set(inv["staged"]) | set(inv["unstaged"])
    include, leave, keep_tracked = set(include_untracked), set(leave_untracked), set(leave_tracked)
    _require(not include & leave, "invalid_selection", "a path is both included and left", paths=sorted(include & leave))
    unknown = sorted((include | leave) - untracked) + sorted(keep_tracked - tracked)
    _require(not unknown, "selection_unknown_path", "selected paths are not untracked (or changed tracked) files "
             "of the workspace", paths=unknown)
    unreviewed = sorted(untracked - include - leave)
    _require(not unreviewed, "untracked_unreviewed", "review every untracked file: --include-untracked to preserve "
             "it or --leave-untracked to keep it only in the original workspace", paths=unreviewed)
    sensitive = {s["path"] for s in inv["sensitive_paths"]}
    _require(not include & sensitive, "sensitive_path_selected", "sensitive-looking files are never preserved in "
             "a checkpoint; leave them in the original workspace", paths=sorted(include & sensitive))
    tracked_sensitive = sorted((tracked & sensitive) - keep_tracked)
    _require(not tracked_sensitive, "sensitive_tracked_change", "a changed tracked file looks sensitive; leave it "
             "with --leave-tracked after review", paths=tracked_sensitive)
    return {"included_untracked": sorted(include), "left_untracked": sorted(leave),
            "left_tracked": sorted(keep_tracked), "sensitive_paths": inv["sensitive_paths"]}


def _forbidden_artifact(path):
    home = os.path.realpath(os.path.expanduser("~"))
    real = os.path.realpath(path)
    for rel in FORBIDDEN_ARTIFACT_DIRS:
        root = os.path.join(home, rel)
        if real == root or real.startswith(root + os.sep):
            return f"inside ~/{rel}"
    if any(fnmatch.fnmatch(os.path.basename(real).lower(), pat) for pat in FORBIDDEN_ARTIFACT_NAMES):
        return "credential or session database name"
    return None


def sanitize_artifact(path):
    """Read one explicitly selected text artifact; refuse secrets, redact e-mail addresses and control codes."""
    check_value("--artifact", path, "path")
    _require(os.path.lexists(path), "artifact_missing", "a selected artifact does not exist", path=path)
    _require(not os.path.islink(path) and os.path.isfile(path), "artifact_invalid",
             "an artifact must be a regular file, not a link or directory", path=path)
    reason = _forbidden_artifact(path)
    _require(reason is None, "artifact_forbidden", "credentials, keys, authentication stores and native session "
             "databases are never copied", path=path, reason=reason)
    size = os.path.getsize(path)
    _require(size <= MAX_ARTIFACT_BYTES, "artifact_too_large", "artifacts are limited to 1 MiB", path=path, size=size)
    raw = Path(path).read_bytes()
    _require(b"\0" not in raw, "artifact_invalid", "only text artifacts are supported", path=path)
    text = raw.decode("utf-8", "replace")
    _require(not rec.SENSITIVE_CONTENT.search(text), "artifact_contains_secret", "the artifact contains a "
             "credential-like value; remove it by hand and select a reviewed copy", path=path)
    text, controls = CONTROL.subn("", text)
    text, emails = EMAIL.subn("[email redacted]", text)
    data = text.encode()
    return data, {"name": os.path.basename(path), "source_path": path, "source_sha256": _sha256(raw),
                  "sha256": _sha256(data), "size": len(data), "redactions": {"email": emails, "control": controls}}


# ---------------------------------------------------------------------- plan

def plan(workspace, *, task_id, harness, session_id, recovery_branch, session_status="unknown",
         include_untracked=(), leave_untracked=(), leave_tracked=(), artifacts=(), objectives=(), remaining=(),
         uncertain_effects=(), account=None, current_uid=None, process_refs=None):
    """Read-only: validate every argument and the reviewed selection; report what checkpoint would do."""
    check_value("--task-id", task_id, "task")
    check_value("--harness", harness, "label")
    check_value("--session-id", session_id, "label")
    check_value("--recovery-branch", recovery_branch, "branch")
    _require(recovery_branch.startswith("recovery/"), "invalid_branch", "the recovery branch must start with "
             "recovery/ so it stays independent of the task branch", value=recovery_branch)
    _require(session_status in SESSION_STATUSES, "invalid_session_status", "unknown session status",
             allowed=list(SESSION_STATUSES))
    for name, items in (("--objective", objectives), ("--remaining", remaining),
                        ("--uncertain-effect", uncertain_effects)):
        for item in items:
            _require(isinstance(item, str) and item.strip() and not re.search(r"<[^>]*>|\{[^}]*\}", item),
                     "placeholder_argument", f"{name} looks like an unreplaced placeholder", value=item)
    inv = inspect(workspace, account=account, current_uid=current_uid, process_refs=process_refs)
    # Unfinished merge/rebase and stashes block. A task branch that diverged on origin does not: the
    # checkpoint goes to an independent recovery branch, and the divergence is reported for review.
    blockers = [p for p in inv["problems"] if p["code"] != "remote_diverged"]
    warnings = [p for p in inv["problems"] if p["code"] == "remote_diverged"]
    _require(inv["head_rev"], "workspace_no_commits", "the workspace has no commit to recover from")
    _require(inv["branch"] != recovery_branch, "invalid_branch", "the recovery branch must differ from the "
             "workspace branch")
    selection = _selection(inv, include_untracked, leave_untracked, leave_tracked)
    arts = [sanitize_artifact(p)[1] for p in artifacts]
    names = [a["name"] for a in arts]
    _require(len(set(names)) == len(names), "artifact_name_conflict", "two artifacts share a file name",
             names=names)
    return {"kind": "rootedops.manual_recovery_plan", "schema_version": SCHEMA_VERSION, "task_id": task_id,
            "account": inv["account"], "workspace": inv["realpath"], "repository": inv["repository"],
            "branch": inv["branch"], "head_rev": inv["head_rev"],
            "unpublished_commits": inv["unpublished_commits"], "staged": inv["staged"],
            "unstaged": inv["unstaged"], "selection": selection, "artifacts": arts,
            "session": {"harness": harness, "session_id": session_id, "status": session_status},
            "recovery_branch": recovery_branch, "blockers": blockers, "warnings": warnings, "inventory": inv,
            "steps": ["confirm quiescence (two inventories agree, session ended/idle or attested)",
                      "write restricted directory and receipt", "create local snapshot commit and ref",
                      "publish (separate stage, needs authorization)",
                      "provision destination (separate stage, destination account)"]}


# ---------------------------------------------------------------- checkpoint

def _snapshot_commit(path, inv, selection, *, task_id, recovery_id, account, when):
    """Local snapshot commit from a temporary index; the worktree, index and branches are untouched."""
    head = inv["head_rev"]
    changed = set(inv["staged"]) | set(inv["unstaged"]) | set(selection["included_untracked"])
    changed -= set(selection["left_tracked"])
    if not changed:
        return head, _text(rec.git(path, "rev-parse", f"{head}^{{tree}}"))
    with tempfile.TemporaryDirectory(prefix="manual-recovery-index-") as tmp:
        index = os.path.join(tmp, "index")
        real_index = os.path.join(inv["git_dir"], "index")
        if os.path.exists(real_index):
            with open(real_index, "rb") as src, open(index, "wb") as dst:
                dst.write(src.read())
        env = {"GIT_INDEX_FILE": index}
        rec.git(path, "--literal-pathspecs", "add", "-A", "--", ".", env=env)
        if selection["left_untracked"]:
            rec.git(path, "--literal-pathspecs", "rm", "-q", "--cached", "--ignore-unmatch", "--",
                    *selection["left_untracked"], env=env)
        if selection["left_tracked"]:
            rec.git(path, "--literal-pathspecs", "reset", "-q", head, "--", *selection["left_tracked"], env=env)
        tree = _text(rec.git(path, "write-tree", env=env))
    if tree == _text(rec.git(path, "rev-parse", f"{head}^{{tree}}")):
        return head, tree
    stamp = when.strftime("%Y-%m-%dT%H:%M:%S+0000")
    identity = {"GIT_AUTHOR_NAME": "RootedOps Recovery", "GIT_AUTHOR_EMAIL": f"{account}@localhost",
                "GIT_COMMITTER_NAME": "RootedOps Recovery", "GIT_COMMITTER_EMAIL": f"{account}@localhost",
                "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    message = (f"Recover interrupted work for {task_id} ({recovery_id})\n\nPreserved from {inv['branch'] or 'HEAD'} "
               f"at {head} by manual recovery.\nWorkspace state digest {inv['state_digest']}.\n")
    commit = _text(rec.git(path, "commit-tree", tree, "-p", head, env=identity, input_=message.encode()))
    return commit, tree


def _text(proc):
    return rec._text(proc)


def checkpoint(workspace, *, task_id, harness, session_id, recovery_branch, session_status="unknown",
               include_untracked=(), leave_untracked=(), leave_tracked=(), artifacts=(), objectives=(),
               remaining=(), uncertain_effects=(), authorization=None, recovery_root=DEFAULT_ROOT, apply=False,
               account=None, current_uid=None, process_refs=None, second_inventory=None, settle_seconds=0,
               min_idle_seconds=rec.DEFAULT_MIN_IDLE_SECONDS, now=None, sleep=None):
    """Preserve the source workspace in a restricted directory and a local snapshot commit."""
    account = account or current_account()
    now = now or now_utc()
    check_value("--recovery-root", str(recovery_root), "path")
    report = plan(workspace, task_id=task_id, harness=harness, session_id=session_id,
                  recovery_branch=recovery_branch, session_status=session_status,
                  include_untracked=include_untracked, leave_untracked=leave_untracked, leave_tracked=leave_tracked,
                  artifacts=artifacts, objectives=objectives, remaining=remaining,
                  uncertain_effects=uncertain_effects, account=account, current_uid=current_uid,
                  process_refs=process_refs)
    inv = report["inventory"]
    _require(not report["blockers"], report["blockers"][0]["code"] if report["blockers"] else "",
             "the workspace is in a state manual recovery does not support; resolve it by hand",
             blockers=report["blockers"])
    auth = rec.validate_authorization(authorization, task_id=task_id, account=account, now=now) \
        if authorization else None
    if second_inventory is None and settle_seconds > 0:
        (sleep or __import__("time").sleep)(settle_seconds)
        second_inventory = rec.inventory_workspace(inv["realpath"], current_uid=current_uid,
                                                   process_refs=process_refs)
    quiet = rec.assess_quiescence(inv, second_inventory or inv, {"status": session_status}, now=now,
                                  min_idle_seconds=min_idle_seconds,
                                  attestation=auth if auth and "attest_quiescent" in auth["actions"] else None)
    _require(quiet["quiescent"], quiet["blockers"][0]["code"] if quiet["blockers"] else "",
             "the source is not quiescent", blockers=quiet["blockers"])
    selection = report["selection"]
    recovery_id = "mrec-" + orch.digest([task_id, inv["realpath"], inv["head_rev"], inv["state_digest"],
                                         selection["included_untracked"], selection["left_untracked"],
                                         selection["left_tracked"], recovery_branch])[:20]
    root = Path(recovery_root) / recovery_id
    receipt_path = root / "receipt.json"
    if receipt_path.exists():
        earlier = load_receipt(receipt_path)
        _require(earlier["recovery_id"] == recovery_id, "receipt_conflict", "the restricted directory belongs to "
                 "another recovery")
        ref_ok = rec.git(inv["realpath"], "rev-parse", "--verify", "-q", earlier["snapshot"]["ref"],
                         check=False).returncode == 0
        if ref_ok:
            return dict(earlier, duplicate=True, receipt_path=str(receipt_path))
    if not apply:
        return dict(report, dry_run=True, recovery_id=recovery_id, restricted_dir=str(root), quiescence=quiet)
    sanitized = [sanitize_artifact(p) for p in artifacts]
    old = os.umask(0o077)
    try:
        root.mkdir(parents=True, exist_ok=True)
        os.chmod(root, 0o700)
        commit, tree = _snapshot_commit(inv["realpath"], inv, selection, task_id=task_id, recovery_id=recovery_id,
                                        account=account, when=now)
        ref = f"{REF_PREFIX}/{task_id}/{recovery_id}"
        rec.git(inv["realpath"], "update-ref", ref, commit)
        files = sorted(set(_text(rec.git(inv["realpath"], "diff", "--name-only", inv["head_rev"],
                                         commit)).splitlines()))
        (root / "snapshot.patch").write_bytes(rec.git(inv["realpath"], "diff", "--binary", inv["head_rev"],
                                                      commit).stdout)
        (root / "inventory.json").write_text(json.dumps(inv, indent=2, sort_keys=True))
        if sanitized:
            (root / "artifacts").mkdir(exist_ok=True)
            for data, meta in sanitized:
                (root / "artifacts" / meta["name"]).write_bytes(data)
        sums = [f"{_sha256(p.read_bytes())}  {p.relative_to(root)}" for p in sorted(root.rglob("*"))
                if p.is_file() and p.name not in ("SHA256SUMS", "receipt.json")]
        (root / "SHA256SUMS").write_text("\n".join(sums) + "\n")
        remote_url = _text(rec.git(inv["realpath"], "config", "--get", "remote.origin.url", check=False)) or None
        receipt = {
            "kind": RECEIPT_KIND, "schema_version": SCHEMA_VERSION, "recovery_id": recovery_id, "task_id": task_id,
            "created_at": now.isoformat(), "state": "checkpointed",
            "source": {"account": account, "host": socket.gethostname(), "harness": harness,
                       "session_id": session_id, "session_status": session_status, "conversation_preserved": True,
                       "workspace": inv["realpath"], "repository": inv["repository"],
                       "remote_url": cleanup.sanitize_remote_url(remote_url), "branch": inv["branch"],
                       "head_rev": inv["head_rev"], "unpublished_commits": inv["unpublished_commits"],
                       "state_digest": inv["state_digest"], "quiescence": quiet},
            "selection": selection,
            "snapshot": {"commit": commit, "tree": tree, "ref": ref, "restricted_dir": str(root),
                         "files_in_commit": files, "new_commit": commit != inv["head_rev"]},
            "artifacts": [meta for _, meta in sanitized],
            "recovery_branch": recovery_branch,
            "objectives": list(objectives), "remaining": list(remaining),
            "uncertain_effects": list(uncertain_effects),
            "publication": None, "continuation": None, "destination": None,
            "authorization": auth and {k: auth[k] for k in ("authorization_id", "operator", "approval_ref",
                                                             "actions")},
        }
        _stage(receipt, "checkpoint", account, commit=commit)
        write_private_json(receipt_path, seal(receipt))
    finally:
        os.umask(old)
    return dict(receipt, duplicate=False, receipt_path=str(receipt_path))


# ------------------------------------------------------------------- publish

def continuation_handoff(receipt):
    pub, src = receipt["publication"], receipt["source"]
    return {
        "kind": CONTINUATION_KIND, "schema_version": SCHEMA_VERSION, "task_id": receipt["task_id"],
        "recovery_id": receipt["recovery_id"], "transfer": "task", "conversation_transfer": False,
        "repository": src["repository"], "recovery_branch": receipt["recovery_branch"],
        "start_from": pub["remote_verified_rev"], "source_branch": src["branch"], "source_head": src["head_rev"],
        "objectives": receipt["objectives"], "remaining": receipt["remaining"],
        "uncertain_effects": receipt["uncertain_effects"], "recovered_files": receipt["snapshot"]["files_in_commit"],
        "left_in_source": receipt["selection"]["left_untracked"] + receipt["selection"]["left_tracked"],
        "artifacts": [{k: a[k] for k in ("name", "sha256", "size", "redactions")} for a in receipt["artifacts"]],
        "provenance": {"account": src["account"], "host": src["host"], "harness": src["harness"],
                       "session_id": src["session_id"], "workspace": src["workspace"]},
        "instructions": [
            "Continue on a new branch in a new workspace at start_from; the source workspace and its native "
            "conversation are preserved and not reused.",
            "Review the recovered changes before relying on them; they were preserved, not reviewed.",
            "Run the affected tests first.",
            "Do not repeat an uncertain external effect until the operator has resolved it.",
            "Never force-push; publish reviewed work to the task branch."]}


def render_continuation(c):
    lines = [f"# Continuation of {c['task_id']} ({c['recovery_id']})", "",
             f"- Repository: {c['repository']}", f"- Start from: `{c['start_from']}` "
             f"(recovery branch `{c['recovery_branch']}`)",
             f"- Source: {c['provenance']['account']}@{c['provenance']['host']}, {c['provenance']['harness']} "
             f"session {c['provenance']['session_id']}, branch `{c['source_branch']}` at `{c['source_head']}`",
             "- The source conversation is preserved for reference; only the task moves.", "",
             "## Objectives", *([f"- {o}" for o in c["objectives"]] or ["- (none recorded)"]), "",
             "## Remaining work", *([f"- {r}" for r in c["remaining"]] or ["- (none recorded)"]), "",
             "## Uncertain external effects (do not repeat)",
             *([f"- {e}" for e in c["uncertain_effects"]] or ["- none recorded"]), "",
             "## Recovered files", *([f"- `{f}`" for f in c["recovered_files"]] or ["- none"]), ""]
    if c["left_in_source"]:
        lines += ["## Left in the source workspace", *[f"- `{p}`" for p in c["left_in_source"]], ""]
    if c["artifacts"]:
        lines += ["## Session artifacts (sanitized; transferred separately)",
                  *[f"- `{a['name']}` sha256 `{a['sha256']}`" for a in c["artifacts"]], ""]
    lines += ["## Instructions", *[f"- {i}" for i in c["instructions"]], ""]
    return "\n".join(lines)


def publish(receipt_path, *, authorization, apply=False, account=None, remote="origin", ls_remote=None, now=None):
    """Push the snapshot to the independent recovery branch (fast-forward only) and verify it."""
    account = account or current_account()
    now = now or now_utc()
    receipt = load_receipt(receipt_path)
    src = receipt["source"]
    _require(account == src["account"], "wrong_account", "publish runs as the source account that wrote the "
             "checkpoint", expected=src["account"], found=account)
    auth = rec.validate_authorization(authorization, task_id=receipt["task_id"], account=src["account"], now=now,
                                      need=["publish"])
    _require(auth.get("recovery_id") in (None, receipt["recovery_id"]), "recovery_authorization_scope",
             "authorization is for another recovery")
    path, commit, branch = src["workspace"], receipt["snapshot"]["commit"], receipt["recovery_branch"]
    present = rec.git(path, "cat-file", "-e", f"{commit}^{{commit}}", check=False).returncode == 0
    _require(present, "snapshot_missing", "the snapshot commit is not in the source repository", commit=commit)
    lookup = ls_remote or rec.remote_lookup(path)
    current = lookup(remote, branch)
    if receipt["state"] != "checkpointed":
        _require(current == receipt["publication"]["remote_verified_rev"], "remote_revision_changed",
                 "the recovery branch no longer points at the published checkpoint", observed=current)
        return dict(receipt, duplicate=True)
    if not apply:
        return {"dry_run": True, "recovery_id": receipt["recovery_id"], "branch": branch, "commit": commit,
                "remote_current": current,
                "action": "no push needed" if current == commit else "fast-forward push"}
    pub = rec.publish(path, commit, remote=remote, branch=branch, ls_remote=lookup)
    receipt["publication"] = {"remote": remote, "branch": branch, "remote_verified_rev": pub["remote_verified_rev"],
                              "pushed": pub["pushed"], "verified_at": now.isoformat(),
                              "authorization_id": auth["authorization_id"], "approval_ref": auth["approval_ref"]}
    receipt["continuation"] = continuation_handoff(receipt)
    receipt["state"] = "published"
    _stage(receipt, "publish", account, remote_verified_rev=pub["remote_verified_rev"], pushed=pub["pushed"])
    root = Path(receipt["snapshot"]["restricted_dir"])
    old = os.umask(0o077)
    try:
        (root / "continuation.json").write_text(json.dumps(receipt["continuation"], indent=2, sort_keys=True))
        (root / "continuation.md").write_text(render_continuation(receipt["continuation"]))
        write_private_json(receipt_path, seal(receipt))
    finally:
        os.umask(old)
    return dict(receipt, duplicate=False)


# ----------------------------------------------------------------- provision

def _git_identity(path):
    name = rec.git(path, "config", "user.name", check=False)
    email = rec.git(path, "config", "user.email", check=False)
    return (_text(name), _text(email)) if name.returncode == 0 and email.returncode == 0 else None


def _default_fetch(path, remote, branch):
    return rec.git(path, "fetch", "--no-tags", remote, f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}",
                   check=False)


def _destination_state(dest, repository):
    """Classify an existing destination without changing it."""
    if not os.path.lexists(dest):
        return "absent"
    _require(not os.path.islink(dest) and os.path.isdir(dest), "destination_invalid",
             "the destination must be a directory (not a link)", path=dest)
    _require(os.stat(dest).st_uid == os.geteuid(), "destination_not_owned",
             "the destination belongs to another account", path=dest)
    if not os.listdir(dest):
        return "empty"
    top = rec.git(dest, "rev-parse", "--show-toplevel", check=False)
    _require(top.returncode == 0 and os.path.realpath(_text(top)) == os.path.realpath(dest),
             "destination_not_repository", "the destination exists, is not empty and is not a Git checkout; "
             "choose another path (nothing is deleted)", path=dest)
    url = _text(rec.git(dest, "config", "--get", "remote.origin.url", check=False))
    _require(rec._same_repository(cleanup.normalize_repository_id(url), repository) or
             cleanup.normalize_repository_id(url) == repository, "destination_repository_mismatch",
             "the destination is a checkout of another repository", found=cleanup.normalize_repository_id(url),
             expected=repository)
    git_dir = _text(rec.git(dest, "rev-parse", "--absolute-git-dir"))
    busy = [m for m in rec.IN_PROGRESS_MARKERS if os.path.exists(os.path.join(git_dir, m))]
    _require(not busy, "destination_operation_in_progress", "the destination has an unfinished Git operation",
             operations=busy)
    dirty = _text(rec.git(dest, "status", "--porcelain=v1", "--untracked-files=all"))
    _require(not dirty, "destination_dirty", "the destination has uncommitted or untracked files; it is not "
             "modified or cleaned automatically", path=dest)
    return "repository"


def provision(receipt_path, destination, branch, *, authorization, apply=False, account=None, remote_url=None,
              git_identity=None, artifacts_dir=None, ls_remote=None, fetch=None, clone=None, now=None):
    """Create (or resume) the destination workspace at the verified recovery revision."""
    account = account or current_account()
    now = now or now_utc()
    check_value("--destination", destination, "path")
    check_value("--branch", branch, "branch")
    receipt = load_receipt(receipt_path)
    _require(receipt["state"] in ("published", "provisioning", "provisioned"), "not_published",
             "publish the checkpoint before provisioning", state=receipt["state"])
    src, pub = receipt["source"], receipt["publication"]
    _require(branch != receipt["recovery_branch"], "invalid_branch", "continue on a new branch; the recovery "
             "branch stays an immutable record")
    auth = rec.validate_authorization(authorization, task_id=receipt["task_id"], account=src["account"], now=now,
                                      need=["provision"])
    _require(auth.get("destination_account") == account, "unauthorized_account_transition",
             "the authorization does not name this account as the destination", authorized=
             auth.get("destination_account"), found=account)
    _require(auth.get("recovery_id") in (None, receipt["recovery_id"]), "recovery_authorization_scope",
             "authorization is for another recovery")
    src_ws = os.path.realpath(src["workspace"])
    _require(not (destination == src_ws or destination.startswith(src_ws + os.sep)), "destination_invalid",
             "the destination may not be inside the source workspace")
    url = remote_url or src["remote_url"]
    if remote_url:
        check_value("--remote-url", remote_url, "url")
    earlier = receipt.get("destination")
    if earlier:
        # One destination per receipt: a retry resumes it, a different path or account is refused.
        _require((earlier["workspace"], earlier["branch"], earlier["account"]) == (destination, branch, account),
                 "destination_conflict", "this receipt already provisions another destination",
                 recorded={k: earlier[k] for k in ("workspace", "branch", "account")})
    _require(url and "***" not in url, "remote_url_required", "give --remote-url (the receipt's remote is "
             "missing or redacted)")
    _require(rec._same_repository(cleanup.normalize_repository_id(url), src["repository"]) or
             cleanup.normalize_repository_id(url) == src["repository"], "destination_repository_mismatch",
             "the remote URL is not the recovered repository", found=cleanup.normalize_repository_id(url),
             expected=src["repository"])
    identity = None
    if git_identity:
        match = IDENTITY.fullmatch(git_identity)
        _require(match and not _placeholder(match.group(2)), "invalid_identity",
                 "--git-identity must be 'Name <email>'")
        _require(auth.get("local_git_identity") == git_identity, "identity_not_authorized",
                 "the authorization does not name this repository-local Git identity")
        identity = match.groups()
    expected = pub["remote_verified_rev"]
    lookup = ls_remote or (lambda remote, br: orch.ls_remote(remote, br))
    observed = lookup(url, receipt["recovery_branch"])
    _require(observed is not None, "remote_branch_missing", "the recovery branch is not on the remote",
             branch=receipt["recovery_branch"])
    _require(observed == expected, "remote_revision_mismatch", "the recovery branch does not point at the "
             "published checkpoint", expected=expected, observed=observed)
    artifacts = _check_artifacts(receipt, artifacts_dir)
    state = _destination_state(destination, src["repository"])
    if state == "absent":
        parent = os.path.dirname(destination)
        _require(os.path.isdir(parent) and os.stat(parent).st_uid == os.geteuid(), "destination_parent_invalid",
                 "the destination's parent must be an existing directory owned by this account", path=parent)
    resolved_identity = _git_identity(destination) if state == "repository" else None
    _require(identity or resolved_identity or _global_identity(), "git_identity_missing",
             "no Git author identity is configured; pass an authorized --git-identity for repository-local use")
    existing = None
    if state == "repository":
        existing = rec.git(destination, "rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False)
        existing = _text(existing) if existing.returncode == 0 else None
        if existing and existing != expected:
            present = rec.git(destination, "cat-file", "-e", f"{expected}^{{commit}}", check=False).returncode == 0
            descends = present and rec.git(destination, "merge-base", "--is-ancestor", expected, existing,
                                           check=False).returncode == 0
            _require(descends, "unexpected_revision", "the continuation branch exists at a revision that does not "
                     "contain the recovery checkpoint", branch=branch, found=existing, expected=expected)
    summary = {"destination": destination, "branch": branch, "start_rev": expected, "state_found": state,
               "account": account, "artifacts": artifacts["status"]}
    if not apply:
        return dict(summary, dry_run=True)
    on_branch = state == "repository" and \
        _text(rec.git(destination, "symbolic-ref", "-q", "--short", "HEAD", check=False)) == branch
    if receipt["state"] == "provisioned" and existing and on_branch:
        head = _text(rec.git(destination, "rev-parse", "HEAD"))
        return dict(summary, state=receipt["destination"]["state"], head_rev=head, duplicate=True,
                    receipt_state=receipt["state"])
    dest_record = {"account": account, "host": socket.gethostname(), "workspace": destination, "branch": branch,
                   "start_rev": expected, "remote_url": cleanup.sanitize_remote_url(url),
                   "artifacts_transferred": artifacts["status"], "identity": "repository_local" if identity
                   else "inherited", "authorization_id": auth["authorization_id"]}
    receipt["destination"] = dict(dest_record, state="provisioning")
    receipt["state"] = "provisioning"
    _stage(receipt, "provision_started", account, destination=destination, found=state)
    write_private_json(receipt_path, seal(receipt))
    if state in ("absent", "empty"):
        proc = (clone or _default_clone)(url, destination)
        _require(proc.returncode == 0, "clone_failed", "git clone failed; rerun provision to resume",
                 stderr=proc.stderr.decode(errors="replace")[-300:] if isinstance(proc.stderr, bytes) else "")
    if identity:
        rec.git(destination, "config", "--local", "user.name", identity[0])
        rec.git(destination, "config", "--local", "user.email", identity[1])
    if existing is None:
        proc = (fetch or _default_fetch)(destination, "origin", receipt["recovery_branch"])
        _require(proc.returncode == 0, "fetch_failed", "fetching the recovery branch failed; the partial clone is "
                 "kept and provision can be rerun to resume", destination=destination)
        fetched = _text(rec.git(destination, "rev-parse", "--verify", "-q",
                                f"refs/remotes/origin/{receipt['recovery_branch']}", check=False))
        _require(fetched == expected, "fetch_revision_mismatch", "the fetched recovery branch is not the "
                 "published checkpoint", expected=expected, observed=fetched)
        rec.git(destination, "switch", "--no-track", "-c", branch, expected)
    elif _text(rec.git(destination, "symbolic-ref", "-q", "--short", "HEAD", check=False)) != branch:
        rec.git(destination, "switch", branch)
    head = _text(rec.git(destination, "rev-parse", "HEAD"))
    final = "provisioned" if head == expected else "continued"
    receipt["destination"] = dict(dest_record, state=final, head_rev=head)
    receipt["state"] = "provisioned"
    _stage(receipt, "provision", account, destination=destination, head_rev=head, result=final)
    handoff = Path(receipt_path).with_name("continuation.md")
    old = os.umask(0o077)
    try:
        handoff.write_text(render_continuation(receipt["continuation"]))
        write_private_json(receipt_path, seal(receipt))
    finally:
        os.umask(old)
    return dict(summary, state=final, head_rev=head, continuation=str(handoff), receipt_state=receipt["state"])


def _global_identity():
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    ok = [subprocess.run(["git", "config", "--global", key], capture_output=True, env=env).returncode == 0
          for key in ("user.name", "user.email")]
    return all(ok)


def _default_clone(url, destination):
    return subprocess.run(["git", "clone", "--no-tags", "--", url, destination], capture_output=True,
                          env=dict(os.environ, GIT_TERMINAL_PROMPT="0"), check=False)


def _check_artifacts(receipt, artifacts_dir):
    wanted = receipt.get("artifacts") or []
    if not wanted:
        return {"status": "none"}
    if not artifacts_dir:
        return {"status": "not_transferred"}
    check_value("--artifacts-dir", artifacts_dir, "path")
    for art in wanted:
        path = os.path.join(artifacts_dir, art["name"])
        _require(os.path.isfile(path) and not os.path.islink(path), "artifact_missing",
                 "a recorded artifact was not transferred", name=art["name"])
        _require(_sha256(Path(path).read_bytes()) == art["sha256"], "artifact_digest_mismatch",
                 "a transferred artifact differs from the reviewed copy", name=art["name"])
    return {"status": "verified"}


# -------------------------------------------------------------------- status

def status(receipt_path, *, verify_remote=False, ls_remote=None):
    receipt = load_receipt(receipt_path)
    out = {k: receipt.get(k) for k in ("recovery_id", "task_id", "state", "recovery_branch", "created_at")}
    out["source"] = {k: receipt["source"][k] for k in ("account", "host", "harness", "session_id", "workspace",
                                                       "branch", "head_rev")}
    out["snapshot_commit"] = receipt["snapshot"]["commit"]
    out["publication"] = receipt["publication"]
    out["destination"] = receipt["destination"]
    out["artifacts"] = [a["name"] for a in receipt["artifacts"]]
    out["stages"] = [s["stage"] for s in receipt.get("stages", [])]
    if verify_remote and receipt["publication"]:
        url = receipt["source"]["remote_url"]
        observed = (ls_remote or (lambda r, b: orch.ls_remote(r, b)))(url, receipt["recovery_branch"])
        out["remote_observed_rev"] = observed
        out["remote_matches"] = observed == receipt["publication"]["remote_verified_rev"]
    return out


# ----------------------------------------------------------------------- CLI

def _read_json(path):
    if not path:
        return None
    check_value("--authorization", path, "path")
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise ManualRecoveryError("authorization_unreadable", f"cannot read {path}: {type(exc).__name__}") from None


def build_parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    i = sub.add_parser("inspect", help="read-only source inventory (source account)")
    i.add_argument("--workspace", required=True)
    for name in ("plan", "checkpoint"):
        s = sub.add_parser(name, help="read-only validation" if name == "plan" else
                           "restricted snapshot and receipt (source account; dry run without --apply)")
        s.add_argument("--workspace", required=True)
        s.add_argument("--task-id", required=True, help="lowercase slug, for example issue-216")
        s.add_argument("--harness", required=True, help="native harness of the interrupted session")
        s.add_argument("--session-id", required=True, help="native or Omnigent session/conversation ID")
        s.add_argument("--session-status", default="unknown", choices=SESSION_STATUSES)
        s.add_argument("--recovery-branch", required=True, help="new independent branch, recovery/...")
        s.add_argument("--include-untracked", action="append", default=[], metavar="PATH")
        s.add_argument("--leave-untracked", action="append", default=[], metavar="PATH")
        s.add_argument("--leave-tracked", action="append", default=[], metavar="PATH")
        s.add_argument("--artifact", action="append", default=[], metavar="ABS_PATH",
                       help="explicitly selected session-local text artifact (sanitized copy)")
        s.add_argument("--objective", action="append", default=[])
        s.add_argument("--remaining", action="append", default=[])
        s.add_argument("--uncertain-effect", action="append", default=[])
        if name == "checkpoint":
            s.add_argument("--authorization", help="recovery authorization (attest_quiescent for unknown status)")
            s.add_argument("--recovery-root", default=str(DEFAULT_ROOT))
            s.add_argument("--settle-seconds", type=int, default=15)
            s.add_argument("--min-idle-seconds", type=int, default=rec.DEFAULT_MIN_IDLE_SECONDS)
            s.add_argument("--apply", action="store_true")
    pb = sub.add_parser("publish", help="push to the recovery branch and verify (source account)")
    pb.add_argument("--receipt", required=True)
    pb.add_argument("--authorization", required=True)
    pb.add_argument("--apply", action="store_true")
    pv = sub.add_parser("provision", help="create or resume the destination workspace (destination account)")
    pv.add_argument("--receipt", required=True, help="this account's copy of the published receipt")
    pv.add_argument("--destination", required=True)
    pv.add_argument("--branch", required=True, help="new continuation branch")
    pv.add_argument("--authorization", required=True)
    pv.add_argument("--remote-url")
    pv.add_argument("--git-identity", help="authorized repository-local identity, 'Name <email>'")
    pv.add_argument("--artifacts-dir", help="directory holding the transferred sanitized artifacts")
    pv.add_argument("--apply", action="store_true")
    st = sub.add_parser("status", help="read-only receipt summary")
    st.add_argument("--receipt", required=True)
    st.add_argument("--verify-remote", action="store_true")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.command == "inspect":
            out = inspect(args.workspace)
        elif args.command in ("plan", "checkpoint"):
            common = dict(task_id=args.task_id, harness=args.harness, session_id=args.session_id,
                          recovery_branch=args.recovery_branch, session_status=args.session_status,
                          include_untracked=args.include_untracked, leave_untracked=args.leave_untracked,
                          leave_tracked=args.leave_tracked, artifacts=args.artifact, objectives=args.objective,
                          remaining=args.remaining, uncertain_effects=args.uncertain_effect)
            if args.command == "plan":
                out = plan(args.workspace, **common)
            else:
                out = checkpoint(args.workspace, authorization=_read_json(args.authorization),
                                 recovery_root=args.recovery_root, apply=args.apply,
                                 settle_seconds=args.settle_seconds, min_idle_seconds=args.min_idle_seconds,
                                 **common)
        elif args.command == "publish":
            out = publish(args.receipt, authorization=_read_json(args.authorization), apply=args.apply)
        elif args.command == "provision":
            out = provision(args.receipt, args.destination, args.branch,
                            authorization=_read_json(args.authorization), apply=args.apply,
                            remote_url=args.remote_url, git_identity=args.git_identity,
                            artifacts_dir=args.artifacts_dir)
        else:
            out = status(args.receipt, verify_remote=args.verify_remote)
    except orch.OrchestrationError as exc:
        print(json.dumps({"error": exc.as_dict()}, indent=2, sort_keys=True, default=str))
        return 2
    print(json.dumps(out, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
