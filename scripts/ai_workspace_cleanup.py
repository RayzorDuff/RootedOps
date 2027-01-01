#!/usr/bin/env python3
"""Deterministic, provider-independent AI workspace inventory and guarded cleanup.

Implements RootedOps #212 workspace lifecycle management without LLM inference.
Default operation is strictly read-only. Cleanup requires a registered managed
root (or explicit adoption), a reviewed plan, live revalidation before removal,
and explicit operator approval. Unattended/automated deletion is disabled in
this increment.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import pwd
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

SCHEMA_VERSION = 1
WORKER_ACCOUNTS = ("ai-edanks", "ai-dank", "ai-rooted")
DEFAULT_TIMEOUT = 20
MAX_SUDO_TIMEOUT = 300
MAX_RESPONSE = 4 * 1024 * 1024
MAX_SCAN_ENTRIES = 50000
MAX_SAMPLE_PATHS = 20
REGISTRY_RELPATH = ".config/rootedops/workspace-registry.json"
DEFAULT_MANAGED_ROOT = "omnigent-workspaces"
MANAGED_CONTAINER_DIRS = ("repos", "worktrees")
REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

ACTIVE_SESSION_STATES = frozenset({
    "active",
    "running",
    "pending",
})
INTERRUPTED_SESSION_STATES = frozenset({
    "interrupted",
    "resumable",
    "awaiting_approval",
    "awaiting-approval",
    "quota_exhausted",
    "quota-exhausted",
    "paused",
    "unknown",
})
PROTECTED_HOME_ENTRIES = (
    ".omnigent",
    ".config",
    ".ssh",
    ".codex",
    ".claude",
    ".gemini",
    ".aws",
    ".local",
    ".cache",
    ".npm",
    ".gnupg",
)
PRODUCTION_PROTECTED_PATHS = (
    "/home/dankmushrooms/RootedOps",
)
DEFAULT_PROTECTED_BRANCH_PATTERNS = (
    r"^main$",
    r"^master$",
    r"(?i)(^|[-_/])216([-_/]|$)",
    r"(?i)recovery",
    r"(?i)production",
)
DEFAULT_PROTECTED_PATH_PATTERNS = (
    r"(?i)(^|[-_/])216([-_/]|$)",
    r"(?i)recovery",
    r"(?i)production",
    r"(?i)omnigent-data",
    r"(?i)backup",
)
DEFAULT_REGENERABLE_IGNORED_PATTERNS = (
    "__pycache__/",
    "*.pyc",
    "*.pyo",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
)
ALLOWED_ROLES = ("worktree", "clone", "ephemeral", "base_repo", "production_checkout")
REMOVABLE_ROLES = ("worktree", "clone", "ephemeral")
GIT_AMBIGUOUS_MARKERS = (
    ("rebase-merge", "rebase_in_progress"),
    ("rebase-apply", "rebase_in_progress"),
    ("MERGE_HEAD", "merge_in_progress"),
    ("CHERRY_PICK_HEAD", "cherry_pick_in_progress"),
    ("REVERT_HEAD", "revert_in_progress"),
    ("BISECT_LOG", "bisect_in_progress"),
    ("sequencer", "sequencer_in_progress"),
    ("index.lock", "git_lock_present"),
)


# #216 task workspace contract (consumer: scripts/ai_worker_orchestration.py).
TASK_REQUEST_KIND = "rootedops.workspace_request"
TASK_RECEIPT_KIND = "rootedops.workspace_receipt"
WORKSPACE_TYPES = ("repository", "scratch")
PROVISIONER_NAME = "rootedops.ai_workspace_cleanup"
FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
PROVISION_LOCK_RELPATH = ".config/rootedops/workspace-provision.lock"
OMNIGENT_CONFIG_RELPATH = ".omnigent/config.yaml"
PROVISION_LOCK_TIMEOUT = 120
SCRATCH_MARKER = ".rootedops-scratch.json"


class CleanupError(RuntimeError):
    """Raised when policy, registry, path or approval validation fails closed."""


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def parse_utc_timestamp(value: str | None) -> dt.datetime:
    if not value:
        return dt.datetime.now(dt.timezone.utc)
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise CleanupError("Timestamp must include a timezone offset or Z")
    return parsed.astimezone(dt.timezone.utc)


def sha256_json(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def stable_workspace_id(account: str, realpath: str) -> str:
    digest = hashlib.sha256(f"{account}\0{realpath}".encode("utf-8")).hexdigest()[:16]
    return f"ws-{digest}"


def sanitize_remote_url(raw: str | None) -> str | None:
    if not raw:
        return None
    text = raw.strip()
    if "://" in text:
        try:
            parts = urlsplit(text)
            host = parts.hostname or ""
            if parts.port:
                host = f"{host}:{parts.port}"
            if parts.username or parts.password:
                netloc = f"***@{host}" if host else "***"
            else:
                netloc = parts.netloc
            return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
        except ValueError:
            return "invalid-url"
    return text


def normalize_repository_id(raw: str | None) -> str | None:
    sanitized = sanitize_remote_url(raw)
    if not sanitized:
        return None
    scp_match = re.match(r"^(?:[^@]+@)?([^:]+):(.+)$", sanitized)
    if "://" not in sanitized and scp_match:
        host, path = scp_match.group(1), scp_match.group(2)
        path = path.lstrip("/").removesuffix(".git")
        return f"{host}/{path}"
    if "://" in sanitized:
        parts = urlsplit(sanitized)
        if parts.scheme == "file":
            return f"file://{parts.path.removesuffix('.git')}"
        host = parts.hostname or ""
        path = parts.path.lstrip("/").removesuffix(".git")
        return f"{host}/{path}" if host else path
    if sanitized.startswith("/"):
        return f"file://{os.path.normpath(sanitized).removesuffix('.git')}"
    return sanitized.removesuffix(".git")


def default_policy(account: str, home: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "retention_days": {
            "worktree": 14,
            "clone": 30,
            "ephemeral": 3,
        },
        "min_age_hours": 24,
        "require_remote_verification": True,
        "require_registered_root": True,
        "require_explicit_approval": True,
        "auto_delete_enabled": False,
        "allow_age_only_deletion": False,
        "managed_roots": [str(Path(home) / DEFAULT_MANAGED_ROOT)],
        "legacy_discovery_roots": [str(Path(home) / "GitHub"), home],
        "discover_tmp": True,
        "protected_paths": [
            *[str(Path(home) / entry) for entry in PROTECTED_HOME_ENTRIES],
            *PRODUCTION_PROTECTED_PATHS,
        ],
        "protected_branch_patterns": list(DEFAULT_PROTECTED_BRANCH_PATTERNS),
        "protected_path_patterns": list(DEFAULT_PROTECTED_PATH_PATTERNS),
        "regenerable_ignored_patterns": list(DEFAULT_REGENERABLE_IGNORED_PATTERNS),
        "remote_timeout_seconds": DEFAULT_TIMEOUT,
        "git_timeout_seconds": DEFAULT_TIMEOUT,
        "max_scan_entries": MAX_SCAN_ENTRIES,
        "account_scope": account,
    }


def _expand_policy_path(raw: str, home: str) -> str:
    if raw == "~":
        return os.path.normpath(home)
    if raw.startswith("~/"):
        return os.path.normpath(os.path.join(home, raw[2:]))
    return os.path.normpath(raw)


def validate_policy(policy: dict[str, Any], account: str, home: str) -> dict[str, Any]:
    if not isinstance(policy, dict):
        raise CleanupError("Policy must be a JSON object")
    if policy.get("schema_version") != SCHEMA_VERSION:
        raise CleanupError(f"Unsupported policy schema_version: {policy.get('schema_version')}")
    if policy.get("allow_age_only_deletion") is not False:
        raise CleanupError("Policy allow_age_only_deletion must be false")
    if policy.get("auto_delete_enabled") is not False:
        raise CleanupError("Unattended auto_delete_enabled is disabled in this increment")
    if policy.get("require_explicit_approval") is not True:
        raise CleanupError("Policy require_explicit_approval must be true")
    if policy.get("require_registered_root") is not True:
        raise CleanupError("Policy require_registered_root must be true")
    if policy.get("require_remote_verification") is not True:
        raise CleanupError("Policy require_remote_verification must be true")

    retention = policy.get("retention_days")
    if not isinstance(retention, dict):
        raise CleanupError("Policy retention_days must be an object")
    clean_retention: dict[str, int] = {}
    for role in REMOVABLE_ROLES:
        val = retention.get(role)
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise CleanupError(f"Policy retention_days.{role} must be a non-negative integer")
        clean_retention[role] = val

    min_age = policy.get("min_age_hours")
    if isinstance(min_age, bool) or not isinstance(min_age, int) or min_age < 0:
        raise CleanupError("Policy min_age_hours must be a non-negative integer")

    for int_field in ("remote_timeout_seconds", "git_timeout_seconds", "max_scan_entries"):
        val = policy.get(int_field)
        if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
            raise CleanupError(f"Policy {int_field} must be a positive integer")

    for list_field in (
        "managed_roots",
        "legacy_discovery_roots",
        "protected_paths",
        "protected_branch_patterns",
        "protected_path_patterns",
        "regenerable_ignored_patterns",
    ):
        val = policy.get(list_field)
        if not isinstance(val, list) or not all(isinstance(item, str) and item for item in val):
            raise CleanupError(f"Policy {list_field} must be a list of non-empty strings")

    for pat_field in ("protected_branch_patterns", "protected_path_patterns"):
        for pat in policy[pat_field]:
            try:
                re.compile(pat)
            except re.error as exc:
                raise CleanupError(f"Invalid regex in policy.{pat_field}: {exc}") from exc

    normalized = dict(policy)
    normalized["retention_days"] = clean_retention
    normalized["managed_roots"] = [_expand_policy_path(p, home) for p in policy["managed_roots"]]
    normalized["legacy_discovery_roots"] = [_expand_policy_path(p, home) for p in policy["legacy_discovery_roots"]]
    normalized["protected_paths"] = [_expand_policy_path(p, home) for p in policy["protected_paths"]]
    normalized["discover_tmp"] = bool(policy.get("discover_tmp", True))
    normalized["account_scope"] = policy.get("account_scope") or account
    return normalized


def load_policy(path: str | None, account: str, home: str, *,
                retention_days_override: int | None = None,
                min_age_hours_override: int | None = None) -> dict[str, Any]:
    policy = default_policy(account, home)
    if path:
        raw_path = Path(path)
        if raw_path.is_symlink():
            raise CleanupError("Refusing symlinked policy file")
        loaded = json.loads(raw_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise CleanupError("Policy file must contain a JSON object")
        merged = dict(policy)
        merged.update(loaded)
        if isinstance(loaded.get("retention_days"), dict):
            r = dict(policy["retention_days"])
            r.update(loaded["retention_days"])
            merged["retention_days"] = r
        policy = merged
    if retention_days_override is not None:
        if retention_days_override < 0:
            raise CleanupError("--retention-days must be non-negative")
        policy["retention_days"] = {role: retention_days_override for role in REMOVABLE_ROLES}
    if min_age_hours_override is not None:
        if min_age_hours_override < 0:
            raise CleanupError("--min-age-hours must be non-negative")
        policy["min_age_hours"] = min_age_hours_override
    return validate_policy(policy, account, home)


def safe_private_dir(path: Path, expected_uid: int, *, create: bool = True) -> Path:
    if "\0" in str(path):
        raise CleanupError("Path contains NUL byte")
    abs_path = Path(os.path.abspath(str(path)))
    if ".." in path.parts:
        raise CleanupError("Refusing path traversal in private directory")
    chain = list(reversed([abs_path, *abs_path.parents]))
    for component in chain:
        if component == Path("/"):
            continue
        if component.is_symlink():
            raise CleanupError(f"Symlink in private directory path: {component}")
        if not component.exists():
            if not create:
                raise CleanupError(f"Private directory does not exist: {abs_path}")
            try:
                component.mkdir(mode=0o700)
            except FileExistsError:
                # A concurrent provisioner created it first; the symlink, type,
                # ownership and mode checks below still apply to what exists.
                if component.is_symlink():
                    raise CleanupError(f"Symlink in private directory path: {component}") from None
    info = os.lstat(abs_path)
    if not stat.S_ISDIR(info.st_mode):
        raise CleanupError(f"Private path is not a directory: {abs_path}")
    if info.st_uid != expected_uid:
        raise CleanupError(f"Private directory ownership mismatch: {abs_path}")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise CleanupError(f"Private directory permissions too broad (require 0700): {abs_path}")
    # Ensure parent directories above abs_path are not group/world-writable unless sticky (e.g. /tmp).
    for ancestor in abs_path.parents:
        if ancestor == Path("/"):
            break
        anc_info = os.lstat(ancestor)
        mode = stat.S_IMODE(anc_info.st_mode)
        if (mode & 0o022) and not (mode & stat.S_ISVTX):
            raise CleanupError(f"Unsafe writable parent directory: {ancestor}")
    return abs_path


def atomic_private_write(path: Path, payload: dict[str, Any], expected_uid: int) -> None:
    target = Path(os.path.abspath(str(path)))
    if ".." in path.parts:
        raise CleanupError("Refusing path traversal in output path")
    if target.is_symlink():
        raise CleanupError(f"Refusing symlinked output file: {target}")
    safe_private_dir(target.parent, expected_uid, create=True)
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".rootedops-ws-", dir=str(target.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def has_raw_traversal(raw_path: str) -> bool:
    if not raw_path or "\0" in raw_path:
        return True
    parts = PurePosixPath(raw_path).parts
    return ".." in parts


def path_is_within(child: str, parent: str) -> bool:
    child_n = os.path.normpath(child)
    parent_n = os.path.normpath(parent)
    if child_n == parent_n:
        return True
    prefix = parent_n if parent_n.endswith("/") else parent_n + "/"
    return child_n.startswith(prefix)


def paths_overlap(a: str, b: str) -> bool:
    return path_is_within(a, b) or path_is_within(b, a)


def has_symlink_under_root(raw_path: str, root: str) -> bool:
    norm_path = os.path.normpath(raw_path)
    norm_root = os.path.normpath(root)
    if not path_is_within(norm_path, norm_root):
        return False
    rel = os.path.relpath(norm_path, norm_root)
    if rel == ".":
        return os.path.islink(norm_root)
    current = norm_root
    if os.path.islink(current):
        return True
    for part in rel.split(os.sep):
        current = os.path.join(current, part)
        if os.path.islink(current):
            return True
    return False


def check_target_safety(raw_path: str, expected_uid: int, allowed_roots: list[str],
                        protected_paths: list[str], *, require_allowed_root: bool) -> tuple[str | None, list[str]]:
    reasons: list[str] = []
    if has_raw_traversal(raw_path):
        reasons.append("traversal_path")
        return None, reasons
    if not os.path.isabs(raw_path):
        reasons.append("traversal_path")
        return None, reasons
    norm = os.path.normpath(raw_path)
    try:
        linfo = os.lstat(norm)
    except OSError:
        reasons.append("missing_path")
        return None, reasons
    if stat.S_ISLNK(linfo.st_mode):
        reasons.append("symlink_path")
        return None, reasons
    if not stat.S_ISDIR(linfo.st_mode):
        reasons.append("not_a_directory")
        return None, reasons
    if linfo.st_uid != expected_uid:
        reasons.append("wrong_owner")
    real = os.path.realpath(norm)
    if real != norm:
        # Check if symlink is inside an allowed root or the target itself.
        if any(has_symlink_under_root(norm, root) for root in allowed_roots):
            reasons.append("symlink_path")
        else:
            reasons.append("symlink_path")
    if os.path.ismount(real):
        reasons.append("mountpoint")
    for p in protected_paths:
        p_norm = os.path.normpath(p)
        p_real = os.path.realpath(p_norm) if os.path.exists(p_norm) else p_norm
        if paths_overlap(norm, p_norm) or paths_overlap(real, p_real):
            reasons.append("protected_path")
            break
    # Protect managed container directories themselves (repos/, worktrees/).
    for root in allowed_roots:
        r_norm = os.path.normpath(root)
        for cname in MANAGED_CONTAINER_DIRS:
            cpath = os.path.join(r_norm, cname)
            if norm == cpath:
                reasons.append("protected_path")
                break
    matched_root = None
    for root in allowed_roots:
        r_norm = os.path.normpath(root)
        r_real = os.path.realpath(r_norm) if os.path.exists(r_norm) else r_norm
        if path_is_within(norm, r_norm) and norm != r_norm:
            if has_symlink_under_root(norm, r_norm):
                reasons.append("symlink_path")
            elif path_is_within(real, r_real) and real != r_real:
                matched_root = r_real
                break
            else:
                reasons.append("traversal_path")
    if require_allowed_root and matched_root is None:
        reasons.append("unregistered")
    # Deduplicate preserving order
    return real, list(dict.fromkeys(reasons))


def default_registry_path(home: str) -> Path:
    return Path(home) / REGISTRY_RELPATH


def load_registry(path: Path, account: str, home: str, expected_uid: int) -> dict[str, Any]:
    empty = {
        "schema_version": SCHEMA_VERSION,
        "linux_account": account,
        "updated_at": None,
        "managed_roots": [os.path.normpath(str(Path(home) / DEFAULT_MANAGED_ROOT))],
        "workspaces": {},
    }
    if not path.exists() and not path.is_symlink():
        return empty
    if path.is_symlink():
        raise CleanupError(f"Refusing symlinked registry file: {path}")
    info = os.lstat(path)
    if info.st_uid != expected_uid:
        raise CleanupError(f"Registry ownership mismatch: {path}")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise CleanupError(f"Registry permissions too broad (require 0600): {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise CleanupError("Invalid workspace registry schema")
    if data.get("linux_account") != account:
        raise CleanupError("Workspace registry belongs to a different account")
    roots = data.get("managed_roots", [])
    workspaces = data.get("workspaces", {})
    if not isinstance(roots, list) or not all(isinstance(r, str) and r for r in roots):
        raise CleanupError("Registry managed_roots must be a list of paths")
    if not isinstance(workspaces, dict):
        raise CleanupError("Registry workspaces must be an object")
    data["managed_roots"] = [os.path.normpath(_expand_policy_path(r, home)) for r in roots]
    return data


def git_env(account: str, home: str) -> dict[str, str]:
    # Never inherit provider API keys or unrelated user tokens.
    env = {
        "HOME": home,
        "USER": account,
        "LOGNAME": account,
        "PATH": f"{home}/.local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
    }
    ssh_auth = os.environ.get("SSH_AUTH_SOCK")
    if ssh_auth and os.path.exists(ssh_auth):
        env["SSH_AUTH_SOCK"] = ssh_auth
    return env


def run_git(repo_path: str, args: list[str], env: dict[str, str], *,
            timeout: int = DEFAULT_TIMEOUT) -> tuple[int, bytes, bytes]:
    cmd = [
        "git",
        "-c", "core.fsmonitor=false",
        "-c", "gc.auto=0",
        "-C", repo_path,
        *args,
    ]
    try:
        proc = subprocess.run(
            cmd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, subprocess.SubprocessError, TimeoutError):
        return 124, b"", b""


def _git_text(repo_path: str, args: list[str], env: dict[str, str],
              timeout: int = DEFAULT_TIMEOUT) -> str | None:
    code, out, _ = run_git(repo_path, args, env, timeout=timeout)
    if code != 0:
        return None
    return out.decode("utf-8", errors="replace").strip()


def _is_regenerable_ignored(rel_path: str, patterns: list[str]) -> bool:
    clean = rel_path.lstrip("./")
    parts = clean.split("/")
    for pat in patterns:
        if pat.endswith("/"):
            dir_name = pat.rstrip("/")
            if dir_name in parts:
                return True
        else:
            if fnmatch.fnmatch(clean, pat) or fnmatch.fnmatch(parts[-1], pat):
                return True
    return False


def _parse_worktrees(porcelain: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for line in porcelain.splitlines():
        if not line.strip():
            if current:
                entries.append(current)
                current = {}
            continue
        if line.startswith("worktree "):
            if current:
                entries.append(current)
            current = {"path": os.path.normpath(line[9:]), "locked": False, "prunable": False, "bare": False}
        elif line == "bare":
            current["bare"] = True
        elif line == "detached":
            current["detached"] = True
        elif line.startswith("locked"):
            current["locked"] = True
        elif line.startswith("prunable"):
            current["prunable"] = True
        elif line.startswith("branch "):
            current["branch"] = line[7:]
        elif line.startswith("HEAD "):
            current["head"] = line[5:]
    if current:
        entries.append(current)
    return entries


def _scan_dir_metrics(root: str, max_entries: int) -> dict[str, Any]:
    total_bytes = 0
    entry_count = 0
    newest_mtime = 0.0
    nested_repos = 0
    truncated = False
    symlink_count = 0
    try:
        root_stat = os.lstat(root)
        newest_mtime = max(newest_mtime, root_stat.st_mtime)
        root_dev = root_stat.st_dev
    except OSError:
        return {
            "size_bytes": 0, "entry_count": 0, "newest_mtime": 0.0,
            "nested_repo_count": 0, "truncated": True, "symlink_count": 0,
        }

    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    entry_count += 1
                    if entry_count > max_entries:
                        truncated = True
                        break
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    newest_mtime = max(newest_mtime, st.st_mtime)
                    if stat.S_ISLNK(st.st_mode):
                        symlink_count += 1
                        continue
                    if entry.name == ".git" and current != root:
                        nested_repos += 1
                        continue
                    if stat.S_ISREG(st.st_mode):
                        total_bytes += st.st_size
                    elif stat.S_ISDIR(st.st_mode):
                        if entry.name == ".git":
                            continue
                        if st.st_dev != root_dev:
                            continue
                        stack.append(entry.path)
        except OSError:
            continue
        if truncated:
            break

    return {
        "size_bytes": total_bytes,
        "entry_count": entry_count,
        "newest_mtime": newest_mtime,
        "nested_repo_count": nested_repos,
        "truncated": truncated,
        "symlink_count": symlink_count,
    }


def _collect_ls_remote_heads(repo_path: str, remote_name: str, env: dict[str, str],
                             timeout: int) -> tuple[bool, dict[str, str]]:
    code, out, _ = run_git(repo_path, ["ls-remote", "--heads", remote_name], env, timeout=timeout)
    if code != 0:
        return False, {}
    heads: dict[str, str] = {}
    for line in out.decode("utf-8", errors="replace").splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[1].startswith("refs/heads/"):
            branch_name = parts[1][len("refs/heads/"):]
            heads[branch_name] = parts[0].strip()
    return True, heads


def _is_ancestor(repo_path: str, older_rev: str, newer_rev: str, env: dict[str, str], timeout: int) -> bool:
    code, _, _ = run_git(repo_path, ["merge-base", "--is-ancestor", older_rev, newer_rev], env, timeout=timeout)
    return code == 0


def _commit_exists(repo_path: str, rev: str, env: dict[str, str], timeout: int) -> bool:
    code, _, _ = run_git(repo_path, ["cat-file", "-e", f"{rev}^{{commit}}"], env, timeout=timeout)
    return code == 0


def _count_commits_ahead(repo_path: str, head_rev: str, base_rev: str, env: dict[str, str], timeout: int) -> int | None:
    text = _git_text(repo_path, ["rev-list", "--count", f"{base_rev}..{head_rev}"], env, timeout=timeout)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def inspect_git_workspace(path: str, env: dict[str, str], policy: dict[str, Any], *,
                          verify_remote: bool = True) -> dict[str, Any]:
    timeout = int(policy["git_timeout_seconds"])
    remote_timeout = int(policy["remote_timeout_seconds"])
    regen_patterns = policy["regenerable_ignored_patterns"]

    result: dict[str, Any] = {
        "kind": "non_git",
        "main_repo_path": None,
        "is_base_repo": False,
        "worktree_count": 0,
        "worktree_locked": False,
        "worktree_prunable": False,
        "repository": None,
        "remote_name": None,
        "remote_url": None,
        "branch": None,
        "detached_head": False,
        "head_rev": None,
        "base_rev": None,
        "remote_branch": None,
        "remote_verified_rev": None,
        "remote_check_status": "not_checked",
        "unpublished_commits": None,
        "unpublished_branches": [],
        "dirty_count": 0,
        "untracked_count": 0,
        "ignored_cache_count": 0,
        "ignored_unique_count": 0,
        "ignored_unique_sample": [],
        "stash_count": 0,
        "submodule_count": 0,
        "submodule_dirty": False,
        "ambiguous_states": [],
        "last_commit_epoch": None,
        "git_error": False,
    }

    dot_git = os.path.join(path, ".git")
    try:
        git_lstat = os.lstat(dot_git)
    except OSError:
        return result

    if stat.S_ISLNK(git_lstat.st_mode):
        result["kind"] = "invalid_git"
        result["ambiguous_states"].append("symlink_git_dir")
        return result
    if stat.S_ISREG(git_lstat.st_mode):
        result["kind"] = "linked_worktree"
    elif stat.S_ISDIR(git_lstat.st_mode):
        result["kind"] = "standalone_clone"
    else:
        result["kind"] = "invalid_git"
        result["ambiguous_states"].append("invalid_git_dir")
        return result

    inside = _git_text(path, ["rev-parse", "--is-inside-work-tree"], env, timeout=timeout)
    toplevel = _git_text(path, ["rev-parse", "--show-toplevel"], env, timeout=timeout)
    if inside != "true" or not toplevel or os.path.realpath(toplevel) != os.path.realpath(path):
        result["kind"] = "invalid_git"
        result["ambiguous_states"].append("invalid_git_dir")
        return result

    git_dir = _git_text(path, ["rev-parse", "--absolute-git-dir"], env, timeout=timeout)
    common_dir = _git_text(path, ["rev-parse", "--path-format=absolute", "--git-common-dir"], env, timeout=timeout)
    if not git_dir or not common_dir:
        result["git_error"] = True
        return result

    for marker, reason in GIT_AMBIGUOUS_MARKERS:
        if os.path.exists(os.path.join(git_dir, marker)):
            result["ambiguous_states"].append(reason)

    wt_text = _git_text(path, ["worktree", "list", "--porcelain"], env, timeout=timeout)
    if wt_text:
        worktrees = _parse_worktrees(wt_text)
        result["worktree_count"] = len(worktrees)
        real_self = os.path.realpath(path)
        if worktrees:
            main_path = os.path.realpath(worktrees[0]["path"])
            result["main_repo_path"] = main_path
            if result["kind"] == "standalone_clone" and len(worktrees) > 1:
                result["is_base_repo"] = True
        for wt in worktrees:
            if os.path.realpath(wt["path"]) == real_self:
                result["worktree_locked"] = bool(wt.get("locked"))
                result["worktree_prunable"] = bool(wt.get("prunable"))
                break
    elif result["kind"] == "linked_worktree":
        result["ambiguous_states"].append("invalid_git_dir")

    # Head & branch
    head_rev = _git_text(path, ["rev-parse", "--verify", "HEAD"], env, timeout=timeout)
    sym_ref = _git_text(path, ["symbolic-ref", "--quiet", "--short", "HEAD"], env, timeout=timeout)
    result["head_rev"] = head_rev
    if sym_ref:
        result["branch"] = sym_ref
        if head_rev is None:
            result["ambiguous_states"].append("unborn_branch")
    else:
        if head_rev is None:
            result["ambiguous_states"].append("unborn_branch")
        else:
            result["detached_head"] = True
            result["ambiguous_states"].append("detached_head")

    commit_epoch = _git_text(path, ["log", "-1", "--format=%ct"], env, timeout=timeout)
    if commit_epoch and commit_epoch.isdigit():
        result["last_commit_epoch"] = int(commit_epoch)

    # Status: dirty, untracked, ignored (matching stops at ignored directory boundaries)
    code, status_out, _ = run_git(
        path,
        ["status", "--porcelain=v1", "--untracked-files=all", "--ignored=matching", "-z"],
        env,
        timeout=timeout,
    )
    if code != 0:
        result["git_error"] = True
    else:
        tokens = status_out.decode("utf-8", errors="surrogateescape").split("\0")
        idx = 0
        while idx < len(tokens):
            entry = tokens[idx]
            idx += 1
            if not entry:
                continue
            xy = entry[:2]
            rel = entry[3:]
            if "R" in xy or "C" in xy:
                idx += 1  # skip source path for rename/copy
            if xy == "??":
                result["untracked_count"] += 1
            elif xy == "!!":
                if _is_regenerable_ignored(rel, regen_patterns):
                    result["ignored_cache_count"] += 1
                else:
                    result["ignored_unique_count"] += 1
                    if len(result["ignored_unique_sample"]) < MAX_SAMPLE_PATHS:
                        result["ignored_unique_sample"].append(rel)
            else:
                result["dirty_count"] += 1

    # Stash count
    stash_out = _git_text(path, ["stash", "list"], env, timeout=timeout)
    if stash_out is not None and stash_out:
        result["stash_count"] = len(stash_out.splitlines())

    # Submodules
    gitmodules = os.path.join(path, ".gitmodules")
    if os.path.isfile(gitmodules) and not os.path.islink(gitmodules):
        sub_out = _git_text(path, ["submodule", "status"], env, timeout=timeout)
        if sub_out:
            lines = [ln for ln in sub_out.splitlines() if ln.strip()]
            result["submodule_count"] = len(lines)
            if any(ln[0] in ("-", "+", "U") for ln in lines):
                result["submodule_dirty"] = True

    # Remote configuration
    remote_name = None
    remote_branch = None
    if result["branch"]:
        remote_name = _git_text(path, ["config", "--get", f"branch.{result['branch']}.remote"], env, timeout=timeout)
        merge_ref = _git_text(path, ["config", "--get", f"branch.{result['branch']}.merge"], env, timeout=timeout)
        if merge_ref and merge_ref.startswith("refs/heads/"):
            remote_branch = merge_ref[len("refs/heads/"):]
    if not remote_name:
        remotes = _git_text(path, ["remote"], env, timeout=timeout)
        if remotes:
            rem_list = remotes.splitlines()
            remote_name = "origin" if "origin" in rem_list else rem_list[0]
    if remote_name and not remote_branch and result["branch"]:
        remote_branch = result["branch"]

    if remote_name:
        raw_url = _git_text(path, ["remote", "get-url", remote_name], env, timeout=timeout)
        result["remote_name"] = remote_name
        result["remote_url"] = sanitize_remote_url(raw_url)
        result["repository"] = normalize_repository_id(raw_url)
        result["remote_branch"] = remote_branch

    # Local base_rev (best-effort merge-base with origin/main, origin/master, or tracked upstream)
    if head_rev:
        for candidate_ref in (
            f"refs/remotes/{remote_name}/{remote_branch}" if remote_name and remote_branch else None,
            f"refs/remotes/{remote_name}/main" if remote_name else None,
            f"refs/remotes/{remote_name}/master" if remote_name else None,
        ):
            if not candidate_ref:
                continue
            mb = _git_text(path, ["merge-base", "HEAD", candidate_ref], env, timeout=timeout)
            if mb:
                result["base_rev"] = mb
                break

    # Remote publication verification
    if not remote_name or not result["remote_url"]:
        result["remote_check_status"] = "remote_missing"
    elif result["detached_head"]:
        result["remote_check_status"] = "skipped_detached"
    elif "unborn_branch" in result["ambiguous_states"] or not head_rev:
        result["remote_check_status"] = "skipped_unborn"
    elif not verify_remote:
        result["remote_check_status"] = "not_checked"
    else:
        ok, remote_heads = _collect_ls_remote_heads(path, remote_name, env, remote_timeout)
        if not ok:
            result["remote_check_status"] = "remote_inaccessible"
        else:
            target_branch = remote_branch or result["branch"]
            remote_rev = remote_heads.get(target_branch) if target_branch else None
            if not remote_rev:
                result["remote_check_status"] = "remote_branch_missing"
                result["unpublished_commits"] = None
            else:
                result["remote_verified_rev"] = remote_rev
                if remote_rev == head_rev:
                    result["remote_check_status"] = "verified_published"
                    result["unpublished_commits"] = 0
                elif _commit_exists(path, remote_rev, env, timeout=timeout) and _is_ancestor(
                    path, head_rev, remote_rev, env, timeout=timeout
                ):
                    result["remote_check_status"] = "verified_published"
                    result["unpublished_commits"] = 0
                else:
                    result["remote_check_status"] = "unpublished"
                    if _commit_exists(path, remote_rev, env, timeout=timeout):
                        result["unpublished_commits"] = _count_commits_ahead(
                            path, head_rev, remote_rev, env, timeout=timeout
                        )
                    else:
                        result["unpublished_commits"] = None

            # For standalone clones, deleting .git destroys ALL local branches.
            # Verify every local branch is published on the remote.
            if result["kind"] == "standalone_clone":
                local_refs_text = _git_text(
                    path,
                    ["for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads"],
                    env,
                    timeout=timeout,
                )
                unpublished_branches: list[str] = []
                if local_refs_text:
                    for line in local_refs_text.splitlines():
                        parts = line.split(" ", 1)
                        if len(parts) != 2:
                            continue
                        bname, brev = parts
                        bremote_branch = _git_text(
                            path, ["config", "--get", f"branch.{bname}.merge"], env, timeout=timeout
                        )
                        if bremote_branch and bremote_branch.startswith("refs/heads/"):
                            target_b = bremote_branch[len("refs/heads/"):]
                        else:
                            target_b = bname
                        r_rev = remote_heads.get(target_b)
                        if not r_rev:
                            unpublished_branches.append(bname)
                        elif r_rev != brev and not (
                            _commit_exists(path, r_rev, env, timeout=timeout)
                            and _is_ancestor(path, brev, r_rev, env, timeout=timeout)
                        ):
                            unpublished_branches.append(bname)
                result["unpublished_branches"] = unpublished_branches
                if unpublished_branches and result["remote_check_status"] == "verified_published":
                    result["remote_check_status"] = "unpublished"

    result["ambiguous_states"] = list(dict.fromkeys(result["ambiguous_states"]))
    return result


def collect_process_references(target_paths: list[str], expected_uid: int) -> dict[str, list[int]]:
    """Inspect only current-account /proc entries for live references to workspaces."""
    refs: dict[str, list[int]] = {os.path.realpath(p): [] for p in target_paths}
    if not refs or not os.path.isdir("/proc"):
        return refs
    self_pid = os.getpid()
    norm_targets = list(refs.keys())

    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == self_pid:
            continue
        proc_dir = f"/proc/{pid}"
        try:
            if os.lstat(proc_dir).st_uid != expected_uid:
                continue
        except OSError:
            continue

        matched: set[str] = set()
        # 1. cwd symlink
        try:
            cwd = os.path.realpath(os.readlink(f"{proc_dir}/cwd"))
            for target in norm_targets:
                if path_is_within(cwd, target):
                    matched.add(target)
        except OSError:
            pass

        # 2. open file descriptors
        fd_dir = f"{proc_dir}/fd"
        try:
            for fd in os.listdir(fd_dir):
                try:
                    link = os.readlink(f"{fd_dir}/{fd}")
                except OSError:
                    continue
                if not link.startswith("/"):
                    continue  # socket:[n] and the like would resolve against this process's directory
                fd_target = os.path.realpath(link)
                for target in norm_targets:
                    if path_is_within(fd_target, target):
                        matched.add(target)
        except OSError:
            pass

        # 3. argv path-boundary match
        try:
            raw_cmd = Path(f"{proc_dir}/cmdline").read_bytes()
            args = [a.decode("utf-8", errors="ignore") for a in raw_cmd.split(b"\0") if a]
            for arg in args:
                for target in norm_targets:
                    if arg == target or arg.startswith(target + "/"):
                        matched.add(target)
        except OSError:
            pass

        for target in matched:
            refs[target].append(pid)

    for target in refs:
        refs[target].sort()
    return refs


def _safe_load_json(path: Path) -> Any:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        if path.stat().st_size > 1024 * 1024:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None


def collect_session_records(home: str, sessions_file: str | None = None) -> list[dict[str, Any]]:
    """Collect metadata-only session records without reading conversation history."""
    records: list[dict[str, Any]] = []

    if sessions_file:
        data = _safe_load_json(Path(sessions_file))
        items = data.get("sessions", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        for item in items:
            if not isinstance(item, dict):
                continue
            records.append({
                "session_id": str(item.get("session_id") or item.get("id") or "unknown"),
                "status": str(item.get("status") or "unknown").lower(),
                "workspace": item.get("workspace") or item.get("cwd") or item.get("path"),
                "repository": item.get("repository"),
                "branch": item.get("branch"),
                "source": "sessions_file",
            })

    omnigent_dir = Path(home) / ".omnigent"
    # Never read conversation transcripts under antigravity-native/*/ or codex-native/*/
    proc_reg = _safe_load_json(omnigent_dir / "codex-native" / "process-registry.json")
    if isinstance(proc_reg, list):
        for item in proc_reg:
            if isinstance(item, dict):
                records.append({
                    "session_id": str(item.get("session_id") or item.get("id") or item.get("pid") or "codex-proc"),
                    "status": str(item.get("status") or "active").lower(),
                    "workspace": item.get("workspace") or item.get("cwd") or item.get("path"),
                    "repository": item.get("repository"),
                    "branch": item.get("branch"),
                    "pid": item.get("pid"),
                    "source": "omnigent_process_registry",
                })
    elif isinstance(proc_reg, dict):
        for key, item in proc_reg.items():
            if isinstance(item, dict):
                records.append({
                    "session_id": str(item.get("session_id") or key),
                    "status": str(item.get("status") or "active").lower(),
                    "workspace": item.get("workspace") or item.get("cwd") or item.get("path"),
                    "repository": item.get("repository"),
                    "branch": item.get("branch"),
                    "pid": item.get("pid"),
                    "source": "omnigent_process_registry",
                })

    owners_dir = omnigent_dir / "codex-native" / "process-owners"
    if owners_dir.is_dir() and not owners_dir.is_symlink():
        for fp in sorted(owners_dir.glob("*.json")):
            item = _safe_load_json(fp)
            if isinstance(item, dict):
                records.append({
                    "session_id": str(item.get("session_id") or fp.stem),
                    "status": str(item.get("status") or "active").lower(),
                    "workspace": item.get("workspace") or item.get("cwd") or item.get("path"),
                    "repository": item.get("repository"),
                    "branch": item.get("branch"),
                    "pid": item.get("pid"),
                    "source": "omnigent_process_owner",
                })

    session_prs_dir = omnigent_dir / "github" / "session-prs"
    if session_prs_dir.is_dir() and not session_prs_dir.is_symlink():
        for fp in sorted(session_prs_dir.glob("*.json")):
            item = _safe_load_json(fp)
            if not isinstance(item, dict):
                continue
            raw_state = str(item.get("status") or item.get("state") or "unknown").lower()
            ws = item.get("workspace") or item.get("cwd") or item.get("worktree_path") or item.get("path")
            branch = item.get("branch") or item.get("head_branch") or item.get("head")
            repo = item.get("repository") or item.get("repo")
            if ws or branch or repo:
                records.append({
                    "session_id": str(item.get("session_id") or fp.stem),
                    "status": raw_state,
                    "workspace": ws,
                    "repository": normalize_repository_id(repo) if isinstance(repo, str) else None,
                    "branch": branch if isinstance(branch, str) else None,
                    "source": "omnigent_session_pr",
                })

    return records


def _match_sessions(record_path: str, repository: str | None, branch: str | None,
                    sessions: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    active_ids: list[str] = []
    interrupted_ids: list[str] = []
    real_ws = os.path.realpath(record_path)

    for sess in sessions:
        status = sess.get("status", "unknown")
        if status in ("completed", "closed", "merged", "archived", "deleted"):
            continue
        matched = False
        ws = sess.get("workspace")
        if isinstance(ws, str) and ws:
            ws_norm = os.path.realpath(ws) if os.path.exists(ws) else os.path.normpath(ws)
            if paths_overlap(real_ws, ws_norm):
                matched = True
        if not matched and repository and branch:
            s_repo = normalize_repository_id(sess.get("repository")) if sess.get("repository") else None
            s_branch = sess.get("branch")
            if s_repo and s_branch and s_repo.lower() == repository.lower() and s_branch == branch:
                matched = True
        if matched:
            sid = str(sess.get("session_id", "unknown"))
            if status in ACTIVE_SESSION_STATES:
                active_ids.append(sid)
            elif status in INTERRUPTED_SESSION_STATES:
                interrupted_ids.append(sid)
            else:
                # Unknown non-terminal status fails closed as interrupted.
                interrupted_ids.append(sid)

    return sorted(set(active_ids)), sorted(set(interrupted_ids))


def discover_candidate_paths(home: str, policy: dict[str, Any], registry: dict[str, Any],
                             extra_roots: list[str] | None = None,
                             *, include_legacy: bool = True,
                             expected_uid: int | None = None) -> list[tuple[str, bool]]:
    """Return list of (path, is_in_managed_root) without following symlinks."""
    managed_roots = sorted(set(
        [os.path.normpath(r) for r in policy["managed_roots"]]
        + [os.path.normpath(r) for r in registry.get("managed_roots", [])]
    ))
    found: dict[str, bool] = {}

    def add(p: str, managed: bool) -> None:
        norm = os.path.normpath(p)
        if norm in found:
            found[norm] = found[norm] or managed
        else:
            found[norm] = managed

    # Explicitly registered workspaces
    for meta in registry.get("workspaces", {}).values():
        p = meta.get("path")
        if isinstance(p, str) and p:
            add(p, True)

    # Scan managed roots (direct children, plus structured repos/ and worktrees/ containers)
    for root in managed_roots:
        if not os.path.isdir(root) or os.path.islink(root):
            continue
        try:
            for name in sorted(os.listdir(root)):
                full = os.path.join(root, name)
                if not (os.path.islink(full) or os.path.isdir(full)):
                    continue
                if name in MANAGED_CONTAINER_DIRS and os.path.isdir(full) and not os.path.islink(full) \
                        and not os.path.lexists(os.path.join(full, ".git")):
                    try:
                        for sub_name in sorted(os.listdir(full)):
                            sub_full = os.path.join(full, sub_name)
                            if os.path.islink(sub_full) or os.path.isdir(sub_full):
                                add(sub_full, True)
                    except OSError:
                        pass
                    continue
                add(full, True)
        except OSError:
            continue

    # Optional explicit extra roots (read-only inventory)
    for root in extra_roots or []:
        r_norm = os.path.normpath(os.path.abspath(root))
        if not os.path.isdir(r_norm) or os.path.islink(r_norm):
            continue
        if os.path.lexists(os.path.join(r_norm, ".git")):
            add(r_norm, any(path_is_within(r_norm, mr) and r_norm != mr for mr in managed_roots))
            continue
        try:
            for name in sorted(os.listdir(r_norm)):
                full = os.path.join(r_norm, name)
                if os.path.islink(full) or os.path.isdir(full):
                    add(full, any(path_is_within(full, mr) and full != mr for mr in managed_roots))
        except OSError:
            continue

    if include_legacy:
        home_norm = os.path.normpath(home)
        for root in policy["legacy_discovery_roots"]:
            r_norm = os.path.normpath(root)
            if not os.path.isdir(r_norm) or os.path.islink(r_norm):
                continue
            try:
                for name in sorted(os.listdir(r_norm)):
                    if r_norm == home_norm and name.startswith("."):
                        continue
                    full = os.path.join(r_norm, name)
                    if full in managed_roots:
                        continue
                    if os.path.islink(full) or not os.path.isdir(full):
                        continue
                    if os.path.lexists(os.path.join(full, ".git")):
                        add(full, False)
            except OSError:
                pass

        if policy.get("discover_tmp", True) and os.path.isdir("/tmp") and expected_uid is not None:
            try:
                for name in sorted(os.listdir("/tmp")):
                    full = os.path.join("/tmp", name)
                    try:
                        st = os.lstat(full)
                    except OSError:
                        continue
                    if st.st_uid != expected_uid or not stat.S_ISDIR(st.st_mode):
                        continue
                    if os.path.lexists(os.path.join(full, ".git")):
                        add(full, False)
            except OSError:
                pass

    return sorted(found.items(), key=lambda item: item[0])


def compute_snapshot_digest(rec: dict[str, Any]) -> str:
    fields = {
        "workspace_id": rec["workspace_id"],
        "realpath": rec["realpath"],
        "dev": rec["dev"],
        "inode": rec["inode"],
        "owner_uid": rec["owner_uid"],
        "kind": rec["kind"],
        "repository": rec["repository"],
        "branch": rec["branch"],
        "head_rev": rec["head_rev"],
        "remote_branch": rec["remote_branch"],
        "remote_verified_rev": rec["remote_verified_rev"],
        "dirty_count": rec["dirty_count"],
        "untracked_count": rec["untracked_count"],
        "ignored_unique_count": rec["ignored_unique_count"],
        "stash_count": rec["stash_count"],
        "unpublished_commits": rec["unpublished_commits"],
        "unpublished_branches": rec["unpublished_branches"],
        "size_bytes": rec["size_bytes"],
    }
    return sha256_json(fields)


def evaluate_workspace(path: str, *, account: str, home: str, expected_uid: int,
                       policy: dict[str, Any], registry: dict[str, Any],
                       sessions: list[dict[str, Any]],
                       now: dt.datetime,
                       verify_remote: bool = True,
                       proc_refs: dict[str, list[int]] | None = None,
                       managed_hint: bool | None = None) -> dict[str, Any]:
    norm_path = os.path.normpath(path)
    allowed_roots = sorted(set(
        [os.path.normpath(r) for r in policy["managed_roots"]]
        + [os.path.normpath(r) for r in registry.get("managed_roots", [])]
    ))
    real_path, safety_reasons = check_target_safety(
        path,
        expected_uid,
        allowed_roots,
        policy["protected_paths"],
        require_allowed_root=policy["require_registered_root"],
    )

    owner_uid = None
    owner_name = None
    dev = None
    inode = None
    try:
        linfo = os.lstat(norm_path)
        owner_uid = linfo.st_uid
        dev = linfo.st_dev
        inode = linfo.st_ino
        try:
            owner_name = pwd.getpwuid(owner_uid).pw_name
        except KeyError:
            owner_name = str(owner_uid)
    except OSError:
        pass

    identity_path = real_path or norm_path
    workspace_id = stable_workspace_id(account, identity_path)
    reg_entry = registry.get("workspaces", {}).get(workspace_id)
    registered = reg_entry is not None
    role = reg_entry.get("role") if isinstance(reg_entry, dict) else None

    if registered and "unregistered" in safety_reasons:
        safety_reasons.remove("unregistered")
    if managed_hint is True and "unregistered" in safety_reasons and registered:
        safety_reasons.remove("unregistered")

    reasons: list[str] = list(safety_reasons)

    # Path pattern protection
    for pat in policy["protected_path_patterns"]:
        if re.search(pat, norm_path):
            reasons.append("protected_path_pattern")
            break

    # Do not recurse into unsafe/symlinked/non-dir/missing/wrong-owner paths
    fatal_safety = {"symlink_path", "traversal_path", "missing_path", "not_a_directory", "wrong_owner"}
    if set(safety_reasons) & fatal_safety:
        metrics = {"size_bytes": 0, "entry_count": 0, "newest_mtime": 0.0,
                   "nested_repo_count": 0, "truncated": False, "symlink_count": 0}
        git_info = inspect_git_workspace(norm_path, git_env(account, home), policy, verify_remote=False) \
            if not (set(safety_reasons) & {"symlink_path", "traversal_path", "missing_path", "not_a_directory"}) \
            else {
                "kind": "unknown", "main_repo_path": None, "is_base_repo": False,
                "worktree_count": 0, "worktree_locked": False, "worktree_prunable": False,
                "repository": None, "remote_name": None, "remote_url": None, "branch": None,
                "detached_head": False, "head_rev": None, "base_rev": None,
                "remote_branch": None, "remote_verified_rev": None,
                "remote_check_status": "not_checked", "unpublished_commits": None,
                "unpublished_branches": [], "dirty_count": 0, "untracked_count": 0,
                "ignored_cache_count": 0, "ignored_unique_count": 0,
                "ignored_unique_sample": [], "stash_count": 0, "submodule_count": 0,
                "submodule_dirty": False, "ambiguous_states": [], "last_commit_epoch": None,
                "git_error": False,
            }
    else:
        env = git_env(account, home)
        metrics = _scan_dir_metrics(identity_path, int(policy["max_scan_entries"]))
        git_info = inspect_git_workspace(identity_path, env, policy, verify_remote=verify_remote)

    if role is None:
        if git_info["kind"] == "linked_worktree":
            role = "worktree"
        elif git_info["is_base_repo"]:
            role = "base_repo"
        elif git_info["kind"] == "standalone_clone":
            role = "clone"

    if role in ("base_repo", "production_checkout"):
        reasons.append("role_protected")
    if git_info["is_base_repo"]:
        reasons.append("base_repo_has_worktrees")
    if git_info["kind"] in ("non_git", "invalid_git", "unknown"):
        reasons.append("ambiguous_git_state")
    if git_info["git_error"]:
        reasons.append("git_error")
    if git_info["worktree_locked"]:
        reasons.append("worktree_locked")
    if git_info["dirty_count"] > 0:
        reasons.append("dirty_worktree")
    if git_info["untracked_count"] > 0:
        reasons.append("untracked_files")
    if git_info["ignored_unique_count"] > 0:
        reasons.append("ignored_unique_artifacts")
    if git_info["stash_count"] > 0:
        reasons.append("stash_present")
    if git_info["ambiguous_states"]:
        reasons.append("ambiguous_git_state")
    if metrics["nested_repo_count"] > 0 or git_info["submodule_dirty"]:
        reasons.append("nested_repo_or_submodule")
    if metrics["truncated"]:
        reasons.append("size_scan_truncated")

    if git_info["branch"]:
        for pat in policy["protected_branch_patterns"]:
            if re.search(pat, git_info["branch"]):
                reasons.append("protected_branch_pattern")
                break

    rem_status = git_info["remote_check_status"]
    if rem_status == "remote_missing":
        reasons.append("no_remote")
    elif rem_status == "remote_inaccessible":
        reasons.append("remote_inaccessible")
    elif rem_status == "remote_branch_missing":
        reasons.append("remote_branch_missing")
    elif rem_status == "unpublished":
        reasons.append("unpublished_commits")
    elif rem_status == "not_checked":
        reasons.append("remote_not_checked")

    # Active process references
    if proc_refs is None:
        proc_refs = collect_process_references([identity_path], expected_uid)
    active_pids = proc_refs.get(identity_path, [])
    if active_pids:
        reasons.append("active_process")

    # Active / interrupted Omnigent sessions
    active_sessions, interrupted_sessions = _match_sessions(
        identity_path, git_info["repository"], git_info["branch"], sessions
    )
    if active_sessions:
        reasons.append("active_session")
    if interrupted_sessions:
        reasons.append("interrupted_session")

    # Age & retention state
    last_activity_epoch = metrics["newest_mtime"]
    if git_info["last_commit_epoch"] is not None:
        last_activity_epoch = max(last_activity_epoch, float(git_info["last_commit_epoch"]))
    if last_activity_epoch > 0:
        last_activity = dt.datetime.fromtimestamp(last_activity_epoch, dt.timezone.utc)
        age_seconds = max(0, int((now - last_activity).total_seconds()))
    else:
        last_activity = None
        age_seconds = 0

    retention_role = role if role in REMOVABLE_ROLES else "clone"
    required_days = int(policy["retention_days"][retention_role])
    required_seconds = max(required_days * 86400, int(policy["min_age_hours"]) * 3600)
    past_retention = last_activity is not None and age_seconds >= required_seconds
    retention_state = "past_retention" if past_retention else "within_retention"

    dedup_reasons = list(dict.fromkeys(reasons))
    non_retention_reasons = list(dedup_reasons)
    if not past_retention:
        dedup_reasons.append("within_retention_window")

    if not non_retention_reasons and past_retention:
        classification = "eligible_cleanup"
        eligible = True
    elif non_retention_reasons == ["unregistered"] and past_retention:
        classification = "legacy_candidate_requires_adoption"
        eligible = False
    elif not non_retention_reasons and not past_retention:
        classification = "retained"
        eligible = False
    else:
        classification = "protected"
        eligible = False

    if git_info["kind"] == "linked_worktree":
        removal_method = "git_worktree_remove"
    elif git_info["kind"] == "standalone_clone":
        removal_method = "safe_rmtree"
    else:
        removal_method = None

    rec: dict[str, Any] = {
        "workspace_id": workspace_id,
        "linux_account": account,
        "owner_uid": owner_uid,
        "owner_account": owner_name,
        "path": norm_path,
        "realpath": identity_path,
        "dev": dev,
        "inode": inode,
        "registered": registered,
        "role": role,
        "kind": git_info["kind"],
        "main_repo_path": git_info["main_repo_path"],
        "is_base_repo": git_info["is_base_repo"],
        "worktree_count": git_info["worktree_count"],
        "worktree_locked": git_info["worktree_locked"],
        "repository": git_info["repository"],
        "remote_name": git_info["remote_name"],
        "remote_url": git_info["remote_url"],
        "branch": git_info["branch"],
        "detached_head": git_info["detached_head"],
        "head_rev": git_info["head_rev"],
        "base_rev": git_info["base_rev"],
        "remote_branch": git_info["remote_branch"],
        "remote_verified_rev": git_info["remote_verified_rev"],
        "remote_check_status": git_info["remote_check_status"],
        "unpublished_commits": git_info["unpublished_commits"],
        "unpublished_branches": git_info["unpublished_branches"],
        "dirty_count": git_info["dirty_count"],
        "untracked_count": git_info["untracked_count"],
        "ignored_cache_count": git_info["ignored_cache_count"],
        "ignored_unique_count": git_info["ignored_unique_count"],
        "ignored_unique_sample": git_info["ignored_unique_sample"],
        "stash_count": git_info["stash_count"],
        "submodule_count": git_info["submodule_count"],
        "submodule_dirty": git_info["submodule_dirty"],
        "nested_repo_count": metrics["nested_repo_count"],
        "ambiguous_states": git_info["ambiguous_states"],
        "active_pids": active_pids,
        "active_session_ids": active_sessions,
        "interrupted_session_ids": interrupted_sessions,
        "size_bytes": metrics["size_bytes"],
        "entry_count": metrics["entry_count"],
        "size_scan_truncated": metrics["truncated"],
        "last_activity_at": last_activity.isoformat() if last_activity else None,
        "age_seconds": age_seconds,
        "retention_required_seconds": required_seconds,
        "retention_state": retention_state,
        "classification": classification,
        "eligible_for_cleanup": eligible,
        "reasons": dedup_reasons,
        "removal_method": removal_method if eligible else None,
    }
    rec["snapshot_digest"] = compute_snapshot_digest(rec)
    return rec


def run_local_inventory(account: str, *, policy_path: str | None = None,
                        registry_path: str | None = None,
                        sessions_file: str | None = None,
                        extra_roots: list[str] | None = None,
                        include_legacy: bool = True,
                        verify_remote: bool = True,
                        retention_days_override: int | None = None,
                        min_age_hours_override: int | None = None,
                        now_iso: str | None = None) -> dict[str, Any]:
    info = pwd.getpwuid(os.geteuid())
    if info.pw_name != account:
        raise CleanupError(f"Worker identity mismatch: running as {info.pw_name}, expected {account}")
    home = info.pw_dir
    uid = info.pw_uid
    now = parse_utc_timestamp(now_iso)
    policy = load_policy(
        policy_path, account, home,
        retention_days_override=retention_days_override,
        min_age_hours_override=min_age_hours_override,
    )
    reg_file = Path(registry_path) if registry_path else default_registry_path(home)
    registry = load_registry(reg_file, account, home, uid)
    sessions = collect_session_records(home, sessions_file=sessions_file)
    candidates = discover_candidate_paths(
        home, policy, registry, extra_roots=extra_roots,
        include_legacy=include_legacy, expected_uid=uid,
    )
    proc_refs = collect_process_references([p for p, _ in candidates], uid)
    workspaces = [
        evaluate_workspace(
            path, account=account, home=home, expected_uid=uid,
            policy=policy, registry=registry, sessions=sessions,
            now=now, verify_remote=verify_remote,
            proc_refs=proc_refs, managed_hint=managed,
        )
        for path, managed in candidates
    ]

    counts: dict[str, int] = {}
    reclaimable_bytes = 0
    total_bytes = 0
    for ws in workspaces:
        cls = ws["classification"]
        counts[cls] = counts.get(cls, 0) + 1
        total_bytes += ws["size_bytes"]
        if ws["eligible_for_cleanup"]:
            reclaimable_bytes += ws["size_bytes"]

    return {
        "schema_version": SCHEMA_VERSION,
        "observed_at": now.isoformat(),
        "linux_account": account,
        "status": "ok",
        "policy_digest": sha256_json(policy),
        "managed_roots": sorted(set(policy["managed_roots"] + registry.get("managed_roots", []))),
        "auto_delete_enabled": False,
        "summary": {
            "total_workspaces": len(workspaces),
            "total_bytes": total_bytes,
            "reclaimable_bytes": reclaimable_bytes,
            "by_classification": counts,
        },
        "workspaces": workspaces,
    }


def adopt_workspaces(paths: list[str], role: str, *, account: str, home: str, expected_uid: int,
                     registry_path: Path, policy: dict[str, Any], note: str | None = None,
                     sessions_file: str | None = None) -> dict[str, Any]:
    if role not in ALLOWED_ROLES:
        raise CleanupError(f"Unsupported role: {role}")
    if not paths:
        raise CleanupError("Adoption requires at least one explicit --path")
    registry = load_registry(registry_path, account, home, expected_uid)
    sessions = collect_session_records(home, sessions_file=sessions_file)
    adopted: list[dict[str, Any]] = []

    for raw in paths:
        if has_raw_traversal(raw) or not os.path.isabs(raw):
            raise CleanupError(f"Refusing unsafe adoption path: {raw}")
        norm = os.path.normpath(raw)
        real, safety_reasons = check_target_safety(
            norm, expected_uid, registry["managed_roots"], policy["protected_paths"],
            require_allowed_root=False,
        )
        blocking = set(safety_reasons) & {
            "symlink_path", "traversal_path", "missing_path",
            "not_a_directory", "wrong_owner", "mountpoint", "protected_path",
        }
        if blocking:
            raise CleanupError(f"Refusing to adopt {norm}: {', '.join(sorted(blocking))}")
        assert real is not None
        git_info = inspect_git_workspace(real, git_env(account, home), policy, verify_remote=False)
        if git_info["kind"] not in ("linked_worktree", "standalone_clone"):
            raise CleanupError(f"Refusing to adopt non-git or ambiguous directory {real}: {git_info['kind']}")
        if git_info["is_base_repo"] and role in REMOVABLE_ROLES:
            raise CleanupError(f"Base repository {real} has linked worktrees; adopt with --role base_repo")
        ws_id = stable_workspace_id(account, real)
        entry = {
            "workspace_id": ws_id,
            "path": norm,
            "realpath": real,
            "role": role,
            "kind": git_info["kind"],
            "repository": git_info["repository"],
            "adopted_at": utc_now(),
            "adopted_by": account,
            "note": note or "",
        }
        registry["workspaces"][ws_id] = entry
        adopted.append(entry)
    registry["updated_at"] = utc_now()
    atomic_private_write(registry_path, registry, expected_uid)
    return {
        "schema_version": SCHEMA_VERSION,
        "action": "adopt",
        "linux_account": account,
        "registry_path": str(registry_path),
        "adopted_count": len(adopted),
        "adopted": adopted,
        "sessions_checked": len(sessions),
    }


def build_plan(inventory: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = []
    protected: list[dict[str, Any]] = []
    reclaimable_bytes = 0
    for ws in inventory["workspaces"]:
        if ws["eligible_for_cleanup"]:
            candidates.append({
                "workspace_id": ws["workspace_id"],
                "path": ws["path"],
                "realpath": ws["realpath"],
                "dev": ws["dev"],
                "inode": ws["inode"],
                "owner_uid": ws["owner_uid"],
                "owner_account": ws["owner_account"],
                "role": ws["role"],
                "kind": ws["kind"],
                "main_repo_path": ws["main_repo_path"],
                "repository": ws["repository"],
                "branch": ws["branch"],
                "head_rev": ws["head_rev"],
                "base_rev": ws["base_rev"],
                "remote_branch": ws["remote_branch"],
                "remote_verified_rev": ws["remote_verified_rev"],
                "size_bytes": ws["size_bytes"],
                "age_seconds": ws["age_seconds"],
                "retention_state": ws["retention_state"],
                "removal_method": ws["removal_method"],
                "snapshot_digest": ws["snapshot_digest"],
                "reasons": ws["reasons"],
            })
            reclaimable_bytes += ws["size_bytes"]
        else:
            protected.append({
                "workspace_id": ws["workspace_id"],
                "path": ws["path"],
                "classification": ws["classification"],
                "role": ws["role"],
                "kind": ws["kind"],
                "repository": ws["repository"],
                "branch": ws["branch"],
                "size_bytes": ws["size_bytes"],
                "age_seconds": ws["age_seconds"],
                "reasons": ws["reasons"],
            })

    plan_core = {
        "schema_version": SCHEMA_VERSION,
        "linux_account": inventory["linux_account"],
        "policy_digest": sha256_json(policy),
        "candidates": candidates,
    }
    plan_id = "plan-" + sha256_json(plan_core)[:16]
    return {
        "schema_version": SCHEMA_VERSION,
        "plan_id": plan_id,
        "generated_at": inventory["observed_at"],
        "linux_account": inventory["linux_account"],
        "policy_digest": plan_core["policy_digest"],
        "policy": policy,
        "approval_required": True,
        "automated_mode": False,
        "auto_delete_enabled": False,
        "summary": {
            "candidate_count": len(candidates),
            "protected_count": len(protected),
            "reclaimable_bytes": reclaimable_bytes,
        },
        "candidates": candidates,
        "protected": protected,
    }


def _safe_remove_dir(target: str, expected_uid: int, expected_dev: int) -> None:
    """Remove a verified standalone directory without following symlinks or crossing devices."""
    linfo = os.lstat(target)
    if stat.S_ISLNK(linfo.st_mode) or not stat.S_ISDIR(linfo.st_mode):
        raise CleanupError("Target changed to symlink or non-directory before removal")
    if linfo.st_uid != expected_uid:
        raise CleanupError("Target ownership changed before removal")
    if linfo.st_dev != expected_dev:
        raise CleanupError("Target device changed before removal")
    if os.path.ismount(target):
        raise CleanupError("Target is a mountpoint")

    for dirpath, dirnames, filenames in os.walk(target, topdown=False, followlinks=False):
        dinfo = os.lstat(dirpath)
        if dinfo.st_dev != expected_dev or dinfo.st_uid != expected_uid:
            raise CleanupError(f"Ownership or device boundary violation at {dirpath}")
        for name in filenames:
            fp = os.path.join(dirpath, name)
            os.unlink(fp)
        for name in dirnames:
            dp = os.path.join(dirpath, name)
            sub = os.lstat(dp)
            if stat.S_ISLNK(sub.st_mode):
                os.unlink(dp)
            else:
                os.rmdir(dp)
    os.rmdir(target)


def apply_plan(plan: dict[str, Any], *, account: str, home: str, expected_uid: int,
               policy: dict[str, Any], registry_path: Path,
               execute: bool = False,
               approve_plan_id: str | None = None,
               workspace_ids: list[str] | None = None,
               sessions_file: str | None = None,
               receipt_path: Path | None = None,
               now_iso: str | None = None) -> dict[str, Any]:
    if plan.get("schema_version") != SCHEMA_VERSION:
        raise CleanupError("Unsupported plan schema_version")
    if plan.get("linux_account") != account:
        raise CleanupError(f"Plan belongs to {plan.get('linux_account')}, refusing execution as {account}")

    expected_plan_id = "plan-" + sha256_json({
        "schema_version": SCHEMA_VERSION,
        "linux_account": plan["linux_account"],
        "policy_digest": plan["policy_digest"],
        "candidates": plan["candidates"],
    })[:16]
    if plan.get("plan_id") != expected_plan_id:
        raise CleanupError("Plan integrity check failed: plan_id does not match plan contents")

    if execute:
        if approve_plan_id != plan["plan_id"]:
            raise CleanupError("Execution requires --approve-plan-id matching the reviewed plan_id")
        if plan.get("policy_digest") != sha256_json(policy):
            raise CleanupError("Policy changed since plan was generated; regenerate plan")

    registry = load_registry(registry_path, account, home, expected_uid)
    sessions = collect_session_records(home, sessions_file=sessions_file)
    now = parse_utc_timestamp(now_iso)
    selected_ids = set(workspace_ids) if workspace_ids else None

    prior_entries: dict[str, dict[str, Any]] = {}
    if receipt_path and receipt_path.exists():
        loaded_receipt = _safe_load_json(receipt_path)
        if isinstance(loaded_receipt, dict) and loaded_receipt.get("plan_id") == plan["plan_id"]:
            for ent in loaded_receipt.get("entries", []):
                if isinstance(ent, dict) and ent.get("workspace_id"):
                    prior_entries[ent["workspace_id"]] = ent

    receipt_id = "rcpt-" + sha256_json({
        "plan_id": plan["plan_id"],
        "mode": "execute" if execute else "dry_run",
        "started_at": now.isoformat(),
    })[:16]
    receipt: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "receipt_id": receipt_id,
        "plan_id": plan["plan_id"],
        "policy_digest": plan["policy_digest"],
        "linux_account": account,
        "mode": "execute" if execute else "dry_run",
        "started_at": now.isoformat(),
        "updated_at": now.isoformat(),
        "completed_at": None,
        "status": "in_progress" if execute else "dry_run",
        "entries": [],
        "summary": {},
    }

    def flush_receipt() -> None:
        receipt["updated_at"] = utc_now()
        if receipt_path:
            atomic_private_write(receipt_path, receipt, expected_uid)

    interrupted = False
    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM)

    def handle_interrupt(_signum: int, _frame: Any) -> None:
        nonlocal interrupted
        interrupted = True

    if execute:
        signal.signal(signal.SIGINT, handle_interrupt)
        signal.signal(signal.SIGTERM, handle_interrupt)

    try:
        for cand in plan["candidates"]:
            ws_id = cand["workspace_id"]
            ws_path = cand["path"]
            if selected_ids is not None and ws_id not in selected_ids:
                receipt["entries"].append({
                    "workspace_id": ws_id,
                    "path": ws_path,
                    "action": "skip",
                    "status": "skipped_not_selected",
                    "removal_method": cand.get("removal_method"),
                    "reasons": ["not_in_approved_workspace_ids"],
                    "snapshot_digest_planned": cand["snapshot_digest"],
                    "snapshot_digest_live": None,
                    "started_at": utc_now(),
                    "finished_at": utc_now(),
                    "bytes_reclaimed": 0,
                    "error": None,
                })
                continue

            if interrupted:
                receipt["entries"].append({
                    "workspace_id": ws_id,
                    "path": ws_path,
                    "action": "skip",
                    "status": "skipped_interrupted",
                    "removal_method": cand.get("removal_method"),
                    "reasons": ["interrupted"],
                    "snapshot_digest_planned": cand["snapshot_digest"],
                    "snapshot_digest_live": None,
                    "started_at": utc_now(),
                    "finished_at": utc_now(),
                    "bytes_reclaimed": 0,
                    "error": None,
                })
                continue

            started = utc_now()
            # Idempotency: already absent workspace
            if not os.path.lexists(ws_path):
                prior = prior_entries.get(ws_id, {})
                receipt["entries"].append({
                    "workspace_id": ws_id,
                    "path": ws_path,
                    "action": "noop",
                    "status": "already_absent",
                    "removal_method": cand.get("removal_method"),
                    "reasons": ["previously_removed" if prior.get("status") == "removed" else "path_absent"],
                    "snapshot_digest_planned": cand["snapshot_digest"],
                    "snapshot_digest_live": None,
                    "started_at": started,
                    "finished_at": utc_now(),
                    "bytes_reclaimed": 0,
                    "error": None,
                })
                flush_receipt()
                continue

            live = evaluate_workspace(
                ws_path,
                account=account,
                home=home,
                expected_uid=expected_uid,
                policy=policy,
                registry=registry,
                sessions=sessions,
                now=now,
                verify_remote=True,
            )

            skip_status = None
            skip_reasons: list[str] = []
            if live["owner_uid"] != cand["owner_uid"] or live["owner_uid"] != expected_uid:
                skip_status = "skipped_ownership_mismatch"
                skip_reasons = ["wrong_owner"]
            elif "symlink_path" in live["reasons"] or "traversal_path" in live["reasons"]:
                skip_status = "skipped_symlink_or_traversal"
                skip_reasons = [r for r in live["reasons"] if r in ("symlink_path", "traversal_path")]
            elif live["dev"] != cand["dev"] or live["inode"] != cand["inode"] or live["realpath"] != cand["realpath"]:
                skip_status = "skipped_changed_since_plan"
                skip_reasons = ["identity_changed"]
            elif not live["eligible_for_cleanup"]:
                skip_status = "skipped_now_protected"
                skip_reasons = live["reasons"]
            elif live["snapshot_digest"] != cand["snapshot_digest"]:
                skip_status = "skipped_changed_since_plan"
                skip_reasons = ["snapshot_digest_mismatch"]

            if skip_status:
                receipt["entries"].append({
                    "workspace_id": ws_id,
                    "path": ws_path,
                    "action": "skip",
                    "status": skip_status,
                    "removal_method": cand.get("removal_method"),
                    "reasons": skip_reasons,
                    "snapshot_digest_planned": cand["snapshot_digest"],
                    "snapshot_digest_live": live["snapshot_digest"],
                    "started_at": started,
                    "finished_at": utc_now(),
                    "bytes_reclaimed": 0,
                    "error": None,
                })
                flush_receipt()
                continue

            if not execute:
                receipt["entries"].append({
                    "workspace_id": ws_id,
                    "path": ws_path,
                    "action": "would_remove",
                    "status": "dry_run_verified",
                    "removal_method": live["removal_method"],
                    "reasons": [],
                    "snapshot_digest_planned": cand["snapshot_digest"],
                    "snapshot_digest_live": live["snapshot_digest"],
                    "started_at": started,
                    "finished_at": utc_now(),
                    "bytes_reclaimed": 0,
                    "error": None,
                })
                continue

            entry = {
                "workspace_id": ws_id,
                "path": ws_path,
                "action": "remove",
                "status": "in_progress",
                "removal_method": live["removal_method"],
                "reasons": [],
                "snapshot_digest_planned": cand["snapshot_digest"],
                "snapshot_digest_live": live["snapshot_digest"],
                "started_at": started,
                "finished_at": None,
                "bytes_reclaimed": 0,
                "error": None,
            }
            receipt["entries"].append(entry)
            flush_receipt()

            try:
                if live["removal_method"] == "git_worktree_remove":
                    main_repo = live["main_repo_path"]
                    if not main_repo or not os.path.isdir(main_repo):
                        raise CleanupError("Linked worktree main repository unavailable")
                    # Never pass --force to git worktree remove.
                    code, _, err = run_git(
                        main_repo,
                        ["worktree", "remove", live["realpath"]],
                        git_env(account, home),
                        timeout=int(policy["git_timeout_seconds"]),
                    )
                    if code != 0:
                        raise CleanupError(
                            "git worktree remove failed: " + err.decode("utf-8", errors="replace").strip()[:300]
                        )
                elif live["removal_method"] == "safe_rmtree":
                    _safe_remove_dir(live["realpath"], expected_uid, live["dev"])
                else:
                    raise CleanupError(f"Unsupported removal_method: {live['removal_method']}")

                if ws_id in registry.get("workspaces", {}):
                    del registry["workspaces"][ws_id]
                    registry["updated_at"] = utc_now()
                    atomic_private_write(registry_path, registry, expected_uid)

                entry["status"] = "removed"
                entry["bytes_reclaimed"] = live["size_bytes"]
                entry["finished_at"] = utc_now()
            except Exception as exc:
                entry["status"] = "failed"
                entry["error"] = str(exc)[:300]
                entry["finished_at"] = utc_now()
            flush_receipt()
    finally:
        if execute:
            signal.signal(signal.SIGINT, prev_sigint)
            signal.signal(signal.SIGTERM, prev_sigterm)

    by_status: dict[str, int] = {}
    reclaimed = 0
    for ent in receipt["entries"]:
        st = ent["status"]
        by_status[st] = by_status.get(st, 0) + 1
        reclaimed += ent.get("bytes_reclaimed", 0)
    receipt["summary"] = {
        "total_planned": len(plan["candidates"]),
        "bytes_reclaimed": reclaimed,
        "by_status": by_status,
    }
    receipt["completed_at"] = utc_now()
    if not execute:
        receipt["status"] = "dry_run"
    elif interrupted or by_status.get("failed", 0) > 0:
        receipt["status"] = "partial"
    else:
        receipt["status"] = "completed"
    flush_receipt()
    return receipt


def _validate_git_ref_name(value: str, label: str) -> str:
    if not value or "\0" in value or value.startswith("-") or value.startswith("/") or value.endswith("/"):
        raise CleanupError(f"Unsafe {label}: {value!r}")
    if ".." in value or "@{" in value or "//" in value or "\\" in value or any(ch.isspace() for ch in value):
        raise CleanupError(f"Unsafe {label}: {value!r}")
    for seg in value.split("/"):
        if not seg or seg.startswith(".") or seg.endswith(".lock"):
            raise CleanupError(f"Unsafe {label}: {value!r}")
    return value


def _repo_dir_slug(repo_id: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "__", repo_id.strip("/"))
    slug = slug.strip("._-")
    if not slug or ".." in slug:
        raise CleanupError(f"Cannot derive safe directory name from repository: {repo_id}")
    return slug[:120]


def _worktree_dir_slug(task_id: str | None, branch: str | None) -> str:
    raw = task_id or branch or "task"
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("._-")
    if not slug or ".." in slug:
        raise CleanupError(f"Cannot derive safe worktree directory name from: {raw}")
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"{slug[:48]}-{digest}"


def _resolve_clone_source(repository: str | None, clone_url: str | None) -> tuple[str, str]:
    repo = repository.strip() if isinstance(repository, str) and repository.strip() else None
    url = clone_url.strip() if isinstance(clone_url, str) and clone_url.strip() else None

    if url:
        norm_from_url = normalize_repository_id(url)
        if not norm_from_url:
            raise CleanupError(f"Invalid clone URL: {url}")
        if repo:
            norm_repo = normalize_repository_id(repo) if (":" in repo or "://" in repo) else repo.removesuffix(".git")
            if norm_repo and norm_from_url.lower() != norm_repo.lower() and not norm_from_url.lower().endswith("/" + norm_repo.lower()):
                raise CleanupError(f"Clone URL repository mismatch: {norm_from_url} != {norm_repo}")
            repo_id = norm_from_url
        else:
            repo_id = norm_from_url
        return repo_id, url

    if not repo:
        raise CleanupError("Provisioning requires --repository or --workspace-request")
    if REPO_SLUG_RE.fullmatch(repo):
        return f"github.com/{repo.removesuffix('.git')}", f"git@github.com:{repo.removesuffix('.git')}.git"
    raise CleanupError(f"Repository must be owner/repo or paired with --clone-url: {repo}")


def provision_workspace(*, account: str, home: str, expected_uid: int,
                        policy: dict[str, Any], registry_path: Path,
                        repository: str | None = None,
                        clone_url: str | None = None,
                        base_ref: str = "main",
                        branch: str | None = None,
                        task_id: str | None = None,
                        project_id: str | None = None,
                        create_worktree: bool = False,
                        fetch: bool = False,
                        dry_run: bool = False,
                        workspace_request: dict[str, Any] | None = None) -> dict[str, Any]:
    """Idempotently provision a managed base clone and optional isolated task worktree.

    Retains one logical Omnigent project across workers while keeping each
    worker's base repository clone registered as protected role='base_repo'.
    Never overwrites, resets, or removes existing checkouts. Coordinates with
    #216 by emitting workspace metadata without granting unattended execution.
    """
    if workspace_request:
        req_account = workspace_request.get("owner_linux_account")
        if req_account and req_account != account:
            raise CleanupError(
                f"Workspace request targets account {req_account}, refusing provisioning as {account}"
            )
        repository = repository or workspace_request.get("repository")
        base_ref = workspace_request.get("base_ref") or base_ref
        branch = branch or workspace_request.get("branch")
        if not task_id and isinstance(branch, str) and branch.startswith("omnigent/"):
            task_id = branch[len("omnigent/"):]
        project_id = project_id or workspace_request.get("project_id")

    repo_id, source_url = _resolve_clone_source(repository, clone_url)
    base_ref = _validate_git_ref_name(base_ref or "main", "base_ref")
    if branch is not None:
        branch = _validate_git_ref_name(branch, "branch")
    if task_id is not None and not SAFE_NAME_RE.fullmatch(task_id):
        if any(c in task_id for c in ("/", "\\", "\0")) or ".." in task_id:
            raise CleanupError(f"Unsafe task_id: {task_id!r}")

    registry = load_registry(registry_path, account, home, expected_uid)
    managed_root = os.path.normpath(registry["managed_roots"][0] if registry["managed_roots"] else policy["managed_roots"][0])
    if has_raw_traversal(managed_root) or os.path.islink(managed_root):
        raise CleanupError(f"Unsafe managed root: {managed_root}")
    for p in policy["protected_paths"]:
        if paths_overlap(managed_root, os.path.normpath(p)):
            raise CleanupError(f"Managed root overlaps protected path: {managed_root}")

    logical_project_id = project_id or f"proj-{hashlib.sha256(repo_id.lower().encode('utf-8')).hexdigest()[:12]}"

    # Reuse an already-registered base_repo for this exact repository if present.
    existing_base = None
    for meta in registry.get("workspaces", {}).values():
        if not isinstance(meta, dict):
            continue
        if meta.get("role") == "base_repo" and isinstance(meta.get("repository"), str):
            if meta["repository"].lower() == repo_id.lower():
                candidate = meta.get("realpath") or meta.get("path")
                if isinstance(candidate, str) and os.path.isdir(candidate) and not os.path.islink(candidate):
                    existing_base = os.path.normpath(candidate)
                    break

    repos_dir = os.path.join(managed_root, "repos")
    worktrees_dir = os.path.join(managed_root, "worktrees")
    base_path = existing_base or os.path.join(repos_dir, _repo_dir_slug(repo_id))
    env = git_env(account, home)
    timeout = int(policy["git_timeout_seconds"])

    base_status = "planned_clone"
    registry_dirty = False
    if os.path.lexists(base_path):
        linfo = os.lstat(base_path)
        if stat.S_ISLNK(linfo.st_mode) or not stat.S_ISDIR(linfo.st_mode):
            raise CleanupError(f"Base repository path is a symlink or non-directory: {base_path}")
        if linfo.st_uid != expected_uid:
            raise CleanupError(f"Base repository ownership mismatch: {base_path}")
        origin_url = _git_text(base_path, ["remote", "get-url", "origin"], env, timeout=timeout)
        origin_id = normalize_repository_id(origin_url)
        if not origin_id or origin_id.lower() != repo_id.lower():
            raise CleanupError(
                f"Existing base checkout remote mismatch at {base_path}: {origin_id} != {repo_id}"
            )
        base_status = "already_exists"
        if fetch and not dry_run:
            code, _, err = run_git(base_path, ["fetch", "--prune", "origin"], env, timeout=int(policy["remote_timeout_seconds"]))
            if code != 0:
                raise CleanupError(
                    "git fetch origin failed: " + err.decode("utf-8", errors="replace").strip()[:300]
                )
            base_status = "existing_fetched"
    elif not dry_run:
        safe_private_dir(Path(managed_root), expected_uid, create=True)
        safe_private_dir(Path(repos_dir), expected_uid, create=True)
        code, _, err = run_git(
            repos_dir,
            ["clone", "--origin", "origin", source_url, base_path],
            env,
            timeout=max(timeout, int(policy["remote_timeout_seconds"]) * 3),
        )
        if code != 0:
            raise CleanupError(
                "git clone failed: " + err.decode("utf-8", errors="replace").strip()[:300]
            )
        base_status = "cloned"

    base_real = os.path.realpath(base_path) if os.path.exists(base_path) else base_path
    base_ws_id = stable_workspace_id(account, base_real)
    base_rev = None
    if os.path.exists(base_path):
        base_rev = _git_text(base_path, ["rev-parse", "--verify", f"refs/remotes/origin/{base_ref}"], env, timeout=timeout) \
            or _git_text(base_path, ["rev-parse", "--verify", base_ref], env, timeout=timeout) \
            or _git_text(base_path, ["rev-parse", "--verify", "HEAD"], env, timeout=timeout)
        if base_ws_id not in registry["workspaces"]:
            registry["workspaces"][base_ws_id] = {
                "workspace_id": base_ws_id,
                "path": base_path,
                "realpath": base_real,
                "role": "base_repo",
                "kind": "standalone_clone",
                "repository": repo_id,
                "project_id": logical_project_id,
                "protected": True,
                "adopted_at": utc_now(),
                "adopted_by": account,
                "note": "Managed base repository clone (protected from cleanup)",
            }
            registry_dirty = True

    worktree_path = None
    worktree_ws_id = None
    worktree_status = "not_requested"
    head_rev = base_rev

    if create_worktree:
        if not branch:
            raise CleanupError("--create-worktree requires --branch (or branch in --workspace-request)")
        worktree_path = os.path.join(worktrees_dir, _worktree_dir_slug(task_id, branch))
        if os.path.lexists(worktree_path):
            wlinfo = os.lstat(worktree_path)
            if stat.S_ISLNK(wlinfo.st_mode) or not stat.S_ISDIR(wlinfo.st_mode):
                raise CleanupError(f"Worktree path is a symlink or non-directory: {worktree_path}")
            if wlinfo.st_uid != expected_uid:
                raise CleanupError(f"Worktree ownership mismatch: {worktree_path}")
            wt_branch = _git_text(worktree_path, ["symbolic-ref", "--quiet", "--short", "HEAD"], env, timeout=timeout)
            wt_origin = normalize_repository_id(_git_text(worktree_path, ["remote", "get-url", "origin"], env, timeout=timeout))
            if not wt_origin or wt_origin.lower() != repo_id.lower() or wt_branch != branch:
                raise CleanupError(
                    f"Existing worktree mismatch at {worktree_path}: repo={wt_origin} branch={wt_branch}"
                )
            head_rev = _git_text(worktree_path, ["rev-parse", "--verify", "HEAD"], env, timeout=timeout)
            worktree_status = "already_exists"
        elif dry_run:
            worktree_status = "planned_worktree"
        else:
            safe_private_dir(Path(managed_root), expected_uid, create=True)
            safe_private_dir(Path(worktrees_dir), expected_uid, create=True)
            start_ref = base_rev or base_ref
            # Do not overwrite an existing branch; attach if already present locally, else create.
            branch_exists = run_git(
                base_path, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], env, timeout=timeout
            )[0] == 0
            if branch_exists:
                wt_args = ["worktree", "add", worktree_path, branch]
            else:
                wt_args = ["worktree", "add", "-b", branch, worktree_path, start_ref]
            code, _, err = run_git(base_path, wt_args, env, timeout=timeout)
            if code != 0:
                raise CleanupError(
                    "git worktree add failed: " + err.decode("utf-8", errors="replace").strip()[:300]
                )
            head_rev = _git_text(worktree_path, ["rev-parse", "--verify", "HEAD"], env, timeout=timeout)
            worktree_status = "created"

        wt_real = os.path.realpath(worktree_path) if os.path.exists(worktree_path) else worktree_path
        worktree_ws_id = stable_workspace_id(account, wt_real)
        if not dry_run and os.path.exists(worktree_path) and worktree_ws_id not in registry["workspaces"]:
            registry["workspaces"][worktree_ws_id] = {
                "workspace_id": worktree_ws_id,
                "path": worktree_path,
                "realpath": wt_real,
                "role": "worktree",
                "kind": "linked_worktree",
                "repository": repo_id,
                "project_id": logical_project_id,
                "task_id": task_id,
                "branch": branch,
                "base_ref": base_ref,
                "base_rev": base_rev,
                "main_repo_path": base_real,
                "adopted_at": utc_now(),
                "adopted_by": account,
                "note": "Managed isolated task worktree",
            }
            registry_dirty = True

    if registry_dirty and not dry_run:
        registry["updated_at"] = utc_now()
        atomic_private_write(registry_path, registry, expected_uid)

    return {
        "schema_version": SCHEMA_VERSION,
        "action": "provision",
        "dry_run": dry_run,
        "linux_account": account,
        "project_id": logical_project_id,
        "task_id": task_id,
        "repository": repo_id,
        "remote_url": sanitize_remote_url(source_url),
        "base_ref": base_ref,
        "base_rev": base_rev,
        "head_rev": head_rev,
        "branch": branch,
        "base_workspace_id": base_ws_id,
        "base_repo_path": base_real,
        "base_repo_status": base_status,
        "base_repo_protected": True,
        "worktree_workspace_id": worktree_ws_id,
        "worktree_path": os.path.realpath(worktree_path) if worktree_path and os.path.exists(worktree_path) else worktree_path,
        "worktree_status": worktree_status,
        # Omnigent POST /v1/sessions fills session.workspace with the base clone
        # for omnigent-git-worktree isolation, or the worktree when pre-created.
        "session_workspace": (
            os.path.realpath(worktree_path) if create_worktree and worktree_path and os.path.exists(worktree_path)
            else base_real
        ),
        "permission_contract": {
            "mode": "supervised_approval",
            "unattended_execution_authorized": False,
            "effective_harness_mode_verified": False,
            "note": (
                "Workspace provisioning does not alter native harness permission modes "
                "or authorize unattended execution; coordinate with #216."
            ),
        },
    }


class ProvisionError(CleanupError):
    """A task-provisioning refusal with a stable machine-readable code."""

    def __init__(self, code: str, detail: str, **facts: Any) -> None:
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.facts = code, detail, facts

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"error": self.code, "detail": self.detail}
        if self.facts:
            out["facts"] = self.facts
        return out


def canonical_digest(data: Any) -> str:
    """Byte-identical to ai_worker_routing.canonical_digest (request digests)."""
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _source_digest() -> str | None:
    try:
        return "sha256:" + hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    except OSError:  # run from standard input (python3 -): no file to hash
        return None


def provisioner_identity(source_digest: str | None = None) -> dict[str, str]:
    """Content-addressed identity: workers may run a transferred copy, not a checkout.

    When the script arrives on standard input the sender supplies the digest of
    the bytes it sent and verifies that the receipt echoes it.
    """
    return {"name": PROVISIONER_NAME, "revision": _source_digest() or source_digest or "unknown"}


@contextlib.contextmanager
def provision_lock(home: str, expected_uid: int, timeout: float = PROVISION_LOCK_TIMEOUT):
    """Serialize provisioning for one account (base clone, worktrees and registry)."""
    path = Path(home) / PROVISION_LOCK_RELPATH
    safe_private_dir(path.parent, expected_uid, create=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if info.st_uid != expected_uid or not stat.S_ISREG(info.st_mode):
            raise ProvisionError("provision_lock_unsafe", "lock file ownership or type mismatch")
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ProvisionError("provision_lock_timeout", "another provisioning run holds the lock")
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def read_omnigent_host_name(home: str, config_path: str | None = None) -> str | None:
    """Read only ``host.name`` from the runner's config.yaml; never tokens.

    The file is a small YAML mapping (host: {host_id, name}, server); parsing is
    deliberately limited to that shape so no YAML dependency is needed.
    """
    path = Path(config_path) if config_path else Path(home) / OMNIGENT_CONFIG_RELPATH
    try:
        if path.is_symlink() or path.stat().st_size > 64 * 1024:
            return None
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    in_host = False
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith((" ", "\t")):
            in_host = line.rstrip() == "host:"
            continue
        if in_host:
            key, _, value = line.strip().partition(":")
            if key == "name":
                value = value.strip().strip("'\"")
                return value or None
    return None


def validate_task_request(request: Any) -> dict[str, Any]:
    """Validate an orchestration workspace request and its digest; fail closed."""
    if not isinstance(request, dict) or request.get("kind") != TASK_REQUEST_KIND:
        raise ProvisionError("workspace_request_invalid", "not a rootedops.workspace_request")
    if request.get("schema_version") != SCHEMA_VERSION:
        raise ProvisionError("workspace_request_invalid", "unsupported schema_version")
    body = {k: v for k, v in request.items() if k != "request_digest"}
    if request.get("request_digest") != canonical_digest(body):
        raise ProvisionError("workspace_request_tampered", "request_digest does not match the request")
    for key in ("task_id", "attempt_id", "dispatch_key", "owner_linux_account", "omnigent_host_name"):
        if not isinstance(request.get(key), str) or not request[key]:
            raise ProvisionError("workspace_request_invalid", f"{key} is required")
    wtype = request.get("workspace_type", "repository")
    if wtype not in WORKSPACE_TYPES:
        raise ProvisionError("workspace_request_invalid", "unknown workspace_type")
    if wtype == "repository":
        if not (isinstance(request.get("repository"), str) and REPO_SLUG_RE.fullmatch(request["repository"])):
            raise ProvisionError("workspace_request_invalid", "repository must be owner/repo")
        if not (isinstance(request.get("base_sha"), str) and FULL_SHA_RE.fullmatch(request["base_sha"])):
            raise ProvisionError("workspace_request_invalid", "base_sha must be a full commit SHA")
        try:
            _validate_git_ref_name(request.get("branch") or "", "branch")
        except CleanupError:
            raise ProvisionError("workspace_request_invalid", "branch is not a safe ref name") from None
        if request.get("git_auth") not in (None, "github-app"):
            raise ProvisionError("workspace_request_invalid", "unknown git_auth")
        for key in ("existing_branch", "write_access"):
            if not isinstance(request.get(key), bool):
                raise ProvisionError("workspace_request_invalid", f"{key} must be boolean")
        _validate_additional(request)
    return request


def _validate_additional(request: dict[str, Any]) -> None:
    """Further repositories of one task (#344): each its own exact-base clone, only through the broker."""
    extra = request.get("additional_repositories")
    if extra is None:
        return
    bad = ProvisionError("workspace_request_invalid", "unusable additional_repositories")
    if request.get("git_auth") != "github-app" or not isinstance(extra, list) or not 1 <= len(extra) <= 8:
        raise bad
    names = [str(request["repository"]).rsplit("/", 1)[-1].lower()]
    for item in extra:
        if not (isinstance(item, dict) and isinstance(item.get("repository"), str)
                and REPO_SLUG_RE.fullmatch(item["repository"]) and FULL_SHA_RE.fullmatch(str(item.get("base_sha")))
                and isinstance(item.get("existing_branch"), bool) and isinstance(item.get("write_access"), bool)):
            raise bad
        try:
            _validate_git_ref_name(item.get("branch") or "", "branch")
        except CleanupError:
            raise bad from None
        names.append(item["repository"].rsplit("/", 1)[-1].lower())
    if len(set(names)) != len(names):
        raise ProvisionError("workspace_request_invalid", "two repositories of one task share a directory name")


def _register(registry_path: Path, account: str, home: str, expected_uid: int, entry: dict[str, Any]) -> None:
    registry = load_registry(registry_path, account, home, expected_uid)
    if entry["workspace_id"] not in registry["workspaces"]:
        registry["workspaces"][entry["workspace_id"]] = entry
        registry["updated_at"] = utc_now()
        atomic_private_write(registry_path, registry, expected_uid)


def _git_or_fail(path: str, args: list[str], env: dict[str, str], timeout: int, code: str,
                 detail: str) -> str:
    rc, out, err = run_git(path, args, env, timeout=timeout)
    if rc != 0:
        raise ProvisionError(code, detail, git=err.decode("utf-8", errors="replace").strip()[:300])
    return out.decode("utf-8", errors="replace").strip()


def _cleanliness(path: str, branch: str, env: dict[str, str], timeout: int) -> dict[str, int]:
    status = _git_or_fail(path, ["status", "--porcelain=v1", "--untracked-files=all"], env, timeout,
                          "workspace_inspection_failed", "git status failed")
    lines = [ln for ln in status.splitlines() if ln]
    untracked = sum(1 for ln in lines if ln.startswith("??"))
    stashes = _git_text(path, ["stash", "list", "--format=%gs"], env, timeout=timeout) or ""
    # The stash is repository-wide; only entries recorded on this branch belong to the task.
    branch_stashes = sum(1 for ln in stashes.splitlines() if f"on {branch}:" in ln)
    ahead = _git_text(path, ["rev-list", "--count", "HEAD", "--not", "--remotes=origin"], env, timeout=timeout)
    return {"dirty_count": len(lines) - untracked, "untracked_count": untracked,
            "stash_count": branch_stashes, "unpublished_commits": int(ahead) if ahead and ahead.isdigit() else -1}


APP_CREDENTIAL_HELPER = "/usr/local/libexec/rootedops-github/git-credential-rootedops"


def app_session_id(attempt_id: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,51}", attempt_id or ""):
        return attempt_id
    return "attempt-" + hashlib.sha256(str(attempt_id).encode()).hexdigest()[:10]


def app_workspace_path(root: str, attempt_id: str, repository: str) -> str:
    """Where a broker-authenticated attempt is cloned; the broker assignment must cover exactly this directory.

    It is the session-workspace layout (#212), which the launch adapter and the authorization issuer require.
    """
    name = str(repository).rstrip("/").rsplit("/", 1)[-1]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name):
        raise ProvisionError("workspace_request_invalid", "unusable repository name", repository=repository)
    return os.path.join(root, "sessions", app_session_id(attempt_id), "repositories", name)


def _app_url(repository: str) -> str:
    return f"https://x-access-token@github.com/{repository}.git"


def _session_entries(path: str, request: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """(clone path, request entry) for the primary repository and then each additional one."""
    parent = os.path.dirname(path)
    return [(path, request)] + [(os.path.join(parent, r["repository"].rsplit("/", 1)[-1]), r)
                                for r in request.get("additional_repositories") or []]


def _write_app_session_record(path: str, request: dict[str, Any], *, account: str, url: str,
                              expected_uid: int) -> str:
    """The sealed ``workspace.json`` of ai_session_workspace.py. Inlined: this script reaches workers on stdin."""
    session_dir = Path(path).parents[1]
    record_path = session_dir / "workspace.json"
    if os.path.lexists(record_path):
        found = _safe_load_json(record_path)
        repos = found.get("repositories") if isinstance(found, dict) else None
        seen = [(r.get("path"), r.get("start_revision")) for r in repos or []]
        if seen != [(p, r["base_sha"]) for p, r in _session_entries(path, request)]:
            raise ProvisionError("worktree_conflict", "the session directory records another workspace", path=path)
        return str(session_dir)
    for sub in ("evidence", "artifacts"):
        safe_private_dir(session_dir / sub, expected_uid, create=True)
    name, now = Path(path).name, utc_now()
    record = {
        "kind": "rootedops.session_workspace", "schema_version": SCHEMA_VERSION, "session_id": session_dir.name,
        "project": name, "state": "provisioned", "request": {}, "request_digest": request["request_digest"],
        "worker": {"account": account, "host": request["omnigent_host_name"]},
        "repositories": [{"name": Path(p).name, "url": url if p == path else _app_url(r["repository"]),
                          "path": p, "cache": None, "requested_revision": r["base_sha"], "revision_kind": "commit",
                          "start_revision": r["base_sha"], "branch": r["branch"]}
                         for p, r in _session_entries(path, request)],
        "launch_repository": name, "created_at": now, "updated_at": now,
        "state_history": [{"at": now, "from": None, "to": "provisioned", "note": "broker-authenticated clone"}],
        "fork_of": None, "artifact_review": None, "recovery": None, "archives": [],
        "isolation": "workspace-only: not operating-system isolation between sessions on one account",
    }
    record["digest"] = canonical_digest(record)
    atomic_private_write(record_path, record, expected_uid)
    return str(session_dir)


def _provision_app_clone(request: dict[str, Any], *, account: str, home: str, expected_uid: int,
                         policy: dict[str, Any], registry_path: Path, clone_url: str | None) -> dict[str, Any]:
    """Standalone clone authenticated by the GitHub App broker (#317).

    Not a linked worktree: its Git configuration must not be shared with
    SSH-authenticated checkouts. The broker assignment covers this directory, so
    every network command runs inside it.
    """
    registry = load_registry(registry_path, account, home, expected_uid)
    managed_root = os.path.normpath(registry["managed_roots"][0] if registry["managed_roots"]
                                    else policy["managed_roots"][0])
    path = app_workspace_path(managed_root, request["attempt_id"], request["repository"])
    env = dict(git_env(account, home), GIT_CONFIG_GLOBAL="/dev/null")  # no SSH rewrites or stored helpers
    cloned = [_app_clone(clone_path, entry, request["task_id"], account=account, home=home,
                         expected_uid=expected_uid, policy=policy, registry_path=registry_path, env=env,
                         clone_url=clone_url if entry is request else None)
              for clone_path, entry in _session_entries(path, request)]
    session = _write_app_session_record(path, request, account=account,
                                        url=clone_url or _app_url(request["repository"]), expected_uid=expected_uid)
    result = dict(cloned[0], workspace_manager="session-workspace", independent_clone=True, git_auth="github-app",
                  session_workspace=os.path.realpath(session), session_id=os.path.basename(session))
    if cloned[1:]:
        result["additional_workspaces"] = [
            {"repository": entry["repository"], "branch": entry["branch"], **item}
            for entry, item in zip(request["additional_repositories"], cloned[1:])]
    return result


def _app_clone(path: str, entry: dict[str, Any], task_id: str, *, account: str, home: str, expected_uid: int,
               policy: dict[str, Any], registry_path: Path, env: dict[str, str],
               clone_url: str | None) -> dict[str, Any]:
    """One standalone clone at an exact commit, registered for inventory."""
    base_sha, branch, resume = entry["base_sha"], entry["branch"], entry["existing_branch"]
    repository = entry["repository"]
    timeout = int(policy["git_timeout_seconds"])
    remote_timeout = int(policy["remote_timeout_seconds"])
    status = "already_exists"
    if os.path.lexists(path):
        safe_private_dir(Path(path), expected_uid, create=False)
    else:
        safe_private_dir(Path(path), expected_uid, create=True)
        status = "created"
    url = clone_url or _app_url(repository)
    if not os.path.isdir(os.path.join(path, ".git")):
        for args in (["init", "--quiet"], ["remote", "add", "origin", url],
                     ["config", "--add", "credential.helper", ""],
                     ["config", "--add", "credential.helper", APP_CREDENTIAL_HELPER],
                     ["config", "credential.useHttpPath", "true"], ["config", "core.sshCommand", "/bin/false"]):
            _git_or_fail(path, args, env, timeout, "workspace_create_failed", "git setup failed")
        Path(path, ".git", "rootedops-github.json").write_text(json.dumps(
            {"repository": repository, "previous_url": url, "linked_worktree": False}) + "\n")
    _git_or_fail(path, ["fetch", "--prune", "--no-tags", "origin"], env, remote_timeout,
                 "repository_read_unauthorized", "could not fetch with the assignment's credentials")
    if run_git(path, ["cat-file", "-e", f"{base_sha}^{{commit}}"], env, timeout=timeout)[0] != 0:
        raise ProvisionError("start_sha_unavailable", "the exact starting commit is not available from origin",
                             base_sha=base_sha)
    if not _git_text(path, ["for-each-ref", "--contains", base_sha, "--format=%(refname)", "refs/remotes/origin"],
                     env, timeout=timeout):
        raise ProvisionError("start_sha_unpublished", "the starting commit is not on any origin branch",
                             base_sha=base_sha)
    remote_branch = _git_text(path, ["rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}"], env,
                              timeout=timeout)
    if status == "already_exists" and _git_text(path, ["symbolic-ref", "--quiet", "--short", "HEAD"], env,
                                                timeout=timeout) == branch:
        head = _git_text(path, ["rev-parse", "--verify", "HEAD"], env, timeout=timeout)
        if head != base_sha:
            raise ProvisionError("worktree_conflict", "an existing workspace is on another commit", path=path)
    else:
        if resume and remote_branch != base_sha:
            raise ProvisionError("handoff_branch_moved", "the checkpoint branch is missing or moved", branch=branch)
        if not resume and remote_branch is not None:
            raise ProvisionError("branch_exists_on_remote", "a new task branch already exists on origin",
                                 branch=branch)
        _git_or_fail(path, ["checkout", "--quiet", "--no-track", "-b", branch, base_sha], env, timeout,
                     "workspace_create_failed", "git checkout failed")
    real = os.path.realpath(path)
    ws_id = stable_workspace_id(account, real)
    repo_id, _ = _resolve_clone_source(repository, None)
    project_id = f"proj-{hashlib.sha256(repo_id.lower().encode('utf-8')).hexdigest()[:12]}"
    _register(registry_path, account, home, expected_uid, {
        "workspace_id": ws_id, "path": path, "realpath": real, "role": "clone", "kind": "standalone_clone",
        "repository": repo_id, "project_id": project_id, "task_id": task_id, "branch": branch,
        "base_rev": base_sha, "adopted_at": utc_now(), "adopted_by": account,
        "note": "Managed broker-authenticated task clone (#317)"})
    authorization = {"read": "verified_fetch", "write": "not_required"}
    if entry["write_access"]:
        rc, _, _ = run_git(path, ["push", "--dry-run", "--porcelain", "origin", f"{base_sha}:refs/heads/{branch}"],
                           env, timeout=remote_timeout)
        if rc != 0:
            raise ProvisionError("repository_write_unauthorized", "the assignment cannot push the task branch")
        authorization["write"] = "verified_push_dry_run"
    return {"workspace_id": ws_id, "path": real, "head_rev": base_sha, "project_id": project_id,
            "worktree_status": status, "authorization": authorization,
            **_cleanliness(path, branch, env, timeout)}


def _provision_repository(request: dict[str, Any], *, account: str, home: str, expected_uid: int,
                          policy: dict[str, Any], registry_path: Path, clone_url: str | None) -> dict[str, Any]:
    base_sha, branch, resume = request["base_sha"], request["branch"], request["existing_branch"]
    # Base clone: reuse the existing protected base_repo or clone it (always fetch).
    base = provision_workspace(account=account, home=home, expected_uid=expected_uid, policy=policy,
                               registry_path=registry_path, repository=request["repository"],
                               clone_url=clone_url, project_id=request.get("project_id"), fetch=True)
    base_path = base["base_repo_path"]
    env = git_env(account, home)
    timeout = int(policy["git_timeout_seconds"])
    remote_timeout = int(policy["remote_timeout_seconds"])

    if run_git(base_path, ["cat-file", "-e", f"{base_sha}^{{commit}}"], env, timeout=timeout)[0] != 0:
        raise ProvisionError("start_sha_unavailable", "the exact starting commit is not available from origin",
                             base_sha=base_sha)
    published = _git_text(base_path, ["for-each-ref", "--contains", base_sha, "--format=%(refname)",
                                      "refs/remotes/origin"], env, timeout=timeout)
    if not published:
        raise ProvisionError("start_sha_unpublished", "the starting commit is not on any origin branch",
                             base_sha=base_sha)
    remote_branch = _git_text(base_path, ["rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}"],
                              env, timeout=timeout)
    if resume:
        # Handoff: continue exactly from the verified, published checkpoint.
        if remote_branch is None:
            raise ProvisionError("handoff_branch_missing", "the checkpoint branch is not on origin", branch=branch)
        if remote_branch != base_sha:
            raise ProvisionError("handoff_branch_moved", "origin branch moved after the verified checkpoint",
                                 branch=branch, expected=base_sha, observed=remote_branch)
    elif remote_branch is not None:
        raise ProvisionError("branch_exists_on_remote", "a new task branch already exists on origin",
                             branch=branch)

    # Task worktrees always live under the managed root, even when the base
    # clone is an adopted legacy checkout elsewhere.
    registry = load_registry(registry_path, account, home, expected_uid)
    managed_root = os.path.normpath(registry["managed_roots"][0] if registry["managed_roots"]
                                    else policy["managed_roots"][0])
    worktree_path = os.path.join(managed_root, "worktrees", _worktree_dir_slug(request["task_id"], branch))
    status = "created"
    if os.path.lexists(worktree_path):
        info = os.lstat(worktree_path)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode) or info.st_uid != expected_uid:
            raise ProvisionError("worktree_conflict", "worktree path is unsafe", path=worktree_path)
        wt_branch = _git_text(worktree_path, ["symbolic-ref", "--quiet", "--short", "HEAD"], env, timeout=timeout)
        wt_head = _git_text(worktree_path, ["rev-parse", "--verify", "HEAD"], env, timeout=timeout)
        if wt_branch != branch or wt_head != base_sha:
            raise ProvisionError("worktree_conflict", "an existing worktree is on another branch or commit",
                                 path=worktree_path, branch=wt_branch, head=wt_head)
        status = "already_exists"
    else:
        safe_private_dir(Path(worktree_path).parent, expected_uid, create=True)
        local = _git_text(base_path, ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], env,
                          timeout=timeout)
        if local is not None:
            # Only an interrupted earlier provisioning of this exact start is reusable.
            if local != base_sha:
                raise ProvisionError("local_branch_conflict", "a local branch with this name has other commits",
                                     branch=branch, observed=local)
            args = ["worktree", "add", worktree_path, branch]
        else:
            args = ["worktree", "add", "--no-track", "-b", branch, worktree_path, base_sha]
        _git_or_fail(base_path, args, env, timeout, "worktree_create_failed", "git worktree add failed")
        if resume:
            _git_or_fail(worktree_path, ["branch", f"--set-upstream-to=origin/{branch}", branch], env, timeout,
                         "worktree_create_failed", "could not track the checkpoint branch")
    head = _git_text(worktree_path, ["rev-parse", "--verify", "HEAD"], env, timeout=timeout)
    if head != base_sha:
        raise ProvisionError("start_sha_mismatch", "worktree HEAD is not the exact starting commit",
                             expected=base_sha, observed=head)
    real = os.path.realpath(worktree_path)
    ws_id = stable_workspace_id(account, real)
    _register(registry_path, account, home, expected_uid, {
        "workspace_id": ws_id, "path": worktree_path, "realpath": real, "role": "worktree",
        "kind": "linked_worktree", "repository": base["repository"], "project_id": base["project_id"],
        "task_id": request["task_id"], "branch": branch, "base_rev": base_sha,
        "main_repo_path": base_path, "adopted_at": utc_now(), "adopted_by": account,
        "note": "Managed isolated task worktree (#216 exact start)"})

    authorization = {"read": "verified_fetch", "write": "not_required"}
    if request["write_access"]:
        # Contacts receive-pack (where the host enforces write permission); sends nothing.
        rc, _, err = run_git(worktree_path, ["push", "--dry-run", "--porcelain", "origin",
                                             f"{base_sha}:refs/heads/{branch}"], env, timeout=remote_timeout)
        if rc != 0:
            raise ProvisionError("repository_write_unauthorized",
                                 "this account cannot push to the task branch on origin",
                                 git=err.decode("utf-8", errors="replace").strip()[:300])
        authorization["write"] = "verified_push_dry_run"
    return {"workspace_id": ws_id, "path": real, "head_rev": head, "project_id": base["project_id"],
            "base_workspace_id": base["base_workspace_id"], "base_repo_path": base_path,
            "base_repo_status": base["base_repo_status"], "worktree_status": status,
            "authorization": authorization, **_cleanliness(worktree_path, branch, env, timeout)}


def _provision_scratch(request: dict[str, Any], *, account: str, home: str, expected_uid: int,
                       policy: dict[str, Any], registry_path: Path) -> dict[str, Any]:
    registry = load_registry(registry_path, account, home, expected_uid)
    managed_root = os.path.normpath(registry["managed_roots"][0] if registry["managed_roots"]
                                    else policy["managed_roots"][0])
    path = os.path.join(managed_root, "scratch", _worktree_dir_slug(request["task_id"], None))
    marker = {"task_id": request["task_id"], "kind": "rootedops.scratch_workspace"}
    status = "created"
    if os.path.lexists(path):
        safe_private_dir(Path(path), expected_uid, create=False)
        found = _safe_load_json(Path(path) / SCRATCH_MARKER)
        if not (isinstance(found, dict) and found.get("task_id") == request["task_id"]):
            raise ProvisionError("worktree_conflict", "scratch path belongs to another task", path=path)
        status = "already_exists"
    else:
        safe_private_dir(Path(path), expected_uid, create=True)
        atomic_private_write(Path(path) / SCRATCH_MARKER, marker, expected_uid)
    real = os.path.realpath(path)
    ws_id = stable_workspace_id(account, real)
    _register(registry_path, account, home, expected_uid, {
        "workspace_id": ws_id, "path": path, "realpath": real, "role": "ephemeral", "kind": "scratch",
        "task_id": request["task_id"], "adopted_at": utc_now(), "adopted_by": account,
        "note": "Managed isolated scratch workspace (#216)"})
    return {"workspace_id": ws_id, "path": real, "worktree_status": status, "dirty_count": 0,
            "untracked_count": 0, "stash_count": 0, "unpublished_commits": 0}


def provision_task_workspace(request: dict[str, Any], *, account: str, home: str, expected_uid: int,
                             policy: dict[str, Any], registry_path: Path, clone_url: str | None = None,
                             host_name: str | None = None, omnigent_config: str | None = None,
                             lock_timeout: float = PROVISION_LOCK_TIMEOUT,
                             source_digest: str | None = None) -> dict[str, Any]:
    """Provision the workspace for one orchestration attempt and return its receipt.

    Runs as the worker account. Confirms the execution identity (Linux account
    and the runner's Omnigent host name) before touching anything, clones a
    missing per-worker base repository, starts a new task worktree at the exact
    requested SHA (or resumes the verified checkpoint branch on handoff), checks
    repository read and, when required, write authorization, and records the
    workspace in the per-account registry. Never resets, overwrites or removes.
    """
    request = validate_task_request(request)
    if request["owner_linux_account"] != account:
        raise ProvisionError("execution_identity_mismatch", "the request targets another Linux account",
                             expected=request["owner_linux_account"], observed=account)
    observed_host = host_name if host_name is not None else read_omnigent_host_name(home, omnigent_config)
    if observed_host != request["omnigent_host_name"]:
        raise ProvisionError("host_identity_mismatch", "this account's Omnigent runner is another host",
                             expected=request["omnigent_host_name"], observed=observed_host)
    wtype = request.get("workspace_type", "repository")
    with provision_lock(home, expected_uid, lock_timeout):
        if wtype == "repository" and request.get("git_auth") == "github-app":
            result = _provision_app_clone(request, account=account, home=home, expected_uid=expected_uid,
                                          policy=policy, registry_path=registry_path, clone_url=clone_url)
        elif wtype == "scratch":
            result = _provision_scratch(request, account=account, home=home, expected_uid=expected_uid,
                                        policy=policy, registry_path=registry_path)
        else:
            result = _provision_repository(request, account=account, home=home, expected_uid=expected_uid,
                                           policy=policy, registry_path=registry_path, clone_url=clone_url)
    receipt = {"schema_version": SCHEMA_VERSION, "kind": TASK_RECEIPT_KIND, "workspace_type": wtype,
               "request_digest": request["request_digest"], "task_id": request["task_id"],
               "attempt_id": request["attempt_id"], "dispatch_key": request["dispatch_key"],
               "linux_account": account, "omnigent_host_name": observed_host,
               "repository": request.get("repository"), "branch": request.get("branch"),
               "base_rev": request.get("base_sha"), "head_rev": result.pop("head_rev", None),
               "start_verified": wtype == "repository", "provisioned_at": utc_now(),
               "provisioner": provisioner_identity(source_digest), **result}
    receipt.setdefault("session_workspace", receipt["path"])
    receipt["permission_contract"] = {"mode": "supervised_approval", "unattended_execution_authorized": False}
    return receipt


def invoke_worker_provision(account: str, request: dict[str, Any], *, runner=subprocess.run,
                            timeout: int = MAX_SUDO_TIMEOUT) -> dict[str, Any]:
    """Run provisioning as ``account`` through a pre-authorized sudo rule.

    The script travels on stdin (as for inventory) so the worker needs no
    RootedOps checkout; the request travels as an argument. The sudo rule is an
    operator decision and is not created here.
    """
    source = Path(__file__).read_bytes()
    sent = "sha256:" + hashlib.sha256(source).hexdigest()
    cmd = ["sudo", "-n", "-H", "-u", account, "--", "/usr/bin/python3", "-", "provision-task",
           "--source-digest", sent, "--request-json", json.dumps(request, sort_keys=True, separators=(",", ":"))]
    try:
        proc = runner(cmd, input=source, stdout=subprocess.PIPE,
                      stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProvisionError("worker_provision_unreachable", "could not run provisioning as the worker",
                             error=type(exc).__name__) from None
    if len(proc.stdout) > MAX_RESPONSE:
        raise ProvisionError("worker_provision_failed", "oversized provisioning response")
    try:
        data = json.loads(proc.stdout.decode("utf-8"))
    except ValueError:
        raise ProvisionError("worker_provision_failed", "provisioning returned no JSON",
                             returncode=proc.returncode) from None
    if proc.returncode != 0:
        err = data if isinstance(data, dict) else {}
        raise ProvisionError(err.get("error") or "worker_provision_failed", err.get("detail") or "refused",
                             **(err.get("facts") or {}))
    if not isinstance(data, dict) or data.get("linux_account") != account:
        raise ProvisionError("execution_identity_mismatch", "the receipt is for another account")
    if (data.get("provisioner") or {}).get("revision") != sent:
        raise ProvisionError("provisioner_mismatch", "the receipt was not produced by the script that was sent")
    return data


def format_bytes(num: int) -> str:
    value = float(num)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f}{unit}" if unit != "B" else f"{int(value)}B"
        value /= 1024
    return f"{num}B"


def format_age(seconds: int) -> str:
    if seconds >= 86400:
        return f"{seconds // 86400}d{(seconds % 86400) // 3600}h"
    if seconds >= 3600:
        return f"{seconds // 3600}h{(seconds % 3600) // 60}m"
    return f"{seconds // 60}m"


def format_inventory_text(report: dict[str, Any]) -> str:
    lines: list[str] = []
    if "accounts" in report:
        lines.append(f"Workspace Inventory ({report['observed_at']})")
        for acct_report in report["accounts"]:
            lines.append("")
            lines.append(format_inventory_text(acct_report))
        return "\n".join(lines)

    acct = report["linux_account"]
    status = report.get("status", "ok")
    lines.append(f"=== Account: {acct} (status={status}) ===")
    if status != "ok":
        lines.append(f"  Error: {report.get('error', 'probe_failed')}")
        return "\n".join(lines)
    summary = report["summary"]
    lines.append(
        f"  Total: {summary['total_workspaces']} workspaces, "
        f"{format_bytes(summary['total_bytes'])}, "
        f"reclaimable={format_bytes(summary['reclaimable_bytes'])}, "
        f"auto_delete={report.get('auto_delete_enabled', False)}"
    )
    if not report["workspaces"]:
        lines.append("  (no workspaces found)")
        return "\n".join(lines)
    for ws in report["workspaces"]:
        lines.append(
            f"  [{ws['classification']}] {ws['workspace_id']} {ws['path']}"
        )
        lines.append(
            f"    kind={ws['kind']} role={ws['role']} repo={ws['repository'] or '-'} "
            f"branch={ws['branch'] or ('DETACHED' if ws['detached_head'] else '-')} "
            f"size={format_bytes(ws['size_bytes'])} age={format_age(ws['age_seconds'])} "
            f"remote={ws['remote_check_status']}"
        )
        if ws["dirty_count"] or ws["untracked_count"] or ws["ignored_unique_count"] or ws["stash_count"]:
            lines.append(
                f"    state: dirty={ws['dirty_count']} untracked={ws['untracked_count']} "
                f"ignored_unique={ws['ignored_unique_count']} stash={ws['stash_count']}"
            )
        if ws["active_pids"] or ws["active_session_ids"] or ws["interrupted_session_ids"]:
            lines.append(
                f"    activity: pids={ws['active_pids']} active_sessions={ws['active_session_ids']} "
                f"interrupted_sessions={ws['interrupted_session_ids']}"
            )
        if ws["reasons"]:
            lines.append(f"    reasons: {', '.join(ws['reasons'])}")
    return "\n".join(lines)


def format_plan_text(plan: dict[str, Any]) -> str:
    s = plan["summary"]
    lines = [
        f"Cleanup Plan: {plan['plan_id']} (account={plan['linux_account']})",
        f"  generated_at={plan['generated_at']} approval_required=True auto_delete_enabled=False",
        f"  candidates={s['candidate_count']} protected={s['protected_count']} "
        f"reclaimable={format_bytes(s['reclaimable_bytes'])}",
    ]
    if plan["candidates"]:
        lines.append("  Eligible candidates:")
        for c in plan["candidates"]:
            lines.append(
                f"    - {c['workspace_id']} {c['path']} ({c['removal_method']}, "
                f"{format_bytes(c['size_bytes'])}, age={format_age(c['age_seconds'])}, "
                f"branch={c['branch']}, rev={str(c['head_rev'])[:12]})"
            )
    else:
        lines.append("  Eligible candidates: (none)")
    if plan["protected"]:
        lines.append("  Protected:")
        for p in plan["protected"]:
            lines.append(
                f"    - [{p['classification']}] {p['workspace_id']} {p['path']} "
                f"reasons={','.join(p['reasons'])}"
            )
    return "\n".join(lines)


def invoke_worker_inventory(account: str, args: argparse.Namespace) -> dict[str, Any]:
    source = Path(__file__).read_bytes()
    cmd = [
        "sudo", "-n", "-H", "-u", account, "--",
        "/usr/bin/python3", "-", "--local-worker", account,
    ]
    if not args.verify_remote:
        cmd.append("--no-remote-check")
    if not args.include_legacy:
        cmd.append("--no-legacy")
    if args.retention_days is not None:
        cmd.extend(["--retention-days", str(args.retention_days)])
    if args.min_age_hours is not None:
        cmd.extend(["--min-age-hours", str(args.min_age_hours)])
    if args.now:
        cmd.extend(["--now", args.now])
    try:
        proc = subprocess.run(
            cmd,
            input=source,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=MAX_SUDO_TIMEOUT,
        )
        if proc.returncode != 0 or len(proc.stdout) > MAX_RESPONSE:
            raise CleanupError("worker_probe_failed")
        data = json.loads(proc.stdout.decode("utf-8"))
        if data.get("linux_account") != account or data.get("schema_version") != SCHEMA_VERSION:
            raise CleanupError("worker_identity_mismatch")
        return data
    except (OSError, ValueError, CleanupError, subprocess.SubprocessError):
        return {
            "schema_version": SCHEMA_VERSION,
            "observed_at": utc_now(),
            "linux_account": account,
            "status": "worker_probe_failed",
            "error": "worker_probe_failed",
            "workspaces": [],
        }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command")

    def add_common_scan_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--policy", help="path to JSON cleanup policy file")
        p.add_argument("--registry", help="path to workspace registry JSON file")
        p.add_argument("--sessions-file", help="path to JSON Omnigent session metadata")
        p.add_argument("--root", dest="extra_roots", action="append", default=[],
                       help="additional directory to inspect read-only")
        p.add_argument("--no-remote-check", dest="verify_remote", action="store_false", default=True,
                       help="skip read-only git ls-remote verification (marks workspaces protected)")
        p.add_argument("--no-legacy", dest="include_legacy", action="store_false", default=True,
                       help="scan only managed roots and registered workspaces")
        p.add_argument("--retention-days", type=int, help="override retention interval in days")
        p.add_argument("--min-age-hours", type=int, help="override minimum age floor in hours")
        p.add_argument("--now", help="ISO-8601 UTC timestamp override for deterministic evaluation")
        p.add_argument("--format", choices=("json", "text"), default="json")
        p.add_argument("--output", help="write JSON report atomically (mode 0600)")

    inv_p = sub.add_parser("inventory", help="read-only workspace inventory")
    inv_p.add_argument("--account", action="append", choices=WORKER_ACCOUNTS,
                       help="target dedicated worker account (operator mode with existing sudo)")
    inv_p.add_argument("--self", action="store_true",
                       help="inventory only the current account without sudo")
    inv_p.add_argument("--local-worker", choices=WORKER_ACCOUNTS, help=argparse.SUPPRESS)
    add_common_scan_args(inv_p)

    adopt_p = sub.add_parser("adopt", help="explicitly register validated legacy workspaces")
    adopt_p.add_argument("--path", dest="paths", action="append", required=True,
                         help="absolute path to legacy workspace (repeatable)")
    adopt_p.add_argument("--role", choices=ALLOWED_ROLES, required=True)
    adopt_p.add_argument("--note", default="")
    adopt_p.add_argument("--policy")
    adopt_p.add_argument("--registry")
    adopt_p.add_argument("--sessions-file")

    prov_p = sub.add_parser(
        "provision",
        help="idempotently provision a managed base clone and optional isolated task worktree",
    )
    prov_p.add_argument("--workspace-request", dest="workspace_request_path",
                        help="JSON file containing a #216 workspace_request or recommendation")
    prov_p.add_argument("--repository", help="repository identifier (e.g. RayzorDuff/RootedOps)")
    prov_p.add_argument("--clone-url", help="explicit clone URL (defaults to SSH GitHub URL)")
    prov_p.add_argument("--base-ref", default="main", help="base branch or ref (default: main)")
    prov_p.add_argument("--branch", help="task branch name for an isolated worktree")
    prov_p.add_argument("--task-id", help="logical task identifier")
    prov_p.add_argument("--project-id", help="logical Omnigent project identifier shared across workers")
    prov_p.add_argument("--create-worktree", action="store_true",
                        help="create/verify an isolated task worktree in addition to the base clone")
    prov_p.add_argument("--fetch", action="store_true",
                        help="fetch origin refs when reusing an existing base clone")
    prov_p.add_argument("--dry-run", action="store_true",
                        help="plan provisioning without cloning, fetching, or writing registry")
    prov_p.add_argument("--policy")
    prov_p.add_argument("--registry")
    prov_p.add_argument("--format", choices=("json", "text"), default="json")

    task_p = sub.add_parser(
        "provision-task",
        help="provision the workspace for one #216 orchestration attempt and print its receipt",
    )
    src = task_p.add_mutually_exclusive_group(required=True)
    src.add_argument("--request", dest="task_request_path", help="rootedops.workspace_request JSON file")
    src.add_argument("--request-json", dest="task_request_json", help="rootedops.workspace_request JSON text")
    task_p.add_argument("--clone-url", help="explicit clone URL (defaults to SSH GitHub URL)")
    task_p.add_argument("--source-digest", help=argparse.SUPPRESS)  # set by invoke_worker_provision
    task_p.add_argument("--omnigent-config", help="runner config.yaml to read host.name from (default ~/.omnigent)")
    task_p.add_argument("--policy")
    task_p.add_argument("--registry")

    plan_p = sub.add_parser("plan", help="generate a reviewed non-destructive cleanup plan")
    add_common_scan_args(plan_p)

    apply_p = sub.add_parser("apply", help="revalidate and apply a reviewed cleanup plan")
    apply_p.add_argument("--plan", required=True, help="path to reviewed plan JSON file")
    apply_p.add_argument("--execute", action="store_true",
                         help="perform removal (default is dry-run revalidation only)")
    apply_p.add_argument("--approve-plan-id", help="exact plan_id confirming operator approval")
    apply_p.add_argument("--workspace-id", dest="workspace_ids", action="append",
                         help="restrict execution to specific approved workspace IDs")
    apply_p.add_argument("--policy")
    apply_p.add_argument("--registry")
    apply_p.add_argument("--sessions-file")
    apply_p.add_argument("--retention-days", type=int, help="override retention interval matching plan")
    apply_p.add_argument("--min-age-hours", type=int, help="override minimum age floor matching plan")
    apply_p.add_argument("--receipt", help="write machine-readable receipt JSON (mode 0600)")
    apply_p.add_argument("--now", help="ISO-8601 UTC timestamp override")
    apply_p.add_argument("--format", choices=("json", "text"), default="json")

    pol_p = sub.add_parser("policy", help="show default policy or validate a policy file")
    pol_group = pol_p.add_mutually_exclusive_group(required=True)
    pol_group.add_argument("--show-default", action="store_true")
    pol_group.add_argument("--validate", dest="validate_path")

    # Allow streamed --local-worker invocation without subcommand
    ap.add_argument("--local-worker", choices=WORKER_ACCOUNTS, help=argparse.SUPPRESS)
    ap.add_argument("--no-remote-check", dest="verify_remote", action="store_false", default=True,
                    help=argparse.SUPPRESS)
    ap.add_argument("--no-legacy", dest="include_legacy", action="store_false", default=True,
                    help=argparse.SUPPRESS)
    ap.add_argument("--retention-days", type=int, help=argparse.SUPPRESS)
    ap.add_argument("--min-age-hours", type=int, help=argparse.SUPPRESS)
    ap.add_argument("--now", help=argparse.SUPPRESS)

    return ap


def _emit_output(payload: dict[str, Any], fmt: str, output_path: str | None, expected_uid: int,
                 text_fn: Any = None) -> None:
    if output_path:
        atomic_private_write(Path(output_path), payload, expected_uid)
    if fmt == "text" and text_fn is not None:
        print(text_fn(payload))
    else:
        print(json.dumps(payload, indent=2))


def main() -> int:
    ap = build_parser()
    args = ap.parse_args()
    info = pwd.getpwuid(os.geteuid())
    current_account = info.pw_name
    home = info.pw_dir
    uid = info.pw_uid

    try:
        if args.command is None and args.local_worker:
            report = run_local_inventory(
                args.local_worker,
                verify_remote=args.verify_remote,
                include_legacy=args.include_legacy,
                retention_days_override=args.retention_days,
                min_age_hours_override=args.min_age_hours,
                now_iso=args.now,
            )
            print(json.dumps(report))
            return 0

        command = args.command or "inventory"
        if command == "policy":
            if args.show_default:
                print(json.dumps(default_policy(current_account, home), indent=2))
                return 0
            policy = load_policy(args.validate_path, current_account, home)
            print(json.dumps({"status": "valid", "policy_digest": sha256_json(policy), "policy": policy}, indent=2))
            return 0

        if command == "inventory":
            if getattr(args, "local_worker", None):
                report = run_local_inventory(
                    args.local_worker,
                    verify_remote=args.verify_remote,
                    include_legacy=args.include_legacy,
                    retention_days_override=args.retention_days,
                    min_age_hours_override=args.min_age_hours,
                    now_iso=args.now,
                )
                print(json.dumps(report))
                return 0

            if getattr(args, "self", False):
                if getattr(args, "account", None):
                    ap.error("--self cannot be combined with --account")
                report = run_local_inventory(
                    current_account,
                    policy_path=args.policy,
                    registry_path=args.registry,
                    sessions_file=args.sessions_file,
                    extra_roots=args.extra_roots,
                    include_legacy=args.include_legacy,
                    verify_remote=args.verify_remote,
                    retention_days_override=args.retention_days,
                    min_age_hours_override=args.min_age_hours,
                    now_iso=args.now,
                )
                _emit_output(report, args.format, args.output, uid, format_inventory_text)
                return 0

            if os.geteuid() == 0:
                ap.error("run as a trusted non-root operator with existing sudo authorization, or use --self")

            if getattr(args, "account", None) or current_account not in WORKER_ACCOUNTS:
                if any((args.policy, args.registry, args.sessions_file, args.extra_roots)):
                    ap.error("custom policy/registry/sessions/root options require --self")
                accounts = args.account or list(WORKER_ACCOUNTS)
                reports = [invoke_worker_inventory(acct, args) for acct in accounts]
                envelope = {
                    "schema_version": SCHEMA_VERSION,
                    "observed_at": utc_now(),
                    "auto_delete_enabled": False,
                    "accounts": reports,
                }
                _emit_output(envelope, args.format, args.output, uid, format_inventory_text)
                return 1 if any(r.get("status") != "ok" for r in reports) else 0

            # Default unprivileged worker invocation operates strictly on self.
            report = run_local_inventory(
                current_account,
                policy_path=args.policy,
                registry_path=args.registry,
                sessions_file=args.sessions_file,
                extra_roots=args.extra_roots,
                include_legacy=args.include_legacy,
                verify_remote=args.verify_remote,
                retention_days_override=args.retention_days,
                min_age_hours_override=args.min_age_hours,
                now_iso=args.now,
            )
            _emit_output(report, args.format, args.output, uid, format_inventory_text)
            return 0

        if command == "adopt":
            policy = load_policy(args.policy, current_account, home)
            reg_path = Path(args.registry) if args.registry else default_registry_path(home)
            result = adopt_workspaces(
                args.paths, args.role, account=current_account, home=home,
                expected_uid=uid, registry_path=reg_path, policy=policy,
                note=args.note, sessions_file=args.sessions_file,
            )
            print(json.dumps(result, indent=2))
            return 0

        if command == "provision":
            policy = load_policy(args.policy, current_account, home)
            reg_path = Path(args.registry) if args.registry else default_registry_path(home)
            ws_req = None
            if args.workspace_request_path:
                req_path = Path(args.workspace_request_path)
                if req_path.is_symlink():
                    raise CleanupError("Refusing symlinked workspace request file")
                raw_req = json.loads(req_path.read_text(encoding="utf-8"))
                if not isinstance(raw_req, dict):
                    raise CleanupError("Workspace request must be a JSON object")
                if isinstance(raw_req.get("recommendation"), dict) and isinstance(
                    raw_req["recommendation"].get("workspace_request"), dict
                ):
                    ws_req = raw_req["recommendation"]["workspace_request"]
                else:
                    ws_req = raw_req
            result = provision_workspace(
                account=current_account,
                home=home,
                expected_uid=uid,
                policy=policy,
                registry_path=reg_path,
                repository=args.repository,
                clone_url=args.clone_url,
                base_ref=args.base_ref,
                branch=args.branch,
                task_id=args.task_id,
                project_id=args.project_id,
                create_worktree=args.create_worktree,
                fetch=args.fetch,
                dry_run=args.dry_run,
                workspace_request=ws_req,
            )
            _emit_output(result, args.format, None, uid)
            return 0

        if command == "provision-task":
            if args.task_request_path:
                req_path = Path(args.task_request_path)
                if req_path.is_symlink():
                    raise CleanupError("Refusing symlinked workspace request file")
                raw = req_path.read_text(encoding="utf-8")
            else:
                raw = args.task_request_json
            try:
                receipt = provision_task_workspace(
                    json.loads(raw), account=current_account, home=home, expected_uid=uid,
                    policy=load_policy(args.policy, current_account, home),
                    registry_path=Path(args.registry) if args.registry else default_registry_path(home),
                    clone_url=args.clone_url, omnigent_config=args.omnigent_config,
                    source_digest=args.source_digest)
            except ProvisionError as exc:
                print(json.dumps(exc.as_dict(), sort_keys=True))
                return 2
            except ValueError:
                print(json.dumps({"error": "workspace_request_invalid", "detail": "request is not JSON"}))
                return 2
            print(json.dumps(receipt, indent=2, sort_keys=True))
            return 0

        if command == "plan":
            policy = load_policy(
                args.policy, current_account, home,
                retention_days_override=args.retention_days,
                min_age_hours_override=args.min_age_hours,
            )
            inventory = run_local_inventory(
                current_account,
                policy_path=args.policy,
                registry_path=args.registry,
                sessions_file=args.sessions_file,
                extra_roots=args.extra_roots,
                include_legacy=args.include_legacy,
                verify_remote=args.verify_remote,
                retention_days_override=args.retention_days,
                min_age_hours_override=args.min_age_hours,
                now_iso=args.now,
            )
            plan = build_plan(inventory, policy)
            _emit_output(plan, args.format, args.output, uid, format_plan_text)
            return 0

        if command == "apply":
            plan_path = Path(args.plan)
            if plan_path.is_symlink():
                raise CleanupError("Refusing symlinked plan file")
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            policy = load_policy(
                args.policy, current_account, home,
                retention_days_override=args.retention_days,
                min_age_hours_override=args.min_age_hours,
            )
            reg_path = Path(args.registry) if args.registry else default_registry_path(home)
            receipt_path = Path(args.receipt) if args.receipt else None
            receipt = apply_plan(
                plan,
                account=current_account,
                home=home,
                expected_uid=uid,
                policy=policy,
                registry_path=reg_path,
                execute=args.execute,
                approve_plan_id=args.approve_plan_id,
                workspace_ids=args.workspace_ids,
                sessions_file=args.sessions_file,
                receipt_path=receipt_path,
                now_iso=args.now,
            )
            print(json.dumps(receipt, indent=2))
            return 1 if receipt["status"] == "partial" else 0

        ap.error(f"Unknown command: {command}")
        return 2
    except CleanupError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
