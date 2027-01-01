#!/usr/bin/env python3
"""Deterministic per-session workspace management for Omnigent workers (RootedOps).

An Omnigent *project* is a repository association and policy, never a shared
development directory. Every session receives its own workspace, provisioned by
this tool (not by an AI model) before the worker starts::

    <root>/                       (default ~/omnigent-workspaces)
      repositories/<Name>.git/    pristine bare caches, maintained here only
      sessions/<session-id>/
        workspace.json            sealed record: identity, revisions, worker, state
        assignment.md
        repositories/<Name>/      independent clone: own .git, no alternates
        evidence/  artifacts/
      archive/<session-id>/       verified tar archives and manifests

Everything runs as the worker's own unprivileged Linux account. Workspace
isolation is *not* operating-system isolation: workers sharing an account can
read each other's directories. See docs/operations/omnigent.md.

Commands print JSON. Mutating commands that destroy data are dry runs unless
``--apply`` is given. No command pushes, force-resets, cleans or reads another
account's files, and none touches the Omnigent installation or its credentials.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import fnmatch
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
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


rec = _load("ai_task_recovery", "ai_task_recovery.py")  # inventory, sensitive-path rules, process references

SCHEMA_VERSION = 1
WORKSPACE_KIND = "rootedops.session_workspace"
POLICY_KIND = "rootedops.session_workspace_policy"
EXPORT_KIND = "rootedops.session_recovery_export"
ARCHIVE_KIND = "rootedops.session_archive"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
FULL_SHA = re.compile(r"[0-9a-f]{40}")
STATES = ("provisioned", "active", "interrupted", "recovering", "completed", "in_review", "archived")
TRANSITIONS = {
    "provisioned": ("active", "interrupted", "completed", "recovering", "archived"),
    "active": ("interrupted", "completed", "recovering"),
    "interrupted": ("active", "recovering", "completed", "archived"),
    "recovering": ("interrupted", "completed", "archived"),
    "completed": ("in_review", "active", "recovering", "archived"),
    "in_review": ("completed", "active", "archived"),
    "archived": (),
}
GIT_TIMEOUT = 300
FETCH_TIMEOUT = 600
CREDENTIAL_URL = re.compile(r"^[a-z][a-z0-9+.-]*://[^/@]*:[^/@]*@", re.I)
FORBIDDEN_EXPORT_DIRS = rec.SENSITIVE_NAMES + ("*.db", "*.db-*", "*.sqlite", "*.sqlite3", "*token*", "*oauth*",
                                               "*cookie*", "*.jsonl", "auth*.json")
MAX_EXPORT_FILE = 8 * 1024 * 1024


class SessionWorkspaceError(Exception):
    def __init__(self, code, detail, **facts):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.facts = code, detail, facts


def _require(condition, code, detail, **facts):
    if not condition:
        raise SessionWorkspaceError(code, detail, **facts)


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso(when=None):
    return (when or now()).isoformat().replace("+00:00", "Z")


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_name(value, label):
    _require(isinstance(value, str) and NAME.fullmatch(value) and ".." not in value, "invalid_name",
             f"{label} must match [A-Za-z0-9][A-Za-z0-9._-]{{0,63}} and must not contain '..'", field=label)
    return value


def _git_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k in ("GIT_SSH_COMMAND",)}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    return env


def git(cwd, *args, check=True, timeout=GIT_TIMEOUT, input_=None):
    try:
        proc = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=cwd, env=_git_env(),
                              capture_output=True, input=input_, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise SessionWorkspaceError("git_timeout", f"git {args[0]} timed out", seconds=timeout) from None
    if check and proc.returncode:
        raise SessionWorkspaceError("git_failed", f"git {args[0]} failed",
                                    stderr=_scrub(proc.stderr.decode(errors="replace"))[-400:])
    return proc


def gtext(cwd, *args, **kw):
    return git(cwd, *args, **kw).stdout.decode("utf-8", "replace").strip()


def _scrub(text):
    return re.sub(r"(?i)(://)[^/@\s]+@", r"\1***@", text)


def write_private_json(path, data):
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def seal(record):
    body = {k: v for k, v in record.items() if k != "digest"}
    record["digest"] = digest(body)
    return record


def check_seal(record, what):
    body = {k: v for k, v in record.items() if k != "digest"}
    _require(record.get("digest") == digest(body), "record_tampered", f"{what} does not match its digest")
    return record


def current_uid():
    return os.geteuid()


def disk_usage(path):
    total = 0
    for base, dirs, files in os.walk(path):
        for name in files + dirs:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(base, name)).st_size
    return total


def _within(child, parent):
    child, parent = os.path.realpath(child), os.path.realpath(parent)
    return child == parent or child.startswith(parent.rstrip("/") + "/")


# ------------------------------------------------------------------ policy

def load_policy(path):
    try:
        policy = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise SessionWorkspaceError("policy_unreadable", f"cannot read the policy: {exc}") from None
    _require(policy.get("kind") == POLICY_KIND and policy.get("schema_version") == SCHEMA_VERSION,
             "policy_invalid", f"policy kind must be {POLICY_KIND} schema {SCHEMA_VERSION}")
    repos = policy.get("repositories") or {}
    _require(repos and isinstance(repos, dict), "policy_invalid", "policy defines no repositories")
    for name, spec in repos.items():
        check_name(name, "repository")
        _require(isinstance(spec.get("url"), str) and spec["url"] and not CREDENTIAL_URL.match(spec["url"]),
                 "policy_invalid", "repository url is missing or embeds credentials", repository=name)
        _require(isinstance(spec.get("default_branch", "main"), str), "policy_invalid", "bad default_branch")
    for pname, proj in (policy.get("projects") or {}).items():
        check_name(pname, "project")
        _require(proj.get("repositories") and set(proj["repositories"]) <= set(repos), "policy_invalid",
                 "project references an undefined repository", project=pname)
    _require(policy.get("projects"), "policy_invalid", "policy defines no projects")
    return policy


class Manager:
    def __init__(self, root, policy, *, worker_account=None):
        self.root = Path(root).expanduser()
        self.policy = policy
        self.uid = current_uid()
        self.account = worker_account or _account()
        self._fault = None  # test hook: name of a step at which to raise
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        _require(not self.root.is_symlink() and self.root.stat().st_uid == self.uid, "root_unsafe",
                 "the workspace root must be a real directory owned by this account")
        for sub in ("repositories", "sessions", "archive", ".locks"):
            p = self.root / sub
            if not p.exists():
                p.mkdir(mode=0o700)
            _require(not p.is_symlink() and p.is_dir() and p.stat().st_uid == self.uid, "root_unsafe",
                     f"{sub} must be a real directory owned by this account")

    # ---------------------------------------------------------- locking
    @contextlib.contextmanager
    def lock(self, name, timeout=300):
        path = self.root / ".locks" / f"{name}.lock"
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + timeout
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    _require(time.monotonic() < deadline, "lock_timeout", f"timed out waiting for {name}")
                    time.sleep(0.05)
            yield
        finally:
            os.close(fd)

    def _fail_at(self, step):
        if self._fault == step:
            raise SessionWorkspaceError("injected_fault", f"fault injected at {step}")

    # ----------------------------------------------------------- paths
    def session_dir(self, session_id):
        return self.root / "sessions" / check_name(session_id, "session_id")

    def cache_dir(self, repo):
        return self.root / "repositories" / f"{check_name(repo, 'repository')}.git"

    def forbidden_paths(self):
        return [os.path.realpath(os.path.expanduser(p)) for p in self.policy.get("forbidden_paths", [])]

    # ----------------------------------------------------------- caches
    def ensure_cache(self, repo):
        """Create or refresh the pristine bare cache from the authorized remote; fail closed on any error."""
        spec = self.policy["repositories"][repo]
        cache = self.cache_dir(repo)
        with self.lock(f"cache-{repo}"):
            if not cache.exists():
                tmp = cache.with_name(f".{cache.name}.{secrets.token_hex(4)}")
                git(self.root, "init", "--bare", "--quiet", str(tmp))
                git(tmp, "remote", "add", "origin", spec["url"])
                os.chmod(tmp, 0o700)
                os.rename(tmp, cache)
            _require(gtext(cache, "rev-parse", "--is-bare-repository") == "true", "cache_not_bare",
                     "the repository cache is not a bare repository", repository=repo)
            _require(gtext(cache, "config", "--get", "remote.origin.url", check=False) == spec["url"],
                     "cache_remote_mismatch", "the cache origin differs from the authorized remote", repository=repo)
            _require(not (cache / "objects" / "info" / "alternates").exists(), "cache_shared_objects",
                     "the cache must not depend on shared objects", repository=repo)
            git(cache, "fetch", "--prune", "--force", "--update-head-ok", "--quiet", "origin",
                "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*", timeout=FETCH_TIMEOUT)
            default = spec.get("default_branch", "main")
            if git(cache, "rev-parse", "--verify", "-q", f"refs/heads/{default}", check=False).returncode == 0:
                git(cache, "symbolic-ref", "HEAD", f"refs/heads/{default}")
        return cache

    def resolve_revision(self, repo, cache, revision):
        """Resolve a branch, tag or full commit id against the freshly fetched authorized remote."""
        spec = self.policy["repositories"][repo]
        rev = revision or spec.get("default_branch", "main")
        if FULL_SHA.fullmatch(rev):
            _require(git(cache, "cat-file", "-e", f"{rev}^{{commit}}", check=False).returncode == 0,
                     "revision_not_found", "the commit is not in the authorized remote", repository=repo, revision=rev)
            held = gtext(cache, "for-each-ref", "--contains", rev, "refs/heads", "refs/tags")
            _require(bool(held), "revision_not_on_remote",
                     "the commit is not reachable from any branch or tag of the authorized remote",
                     repository=repo, revision=rev)
            return rev, "commit"
        _require(not re.fullmatch(r"[0-9a-f]{4,39}", rev), "revision_ambiguous",
                 "abbreviated commit ids are refused; give the full 40-character id", revision=rev)
        name = rev[len("origin/"):] if rev.startswith("origin/") else rev
        for ref, kind in ((f"refs/heads/{name}", "branch"), (f"refs/tags/{name}", "tag")):
            proc = git(cache, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}", check=False)
            if proc.returncode == 0:
                return proc.stdout.decode().strip(), kind
        raise SessionWorkspaceError("revision_not_found", "no such branch, tag or commit on the authorized remote",
                                    repository=repo, revision=rev)

    # --------------------------------------------------------- clones
    def _clone(self, repo, cache, dest, sha, branch):
        """Independent clone: copied objects (no alternates, no hardlinks), real origin URL, new branch."""
        spec = self.policy["repositories"][repo]
        git(self.root, "clone", "--quiet", "--no-hardlinks", "--no-checkout", str(cache), str(dest))
        git(dest, "remote", "set-url", "origin", spec["url"])
        self._fail_at("after_clone")
        git(dest, "-c", "advice.detachedHead=false", "checkout", "--quiet", "-B", branch, sha)
        _require(gtext(dest, "rev-parse", "HEAD") == sha, "checkout_mismatch", "checked-out revision differs",
                 repository=repo)
        _require((dest / ".git").is_dir() and not (dest / ".git" / "objects" / "info" / "alternates").exists(),
                 "clone_not_independent", "the clone shares Git metadata or objects", repository=repo)

    def _branch_for(self, session_id, override, cache):
        branch = override or f"{self.policy.get('branch_prefix', 'omnigent/')}{session_id}"
        _require(git(self.root, "check-ref-format", "--branch", branch, check=False).returncode == 0,
                 "invalid_branch", "not a valid branch name", branch=branch)
        _require(git(cache, "rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False).returncode != 0,
                 "branch_exists_on_remote", "that branch already exists on the authorized remote; pick another",
                 branch=branch)
        return branch

    def _repo_record(self, repo, cache, dest, rev_request, sha, kind, branch):
        spec = self.policy["repositories"][repo]
        return {"name": repo, "url": spec["url"], "path": str(dest), "cache": str(cache),
                "requested_revision": rev_request or spec.get("default_branch", "main"), "revision_kind": kind,
                "start_revision": sha, "branch": branch}

    # ------------------------------------------------------- load/save
    def load(self, session_id):
        path = self.session_dir(session_id) / "workspace.json"
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            raise SessionWorkspaceError("session_not_found", "no provisioned workspace record",
                                        session_id=session_id) from None
        return check_seal(record, "workspace.json")

    def _save(self, session_dir, record):
        record["updated_at"] = iso()
        write_private_json(Path(session_dir) / "workspace.json", seal(record))

    def _transition(self, record, state, note):
        if state != record["state"]:
            _require(state in TRANSITIONS[record["state"]], "invalid_transition",
                     f"cannot go from {record['state']} to {state}", allowed=list(TRANSITIONS[record["state"]]))
        record["state_history"].append({"at": iso(), "from": record["state"], "to": state, "note": note})
        record["state"] = state

    # ------------------------------------------------------ provision
    def provision(self, session_id, project, *, revisions=None, repositories=None, branch=None, worker=None,
                  assignment="", launch_directory_repo=None, _fork=None):
        check_name(session_id, "session_id")
        proj = (self.policy["projects"]).get(project)
        _require(proj is not None, "project_unknown", "the project is not defined in the policy", project=project)
        repos = list(repositories or [proj.get("default_repository") or proj["repositories"][0]])
        _require(len(set(repos)) == len(repos), "invalid_request", "duplicate repositories")
        for repo in repos:
            _require(repo in proj["repositories"], "repository_not_authorized",
                     "the repository is not authorized for the project", repository=repo, project=project)
        revisions = revisions or {}
        _require(set(revisions) <= set(repos), "invalid_request", "revision given for a repository not requested")
        worker = dict(worker or {})
        worker.setdefault("account", self.account)
        worker.setdefault("host", socket.gethostname())
        request = {"project": project, "repositories": sorted(repos), "revisions": revisions, "branch": branch,
                   "worker": {k: worker.get(k) for k in ("account", "host", "harness", "model")},
                   "assignment_sha256": hashlib.sha256(assignment.encode()).hexdigest(),
                   "fork": _fork and {"session": _fork["session"], "checkpoints": _fork["checkpoints"]}}
        request_digest = digest(request)
        final = self.session_dir(session_id)
        with self.lock(f"session-{session_id}"):
            if final.exists():
                record = self.load(session_id)
                _require(record["request_digest"] == request_digest, "session_exists_conflict",
                         "a different workspace already exists for this session id", session_id=session_id)
                result = self._launch_result(record, reused=True)
                return result
            for stale in (self.root / "sessions").glob(f".staging-{session_id}-*"):
                self._remove_tree(stale, self.root / "sessions")
            staging = self.root / "sessions" / f".staging-{session_id}-{secrets.token_hex(4)}"
            try:
                for sub in ("", "repositories", "evidence", "artifacts"):
                    (staging / sub).mkdir(mode=0o700, parents=True, exist_ok=True)
                (staging / "assignment.md").write_text(assignment)
                os.chmod(staging / "assignment.md", 0o600)
                records = []
                for repo in repos:
                    cache = self.ensure_cache(repo)
                    sha, kind = self.resolve_revision(repo, cache, revisions.get(repo))
                    br = self._branch_for(session_id, branch, cache)
                    dest = staging / "repositories" / repo
                    self._clone(repo, cache, dest, sha, br)
                    entry = self._repo_record(repo, cache, final / "repositories" / repo, revisions.get(repo), sha,
                                              kind, br)
                    if _fork:
                        self._fetch_checkpoint(dest, repo, entry, _fork)
                    records.append(entry)
                self._fail_at("before_commit")
                primary = launch_directory_repo or repos[0]
                record = seal({
                    "kind": WORKSPACE_KIND, "schema_version": SCHEMA_VERSION, "session_id": session_id,
                    "project": project, "state": "provisioned", "request": request, "request_digest": request_digest,
                    "worker": worker, "repositories": records, "launch_repository": primary,
                    "created_at": iso(), "updated_at": iso(),
                    "state_history": [{"at": iso(), "from": None, "to": "provisioned", "note": "provisioned"}],
                    "fork_of": _fork and {"session": _fork["session"], "checkpoints": _fork["checkpoints"]},
                    "artifact_review": None, "recovery": None, "archives": [],
                    "isolation": "workspace-only: not operating-system isolation between sessions on one account",
                })
                write_private_json(staging / "workspace.json", record)
                os.rename(staging, final)  # atomic publication of a complete workspace
            except BaseException:
                self._remove_tree(staging, self.root / "sessions")  # only our own incomplete staging directory
                raise
            return self._launch_result(self.load(session_id), reused=False)

    # --------------------------------------------- orchestration bridge
    def _repo_for_request(self, requested, project=None):
        """Map the orchestration's repository identifier (policy name or ``slug``) to (project, repository)."""
        names = [n for n, spec in self.policy["repositories"].items()
                 if requested in (n, spec.get("slug"))]
        _require(len(names) == 1, "repository_not_authorized",
                 "the repository is not defined by the workspace policy", repository=requested)
        repo = names[0]
        projects = [n for n, p in self.policy["projects"].items() if repo in p["repositories"]
                    and (project is None or n == project)]
        _require(len(projects) == 1, "project_ambiguous" if projects else "repository_not_authorized",
                 "the repository must belong to exactly one policy project (or name the project in the request)",
                 repository=requested, projects=projects)
        return projects[0], repo

    def provision_task(self, request, *, observed_host_name=None, source_digest=None):
        """Provision an orchestration attempt's workspace and return a ``rootedops.workspace_receipt``.

        Takes the request produced by ``ai_worker_orchestration.workspace_request`` and returns the receipt shape
        ``validate_workspace_receipt`` checks, so this manager is a drop-in provisioner: the session gets an
        independent clone (never a linked worktree or a shared checkout) at the exact requested commit, on a new
        task branch, verified before any inference. Refuses what it cannot guarantee: scratch tasks, resuming an
        existing remote task branch (use the recovery import path), another account, an unverified runner host.
        """
        for key in ("task_id", "attempt_id", "dispatch_key", "owner_linux_account", "omnigent_host_name",
                    "request_digest"):
            _require(isinstance(request.get(key), str) and request[key], "request_invalid",
                     f"the workspace request lacks {key}")
        _require(not request.get("git_auth"), "git_auth_unsupported",
                 "this task uses the GitHub App broker; provision it with ai_issue_lifecycle.py provision. This "
                 "manager would clone with the account's own Git credentials")
        _require(request["owner_linux_account"] == self.account, "execution_identity_mismatch",
                 "the request targets another Linux account", expected=request["owner_linux_account"],
                 observed=self.account)
        _require(observed_host_name is not None, "host_identity_unverified",
                 "the runner's Omnigent host name could not be read; refusing to provision for an unknown runner")
        _require(observed_host_name == request["omnigent_host_name"], "host_identity_mismatch",
                 "this account's Omnigent runner is another host", expected=request["omnigent_host_name"],
                 observed=observed_host_name)
        _require(request.get("workspace_type", "repository") == "repository", "scratch_unsupported",
                 "this provisioner manages repository workspaces; scratch tasks use the legacy provisioner")
        _require(not request.get("existing_branch"), "checkpoint_resume_unsupported",
                 "resuming an existing task branch needs the recovery import path, not a fresh clone")
        _require(FULL_SHA.fullmatch(request.get("base_sha") or ""), "request_invalid",
                 "base_sha must be a full commit id")
        project, repo = self._repo_for_request(request.get("repository"), request.get("project"))
        branch, base = request["branch"], request["base_sha"]
        cache = self.ensure_cache(repo)
        authorization = {"read": "verified_fetch", "write": "not_required"}
        if request.get("write_access"):
            # Contacts receive-pack (where the host enforces write permission) and sends nothing.
            _require(git(cache, "cat-file", "-e", f"{base}^{{commit}}", check=False).returncode == 0,
                     "revision_not_found", "the base commit is not in the authorized remote", revision=base)
            dry = git(cache, "push", "--dry-run", "--porcelain", "origin", f"{base}:refs/heads/{branch}",
                      check=False)
            _require(dry.returncode == 0, "repository_write_unauthorized",
                     "this account cannot push to the task branch on the authorized remote",
                     stderr=_scrub(dry.stderr.decode(errors="replace"))[-300:])
            authorization["write"] = "verified_push_dry_run"
        digest8 = hashlib.sha256(request["attempt_id"].encode()).hexdigest()[:10]
        session_id = request["attempt_id"] if NAME.fullmatch(request["attempt_id"]) \
            and len(request["attempt_id"]) <= 52 else f"attempt-{digest8}"
        launch = self.provision(
            session_id, project, revisions={repo: base}, repositories=[repo], branch=branch,
            worker={"account": self.account, "host": observed_host_name},
            assignment=f"task {request['task_id']} attempt {request['attempt_id']}\n")
        _require(launch["launch_permitted"], "workspace_unverified",
                 "the provisioned workspace failed verification", verification=launch["verification"])
        path = os.path.realpath(launch["launch_directory"])
        head = gtext(path, "rev-parse", "HEAD")
        dirty = [line for line in gtext(path, "status", "--porcelain=v1", "--untracked-files=all").splitlines() if line]
        untracked = sum(1 for line in dirty if line.startswith("??"))
        stash = len([x for x in gtext(path, "stash", "list").splitlines() if x])
        ahead = int(gtext(path, "rev-list", "--count", f"{base}..HEAD") or 0)
        receipt = {
            "schema_version": SCHEMA_VERSION, "kind": "rootedops.workspace_receipt",
            "workspace_type": "repository", "request_digest": request["request_digest"],
            "task_id": request["task_id"], "attempt_id": request["attempt_id"],
            "dispatch_key": request["dispatch_key"], "linux_account": self.account,
            "omnigent_host_name": observed_host_name, "repository": request["repository"], "branch": branch,
            "base_rev": base, "head_rev": head, "start_verified": head == base,
            "workspace_id": "ws-" + hashlib.sha256(f"{self.account}:{path}".encode()).hexdigest()[:16],
            "path": path, "session_workspace": launch["workspace"], "workspace_manager": "session-workspace",
            "session_id": session_id, "independent_clone": True,
            "worktree_status": "already_exists" if launch["reused"] else "created",
            "dirty_count": len(dirty) - untracked, "untracked_count": untracked, "stash_count": stash,
            "unpublished_commits": ahead, "authorization": authorization,
            "provisioned_at": iso(),
            "provisioner": {"name": "ai_session_workspace",
                            "revision": source_digest or "sha256:" + hashlib.sha256(
                                Path(__file__).read_bytes()).hexdigest()},
            "permission_contract": {"mode": "supervised_approval", "unattended_execution_authorized": False},
        }
        return receipt

    def _fetch_checkpoint(self, dest, repo, entry, fork):
        src = fork["source_repo_paths"][repo]
        sha = fork["checkpoints"][repo]
        git(dest, "fetch", "--quiet", str(src), sha)
        _require(git(dest, "merge-base", "--is-ancestor", entry["start_revision"], sha, check=False).returncode == 0,
                 "checkpoint_not_descendant", "the checkpoint does not descend from the source start revision",
                 repository=repo)
        git(dest, "checkout", "--quiet", "-B", entry["branch"], sha)
        entry["checkpoint_revision"] = sha

    def _remove_tree(self, path, parent):
        path = Path(path)
        if not path.exists() and not path.is_symlink():
            return
        _require(path.parent == Path(parent) and not path.is_symlink(), "unsafe_removal",
                 "refusing to remove a path outside its managed parent", path=str(path))
        for base, dirs, files in os.walk(path):
            os.chmod(base, 0o700)
        shutil.rmtree(path)

    def _launch_result(self, record, reused):
        launch = self.launch_directory(record)
        check = self.verify(record["session_id"], cwd=launch)
        return {"session_id": record["session_id"], "state": record["state"], "reused": reused,
                "workspace": str(self.session_dir(record["session_id"])), "launch_directory": launch,
                "repositories": [{k: r[k] for k in ("name", "path", "branch", "start_revision")}
                                 for r in record["repositories"]],
                "verification": check, "launch_permitted": check["ok"],
                "omnigent": {"workspace": launch, "git": None,
                             "note": "bind this directory directly (no upstream worktree option); then run "
                                     "verify --session-json/--pid against the live session before the first prompt"}}

    def launch_directory(self, record):
        repo = next(r for r in record["repositories"] if r["name"] == record["launch_repository"])
        return repo["path"]

    # ---------------------------------------------------------- verify
    def verify(self, session_id, *, cwd=None, pid=None, session_json=None):
        record = self.load(session_id)
        sdir = self.session_dir(session_id)
        problems = []

        def bad(code, detail, **facts):
            problems.append({"code": code, "detail": detail, **facts})

        if sdir.stat().st_uid != self.uid:
            bad("owner_mismatch", "the workspace belongs to another account")
        caches = os.path.realpath(self.root / "repositories")
        forbidden = self.forbidden_paths()
        for repo in record["repositories"]:
            path = Path(repo["path"])
            expect = os.path.realpath(sdir / "repositories" / repo["name"])
            if not path.is_dir() or os.path.realpath(path) != expect:
                bad("repository_missing", "repository directory missing or relocated", repository=repo["name"])
                continue
            if not (path / ".git").is_dir() or (path / ".git").is_symlink():
                bad("not_independent", ".git is not a real directory", repository=repo["name"])
                continue
            if (path / ".git" / "objects" / "info" / "alternates").exists():
                bad("shared_objects", "repository uses alternates", repository=repo["name"])
            top = git(path, "rev-parse", "--show-toplevel", check=False)
            if top.returncode or os.path.realpath(top.stdout.decode().strip()) != expect:
                bad("not_repository_root", "directory is not a Git root", repository=repo["name"])
                continue
            if any(_within(expect, f) or _within(f, expect) for f in forbidden + [caches]):
                bad("shared_location", "workspace overlaps a shared checkout or cache", repository=repo["name"])
            head = git(path, "rev-parse", "--verify", "-q", "HEAD", check=False)
            if head.returncode or git(path, "merge-base", "--is-ancestor", repo["start_revision"],
                                      head.stdout.decode().strip(), check=False).returncode:
                bad("start_revision_lost", "HEAD no longer descends from the recorded start revision",
                    repository=repo["name"])
            origin = gtext(path, "config", "--get", "remote.origin.url", check=False)
            spec = self.policy["repositories"].get(repo["name"])
            if spec and origin != spec["url"]:
                bad("remote_changed", "origin differs from the authorized remote", repository=repo["name"])
        actual = None
        if session_json:
            try:
                data = json.loads(Path(session_json).read_text())
                actual = data.get("workspace") or (data.get("session") or {}).get("workspace")
            except (OSError, ValueError):
                bad("session_json_unreadable", "cannot read the Omnigent session JSON")
            else:
                if not actual:
                    bad("session_workspace_missing", "the session record has no workspace field")
        if pid is not None:
            try:
                actual = os.readlink(f"/proc/{int(pid)}/cwd")
            except (OSError, ValueError):
                bad("cwd_unverifiable", "cannot read the process working directory", pid=pid)
        actual = cwd or actual
        if actual is None:
            bad("cwd_not_supplied", "no working directory was supplied to verify")
        else:
            if not os.path.isdir(actual):
                bad("cwd_missing", "the reported working directory does not exist", cwd=actual)
            elif any(_within(actual, f) for f in forbidden):
                bad("shared_project_checkout", "the worker is running in a shared project checkout", cwd=actual)
            elif _within(actual, caches):
                bad("repository_cache", "the worker is running in a repository cache", cwd=actual)
            elif not _within(actual, sdir):
                bad("cwd_outside_workspace", "the working directory is outside the provisioned workspace",
                    cwd=actual, workspace=str(sdir))
        return {"ok": not problems, "problems": problems, "session_id": session_id, "checked_cwd": actual}

    # --------------------------------------------------------- add-repo
    def add_repository(self, session_id, repo, revision=None):
        with self.lock(f"session-{session_id}"):
            record = self.load(session_id)
            proj = self.policy["projects"].get(record["project"])
            _require(proj and repo in proj["repositories"], "repository_not_authorized",
                     "the repository is not authorized for this project", repository=repo)
            _require(record["state"] in ("provisioned", "active", "interrupted"), "invalid_state",
                     "repositories can be added only to a live session", state=record["state"])
            existing = next((r for r in record["repositories"] if r["name"] == repo), None)
            if existing:
                _require(revision in (None, existing["requested_revision"], existing["start_revision"]),
                         "repository_exists_conflict", "already checked out at a different revision",
                         repository=repo)
                return {"added": False, "repository": existing["name"], "path": existing["path"]}
            cache = self.ensure_cache(repo)
            sha, kind = self.resolve_revision(repo, cache, revision)
            br = self._branch_for(session_id, None, cache)
            sdir = self.session_dir(session_id)
            final = sdir / "repositories" / repo
            _require(not final.exists(), "path_conflict", "an unmanaged directory occupies that path", path=str(final))
            staging = sdir / "repositories" / f".staging-{repo}-{secrets.token_hex(4)}"
            try:
                self._clone(repo, cache, staging, sha, br)
                os.rename(staging, final)
            except BaseException:
                self._remove_tree(staging, sdir / "repositories")
                raise
            entry = self._repo_record(repo, cache, final, revision, sha, kind, br)
            record["repositories"].append(entry)
            record["state_history"].append({"at": iso(), "from": record["state"], "to": record["state"],
                                            "note": f"added repository {repo}@{sha}"})
            self._save(sdir, record)
            return {"added": True, "repository": repo, "path": str(final), "start_revision": sha, "branch": br}

    # ----------------------------------------------- resume / fork / state
    def set_state(self, session_id, state, note="operator"):
        _require(state in STATES, "invalid_state", f"state must be one of {STATES}")
        with self.lock(f"session-{session_id}"):
            record = self.load(session_id)
            self._transition(record, state, note)
            self._save(self.session_dir(session_id), record)
            return {"session_id": session_id, "state": state}

    def resume(self, session_id, note="resume"):
        with self.lock(f"session-{session_id}"):
            record = self.load(session_id)
            _require(record["state"] != "archived", "session_archived", "restore the archive before resuming")
            check = self.verify(session_id, cwd=self.launch_directory(record))
            _require(check["ok"], "resume_verification_failed", "the existing workspace failed verification",
                     problems=check["problems"])
            if record["state"] != "active":
                self._transition(record, "active", note)
                self._save(self.session_dir(session_id), record)
            return self._launch_result(record, reused=True)

    def fork(self, source_id, new_id, checkpoints, *, worker=None):
        _require(checkpoints, "checkpoint_required", "a fork needs an explicit checkpoint commit per repository")
        record = self.load(source_id)
        names = {r["name"] for r in record["repositories"]}
        _require(set(checkpoints) == names, "checkpoint_required",
                 "give exactly one explicit checkpoint for every repository of the source",
                 expected=sorted(names))
        paths = {}
        for repo in record["repositories"]:
            sha = checkpoints[repo["name"]]
            _require(FULL_SHA.fullmatch(sha), "checkpoint_invalid", "checkpoints must be full 40-character commits")
            src = Path(repo["path"])
            _require(git(src, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0,
                     "checkpoint_unknown", "the checkpoint is not in the source repository", repository=repo["name"])
            paths[repo["name"]] = src
        revs = {r["name"]: r["start_revision"] for r in record["repositories"]}
        return self.provision(new_id, record["project"], revisions=revs, repositories=sorted(names), worker=worker,
                              assignment=(self.session_dir(source_id) / "assignment.md").read_text(),
                              launch_directory_repo=record["launch_repository"],
                              _fork={"session": source_id, "checkpoints": checkpoints, "source_repo_paths": paths})

    # ------------------------------------------------------- inventory
    def repo_state(self, repo, *, verify_remote=False):
        path = Path(repo["path"])
        out = {"name": repo["name"], "path": str(path), "start_revision": repo["start_revision"],
               "branch_recorded": repo["branch"]}
        if not (path / ".git").exists():
            out.update(status="missing")
            return out
        if verify_remote:
            if git(path, "fetch", "--quiet", "origin", check=False, timeout=FETCH_TIMEOUT).returncode:
                out["remote_check"] = "failed"
        entries = rec._status_entries(str(path))
        head = gtext(path, "rev-parse", "HEAD", check=False)
        unpublished = int(gtext(path, "rev-list", "--count", "HEAD", "--not", "--remotes=origin", check=False) or 0)
        stashes = len([x for x in gtext(path, "stash", "list", check=False).splitlines() if x])
        tracked = sorted({n for x, y, n in entries if x != "?"})
        untracked = sorted({n for x, y, n in entries if x == "?"})
        out.update(status="ok", head=head, branch=gtext(path, "symbolic-ref", "-q", "--short", "HEAD", check=False),
                   commits_since_start=int(gtext(path, "rev-list", "--count", f"{repo['start_revision']}..HEAD",
                                                 check=False) or 0),
                   tracked_changes=len(tracked), untracked_files=len(untracked), stashes=stashes,
                   unpublished_commits=unpublished, dirty=bool(tracked or untracked),
                   tracked=tracked, untracked=untracked)
        out["publication"] = ("unpublished_commits" if unpublished else "dirty" if tracked or untracked
                              else "no_changes" if head == repo["start_revision"] else "published")
        return out

    def last_activity(self, sdir):
        newest = 0.0
        for base, dirs, files in os.walk(sdir):
            dirs[:] = [d for d in dirs if d not in ("objects", "node_modules")]
            for name in files:
                with contextlib.suppress(OSError):
                    newest = max(newest, os.lstat(os.path.join(base, name)).st_mtime)
        return iso(dt.datetime.fromtimestamp(newest, dt.timezone.utc)) if newest else None

    def session_summary(self, session_id, *, verify_remote=False):
        record = self.load(session_id)
        sdir = self.session_dir(session_id)
        repos = [self.repo_state(r, verify_remote=verify_remote) for r in record["repositories"]]
        archives = self.list_archives(session_id)
        return {"session_id": session_id, "project": record["project"], "state": record["state"],
                "worker": record["worker"], "created_at": record["created_at"], "last_activity": self.last_activity(sdir),
                "repositories": [{k: v for k, v in r.items() if k not in ("tracked", "untracked")} for r in repos],
                "dirty": any(r.get("dirty") for r in repos),
                "publication": _worst_publication(repos), "recovery": (record.get("recovery") or {}).get("status"),
                "archives": [{"file": a["file"], "verified": a["verified"]} for a in archives],
                "disk_bytes": disk_usage(sdir), "fork_of": record.get("fork_of") and record["fork_of"]["session"]}

    def inventory(self, *, verify_remote=False):
        sessions, problems = [], []
        for entry in sorted((self.root / "sessions").iterdir()):
            if entry.name.startswith(".staging-"):
                problems.append({"code": "interrupted_provisioning", "path": str(entry),
                                 "detail": "incomplete staging directory; rerun provision to clean it"})
            elif entry.is_dir():
                try:
                    sessions.append(self.session_summary(entry.name, verify_remote=verify_remote))
                except SessionWorkspaceError as exc:
                    problems.append({"code": exc.code, "path": str(entry), "detail": exc.detail})
        caches = [p.name for p in sorted((self.root / "repositories").glob("*.git"))]
        return {"root": str(self.root), "account": self.account, "host": socket.gethostname(),
                "observed_at": iso(), "sessions": sessions, "caches": caches, "problems": problems}

    # ------------------------------------------------------- evidence
    def evidence(self, session_id):
        record = self.load(session_id)
        sdir = self.session_dir(session_id)
        repos = []
        for r in record["repositories"]:
            st = self.repo_state(r)
            path = r["path"]
            changed = gtext(path, "diff", "--name-status", r["start_revision"], check=False).splitlines()
            commits = gtext(path, "log", "--format=%H %s", f"{r['start_revision']}..HEAD", "-n", "200",
                            check=False).splitlines()
            repos.append({"name": r["name"], "path": path, "branch": st.get("branch"),
                          "starting_revision": r["start_revision"], "current_revision": st.get("head"),
                          "commits": commits, "changed_files": changed, "untracked_files": st.get("untracked", []),
                          "git_status_counts": {"tracked": st.get("tracked_changes"),
                                                "untracked": st.get("untracked_files"), "stashes": st.get("stashes")},
                          "unpublished_commits": st.get("unpublished_commits"), "publication": st.get("publication")})
        tests = []
        for p in sorted((sdir / "evidence").rglob("*")):
            if p.is_file() and not p.name.startswith("completion-"):
                tests.append({"file": str(p.relative_to(sdir)), "sha256": file_sha256(p), "bytes": p.stat().st_size})
        report = {"kind": "rootedops.completion_evidence", "schema_version": SCHEMA_VERSION, "session_id": session_id,
                  "collected_at": iso(), "collected_by": "workspace-manager (independent of the worker narrative)",
                  "workspace": str(sdir), "worker": record["worker"], "state": record["state"],
                  "repositories": repos, "test_and_check_files": tests}
        name = f"completion-{now().strftime('%Y%m%dT%H%M%SZ')}.json"
        write_private_json(sdir / "evidence" / name, seal(report))
        report["file"] = f"evidence/{name}"
        return report

    def run_check(self, session_id, repo, argv, timeout=600):
        record = self.load(session_id)
        r = next((x for x in record["repositories"] if x["name"] == repo), None)
        _require(r, "repository_unknown", "no such repository in the session", repository=repo)
        started = time.monotonic()
        try:
            proc = subprocess.run(argv, cwd=r["path"], capture_output=True, timeout=timeout, check=False)
            code, out, err = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            code, out, err = None, exc.stdout or b"", exc.stderr or b""
        line = {"at": iso(), "repository": repo, "argv": argv, "exit_code": code,
                "seconds": round(time.monotonic() - started, 2),
                "stdout_sha256": hashlib.sha256(out).hexdigest(), "stderr_sha256": hashlib.sha256(err).hexdigest(),
                "stdout_tail": _scrub(out.decode("utf-8", "replace")[-1000:]),
                "stderr_tail": _scrub(err.decode("utf-8", "replace")[-1000:])}
        log = self.session_dir(session_id) / "evidence" / "checks.jsonl"
        fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(json.dumps(line, sort_keys=True) + "\n")
        return line

    # ---------------------------------------------- artifacts / digest
    def _artifact_listing(self, sdir):
        out = []
        for p in sorted((sdir / "artifacts").rglob("*")):
            if p.is_file() and not p.is_symlink():
                out.append([str(p.relative_to(sdir)), file_sha256(p)])
        return out

    def review_artifacts(self, session_id, note):
        with self.lock(f"session-{session_id}"):
            record = self.load(session_id)
            sdir = self.session_dir(session_id)
            listing = self._artifact_listing(sdir)
            record["artifact_review"] = {"at": iso(), "reviewer": self.account, "note": note,
                                         "listing_digest": digest(listing), "files": len(listing)}
            self._save(sdir, record)
            return record["artifact_review"]

    def state_digest(self, session_id):
        record = self.load(session_id)
        sdir = self.session_dir(session_id)
        parts = []
        for r in record["repositories"]:
            inv = rec.inventory_workspace(r["path"], base_sha=r["start_revision"], process_refs=[])
            parts.append([r["name"], inv.get("state_digest"), inv.get("head_rev")])
        return digest([parts, self._artifact_listing(sdir)])

    def process_refs(self, sdir):
        return rec.cleanup.collect_process_references([str(sdir)], self.uid).get(os.path.realpath(sdir), [])

    # ---------------------------------------------------------- archive
    def list_archives(self, session_id):
        adir = self.root / "archive" / session_id
        out = []
        for m in sorted(adir.glob("*.manifest.json")) if adir.is_dir() else []:
            try:
                man = json.loads(m.read_text())
                tar = adir / man["archive_file"]
                out.append({"file": man["archive_file"], "state_digest": man.get("state_digest"),
                            "created_at": man.get("created_at"),
                            "verified": tar.is_file() and file_sha256(tar) == man.get("archive_sha256")})
            except (OSError, ValueError, KeyError):
                out.append({"file": m.name, "verified": False})
        return out

    def archive(self, session_id, note="operator"):
        with self.lock(f"session-{session_id}"):
            record = self.load(session_id)
            sdir = self.session_dir(session_id)
            _require(record["state"] not in ("active", "archived"), "invalid_state",
                     "archive a session only after it stops; state must not be active or already archived",
                     state=record["state"])
            refs = self.process_refs(sdir)
            _require(not refs, "workspace_in_use", "processes still reference the workspace", pids=refs)
            sdig = self.state_digest(session_id)
            adir = self.root / "archive" / session_id
            adir.mkdir(mode=0o700, exist_ok=True)
            stamp = now().strftime("%Y%m%dT%H%M%SZ")
            tar_name = f"{session_id}-{stamp}.tar"
            tar_path = adir / tar_name
            entries = []
            with tarfile.open(tar_path, "w", format=tarfile.PAX_FORMAT) as tf:
                tf.add(sdir, arcname=session_id, recursive=False)
                for base, dirs, files in os.walk(sdir):
                    dirs.sort()
                    for name in sorted(dirs) + sorted(files):
                        full = os.path.join(base, name)
                        arc = os.path.join(session_id, os.path.relpath(full, sdir))
                        tf.add(full, arcname=arc, recursive=False)
                        st = os.lstat(full)
                        entry = {"path": arc, "mode": oct(st.st_mode & 0o7777)}
                        if stat.S_ISREG(st.st_mode):
                            entry.update(size=st.st_size, sha256=file_sha256(full))
                        entries.append(entry)
            os.chmod(tar_path, 0o600)
            if self.state_digest(session_id) != sdig:
                tar_path.unlink()
                raise SessionWorkspaceError("workspace_changed_during_archive", "state changed; nothing archived")
            manifest = seal({"kind": ARCHIVE_KIND, "schema_version": SCHEMA_VERSION, "session_id": session_id,
                             "created_at": iso(), "archive_file": tar_name, "archive_sha256": file_sha256(tar_path),
                             "state_digest": sdig, "workspace_state": record["state"], "entries": entries,
                             "note": note})
            write_private_json(adir / f"{tar_name[:-4]}.manifest.json", manifest)
            self._transition(record, "archived", f"archived to {tar_name}")
            record["archives"].append({"file": tar_name, "state_digest": sdig, "at": iso()})
            self._save(sdir, record)
            return {"session_id": session_id, "archive": str(tar_path), "manifest_entries": len(entries),
                    "archive_sha256": manifest["archive_sha256"], "state_digest": sdig, "state": "archived"}

    def verify_archive(self, session_id, tar_name):
        adir = self.root / "archive" / check_name(session_id, "session_id")
        base = tar_name[:-4] if tar_name.endswith(".tar") else tar_name
        man = check_seal(json.loads((adir / f"{base}.manifest.json").read_text()), "archive manifest")
        tar_path = adir / man["archive_file"]
        _require(file_sha256(tar_path) == man["archive_sha256"], "archive_corrupt", "archive checksum mismatch")
        expected = {e["path"]: e for e in man["entries"]}
        seen = set()
        with tarfile.open(tar_path) as tf:
            for member in tf:
                _check_member(member, session_id)
                if member.isfile():
                    h = hashlib.sha256()
                    h.update(tf.extractfile(member).read())
                    want = expected.get(member.name)
                    _require(want and want.get("sha256") == h.hexdigest(), "archive_corrupt",
                             "member content differs from the manifest", member=member.name)
                    seen.add(member.name)
        missing = {p for p, e in expected.items() if "sha256" in e} - seen
        _require(not missing, "archive_incomplete", "manifest files missing from the archive",
                 missing=sorted(missing)[:5])
        return man

    def restore(self, session_id, tar_name):
        man = self.verify_archive(session_id, tar_name)
        final = self.session_dir(session_id)
        with self.lock(f"session-{session_id}"):
            _require(not final.exists(), "restore_target_exists",
                     "a workspace with this session id exists; it is never overwritten")
            staging = self.root / "sessions" / f".staging-restore-{session_id}-{secrets.token_hex(4)}"
            staging.mkdir(mode=0o700)
            try:
                with tarfile.open(self.root / "archive" / session_id / man["archive_file"]) as tf:
                    for member in tf:
                        _check_member(member, session_id)
                    tf.extractall(staging, filter=_keep_mode_filter)
                extracted = staging / session_id
                record = check_seal(json.loads((extracted / "workspace.json").read_text()), "workspace.json")
                record["state_history"].append({"at": iso(), "from": "archived", "to": "interrupted",
                                                "note": f"restored from {man['archive_file']}"})
                record["state"] = "interrupted"
                self._save(extracted, record)
                os.rename(extracted, final)
            finally:
                self._remove_tree(staging, self.root / "sessions")
            return {"session_id": session_id, "state": "interrupted", "restored_from": man["archive_file"],
                    "state_digest_matches_archive": self.state_digest(session_id) == man["state_digest"]}

    # ----------------------------------------------------------- delete
    def delete_plan(self, session_id):
        record = self.load(session_id)
        sdir = self.session_dir(session_id)
        hard, blockers = [], []
        if record["state"] in ("active", "recovering"):
            hard.append({"code": f"state_{record['state']}", "detail": "stop or finish the session first"})
        refs = self.process_refs(sdir)
        if refs:
            hard.append({"code": "workspace_in_use", "detail": "processes reference the workspace", "pids": refs})
        for r in record["repositories"]:
            st = self.repo_state(r)
            if st.get("status") != "ok":
                blockers.append({"code": "repository_unreadable", "repository": r["name"]})
                continue
            if st["tracked_changes"]:
                blockers.append({"code": "uncommitted_changes", "repository": r["name"], "count": st["tracked_changes"]})
            if st["untracked_files"]:
                blockers.append({"code": "untracked_files", "repository": r["name"], "count": st["untracked_files"]})
            if st["unpublished_commits"]:
                blockers.append({"code": "unpublished_commits", "repository": r["name"],
                                 "count": st["unpublished_commits"]})
            if st["stashes"]:
                blockers.append({"code": "stashes", "repository": r["name"], "count": st["stashes"]})
        listing = self._artifact_listing(sdir)
        review = record.get("artifact_review")
        if listing and not (review and review["listing_digest"] == digest(listing)):
            blockers.append({"code": "unreviewed_artifacts", "count": len(listing)})
        sdig = self.state_digest(session_id) if not hard else None
        waived = False
        if blockers and sdig:
            waived = any(a["verified"] and a["state_digest"] == sdig for a in self.list_archives(session_id))
        token = f"delete:{session_id}:{digest([blockers, sdig])[:16]}"
        return {"session_id": session_id, "hard_blockers": hard, "data_loss_blockers": blockers,
                "waived_by_verified_archive": waived, "authorization_token": token if blockers and not waived else None,
                "state_digest": sdig}

    def delete(self, session_id, *, apply=False, authorization=None):
        with self.lock(f"session-{session_id}"):
            plan = self.delete_plan(session_id)
            plan["applied"] = False
            if plan["hard_blockers"]:
                if apply:
                    raise SessionWorkspaceError("delete_blocked", "the session cannot be deleted now",
                                                blockers=plan["hard_blockers"])
                return plan
            if plan["data_loss_blockers"] and not plan["waived_by_verified_archive"]:
                if not (apply and authorization == plan["authorization_token"]):
                    plan["detail"] = ("unpublished or unreviewed material remains; archive it, or pass --apply "
                                      "with --authorize-data-loss set to authorization_token")
                    if apply:
                        raise SessionWorkspaceError("delete_not_authorized", plan["detail"], plan=plan)
                    return plan
            if not apply:
                return plan
            sdir = self.session_dir(session_id)
            stone = self.root / "archive" / "tombstones"
            stone.mkdir(mode=0o700, exist_ok=True)
            write_private_json(stone / f"{session_id}-{now().strftime('%Y%m%dT%H%M%SZ')}.json",
                               {"session_id": session_id, "deleted_at": iso(), "plan": plan,
                                "caches_untouched": True})
            self._remove_tree(sdir, self.root / "sessions")  # session directory only; never repositories/
            plan["applied"] = True
            return plan

    # --------------------------------------------------------- recovery
    def recover_export(self, session_id, output, *, include_untracked=None, include_artifacts=(),
                       attest_quiescent=None, settle_seconds=1.0):
        include_untracked = include_untracked or {}
        out = Path(output)
        record = self.load(session_id)
        sdir = self.session_dir(session_id)
        _require(not out.exists(), "output_exists", "the export directory already exists; it is never overwritten")
        with self.lock(f"session-{session_id}"):
            refs = self.process_refs(sdir)
            if record["state"] == "active" or refs:
                _require(attest_quiescent, "worker_possibly_active",
                         "the worker may still be modifying the workspace; stop it, or pass --attest-quiescent "
                         "REASON to export a consistent snapshot verified by two matching inventories",
                         state=record["state"], pids=refs)
            first = self.state_digest(session_id)
            time.sleep(settle_seconds if attest_quiescent else 0)
            _require(self.state_digest(session_id) == first, "workspace_changing",
                     "two inventories disagree; the workspace is still being modified")
            if record["state"] == "active":
                self._transition(record, "interrupted", "interruption recorded by recovery export")
            if record["state"] != "recovering":
                self._transition(record, "recovering", "recovery export")
            out.mkdir(mode=0o700, parents=True)
            files, repos, excluded = [], [], []
            for r in record["repositories"]:
                path = r["path"]
                inv = rec.inventory_workspace(path, base_sha=r["start_revision"], process_refs=[])
                _require(inv["status"] == "ok", "inventory_failed", "cannot inventory repository", repository=r["name"])
                _require(not inv["in_progress_operations"], "git_operation_in_progress",
                         "finish or abort the unfinished Git operation first", repository=r["name"])
                rdir = out / "repositories" / r["name"]
                rdir.mkdir(parents=True, mode=0o700)
                head = inv["head_rev"]
                ahead = inv["commits_ahead_of_base"] or 0
                if ahead:
                    git(path, "bundle", "create", str(rdir / "commits.bundle"), f"{r['start_revision']}..HEAD",
                        "HEAD")
                staged = git(path, "diff", "--cached", "--binary").stdout
                unstaged = git(path, "diff", "--binary").stdout
                combined = git(path, "diff", "--binary", "HEAD").stdout
                (rdir / "staged.patch").write_bytes(staged)
                (rdir / "unstaged.patch").write_bytes(unstaged)
                chosen, left = [], []
                sensitive = {s["path"] for s in inv["sensitive_paths"]}
                for rel in inv["untracked"]:
                    if rel in include_untracked.get(r["name"], ()):
                        _require(rel not in sensitive and not _forbidden(rel), "sensitive_file_refused",
                                 "a selected untracked file looks sensitive and is never exported",
                                 repository=r["name"], path=rel)
                        src = Path(path) / rel
                        _require(src.is_file() and not src.is_symlink() and src.stat().st_size <= MAX_EXPORT_FILE,
                                 "untracked_unsuitable", "selected file is not a regular file within size limit",
                                 path=rel)
                        dst = rdir / "untracked" / rel
                        dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                        shutil.copyfile(src, dst)
                        os.chmod(dst, 0o600)
                        chosen.append({"path": rel, "sha256": file_sha256(dst), "mode": oct(src.stat().st_mode & 0o777)})
                    else:
                        left.append({"path": rel, "sensitive": rel in sensitive or _forbidden(rel)})
                excluded.extend({"repository": r["name"], **s} for s in inv["sensitive_paths"])
                repos.append({"name": r["name"], "url": r["url"], "branch": inv["branch"], "branch_planned": r["branch"],
                              "start_revision": r["start_revision"], "head_revision": head, "commits_ahead": ahead,
                              "has_bundle": bool(ahead), "staged_patch_sha256": hashlib.sha256(staged).hexdigest(),
                              "unstaged_patch_sha256": hashlib.sha256(unstaged).hexdigest(),
                              "combined_diff_sha256": hashlib.sha256(combined).hexdigest(),
                              "untracked_exported": chosen, "untracked_left_in_source": left,
                              "stash_count": inv["stash_count"]})
            extra = []
            for rel in ("assignment.md",):
                shutil.copyfile(sdir / rel, out / rel)
                extra.append(rel)
            (out / "evidence").mkdir(mode=0o700)
            skipped = []
            for p in sorted((sdir / "evidence").rglob("*")):
                rel = p.relative_to(sdir)
                if p.is_file() and not p.is_symlink() and not _forbidden(p.name) and p.stat().st_size <= MAX_EXPORT_FILE \
                        and not rec.SENSITIVE_CONTENT.search(p.read_text("utf-8", "replace")):
                    dst = out / rel
                    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    shutil.copyfile(p, dst)
                    extra.append(str(rel))
                elif p.is_file():
                    skipped.append(str(rel))
            (out / "artifacts").mkdir(mode=0o700)
            for rel in include_artifacts:
                p = (sdir / "artifacts" / rel)
                _require(p.is_file() and not p.is_symlink() and _within(p, sdir / "artifacts") and not _forbidden(p.name)
                         and not rec.SENSITIVE_CONTENT.search(p.read_text("utf-8", "replace")),
                         "artifact_refused", "selected artifact is missing, unsafe or sensitive", path=rel)
                dst = out / "artifacts" / rel
                dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copyfile(p, dst)
                extra.append(f"artifacts/{rel}")
            for p in out.rglob("*"):
                if p.is_file():
                    os.chmod(p, 0o600)
                    files.append({"path": str(p.relative_to(out)), "sha256": file_sha256(p)})
            manifest = seal({"kind": EXPORT_KIND, "schema_version": SCHEMA_VERSION, "source_session": session_id,
                             "source_account": self.account, "source_host": socket.gethostname(),
                             "project": record["project"], "worker": record["worker"], "exported_at": iso(),
                             "quiescence": {"state": record["state"], "process_refs": refs,
                                            "attestation": attest_quiescent, "state_digest": first},
                             "repositories": repos, "sensitive_paths_excluded": excluded,
                             "evidence_files_skipped": skipped, "files": sorted(files, key=lambda f: f["path"]),
                             "credentials_transferred": False,
                             "stash_warning": any(x["stash_count"] for x in repos)})
            write_private_json(out / "manifest.json", manifest)
            record["recovery"] = {"status": "exported", "export_digest": manifest["digest"], "at": iso(),
                                  "output": str(out)}
            self._save(sdir, record)
            return {"export": str(out), "manifest_digest": manifest["digest"], "repositories": [
                {k: x[k] for k in ("name", "head_revision", "commits_ahead", "untracked_left_in_source")} for x in repos],
                    "sensitive_paths_excluded": excluded, "source_workspace_modified": False}

    def recover_import(self, export_dir, session_id, *, worker=None, branch=None):
        exp = Path(export_dir)
        st = exp.stat()
        _require(st.st_uid == self.uid and not st.st_mode & 0o022, "export_unsafe",
                 "the export directory must be owned by this account and not group/world-writable; "
                 "the operator transfers it, this tool never reads another account's files")
        man = check_seal(json.loads((exp / "manifest.json").read_text()), "export manifest")
        _require(man.get("kind") == EXPORT_KIND, "export_invalid", "not a recovery export")
        for f in man["files"]:
            p = exp / f["path"]
            _require(p.is_file() and not p.is_symlink() and file_sha256(p) == f["sha256"], "export_corrupt",
                     "file missing or altered", path=f["path"])
            _require(not _forbidden(p.name), "export_sensitive", "export contains a credential-like file",
                     path=f["path"])
        names = [r["name"] for r in man["repositories"]]
        branch = branch or f"{self.policy.get('branch_prefix', 'omnigent/')}{session_id}"
        revisions = {r["name"]: r["start_revision"] for r in man["repositories"]}
        _require(FULL_SHA.fullmatch(next(iter(revisions.values()))), "export_invalid", "bad start revision")
        if self.session_dir(session_id).exists():
            existing = self.load(session_id)
            if (existing.get("recovery") or {}).get("imported_digest") == man["digest"]:
                return {"session_id": session_id, "imported": False, "already_imported": True,
                        "workspace": str(self.session_dir(session_id)), "launch_directory": self.launch_directory(existing)}
        result = self.provision(session_id, man["project"], revisions=revisions, repositories=names, branch=branch,
                                worker=worker, assignment=(exp / "assignment.md").read_text() if (exp / "assignment.md").exists() else "",
                                launch_directory_repo=names[0])
        with self.lock(f"session-{session_id}"):
            record = self.load(session_id)
            if (record.get("recovery") or {}).get("imported_digest") == man["digest"]:
                return {**result, "imported": False, "already_imported": True}
            problems = []
            for r in man["repositories"]:
                path = Path(self.session_dir(session_id) / "repositories" / r["name"])
                git(path, "checkout", "--quiet", "-B", branch, r["start_revision"])
                if r["has_bundle"]:
                    bundle = exp / "repositories" / r["name"] / "commits.bundle"
                    git(path, "bundle", "verify", str(bundle))
                    git(path, "fetch", "--quiet", str(bundle), "HEAD:refs/rootedops/recovered")
                    tip = gtext(path, "rev-parse", "refs/rootedops/recovered")
                    _require(tip == r["head_revision"], "recovered_head_mismatch", "bundle tip differs from manifest",
                             repository=r["name"])
                    git(path, "merge", "--ff-only", "--quiet", tip)
                _require(gtext(path, "rev-parse", "HEAD") == r["head_revision"], "recovered_head_mismatch",
                         "HEAD differs from the exported head", repository=r["name"])
                for kind, flags in (("staged", ["--index"]), ("unstaged", [])):
                    patch = exp / "repositories" / r["name"] / f"{kind}.patch"
                    if patch.stat().st_size:
                        git(path, "apply", "--binary", *flags, str(patch))
                for u in r["untracked_exported"]:
                    dst = path / u["path"]
                    _require(_within(dst.parent, path) and not dst.exists(), "untracked_conflict",
                             "cannot place an exported file", path=u["path"])
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(exp / "repositories" / r["name"] / "untracked" / u["path"], dst)
                    os.chmod(dst, int(u["mode"], 8))
                    _require(file_sha256(dst) == u["sha256"], "untracked_mismatch", "hash differs", path=u["path"])
                combined = hashlib.sha256(git(path, "diff", "--binary", "HEAD").stdout).hexdigest()
                if combined != r["combined_diff_sha256"]:
                    problems.append({"code": "diff_mismatch", "repository": r["name"]})
            _require(not problems, "recovery_verification_failed", "recovered state differs from the export",
                     problems=problems)
            if (exp / "evidence").is_dir():
                shutil.copytree(exp / "evidence", self.session_dir(session_id) / "evidence" / "from-source",
                                dirs_exist_ok=True)
            if (exp / "artifacts").is_dir():
                shutil.copytree(exp / "artifacts", self.session_dir(session_id) / "artifacts" / "from-source",
                                dirs_exist_ok=True)
            record["recovery"] = {"status": "imported", "imported_digest": man["digest"], "at": iso(),
                                  "source_session": man["source_session"], "source_account": man["source_account"]}
            self._transition(record, "interrupted", f"recovered from {man['source_session']}")
            self._save(self.session_dir(session_id), record)
            return {**result, "imported": True, "verified_diff_digests": True,
                    "left_in_source": [{"repository": r["name"], "untracked": r["untracked_left_in_source"]}
                                       for r in man["repositories"]]}

    def recover_confirm(self, session_id, to_state="interrupted"):
        with self.lock(f"session-{session_id}"):
            record = self.load(session_id)
            _require(record["state"] == "recovering", "invalid_state", "session is not recovering")
            record["recovery"] = {**(record.get("recovery") or {}), "status": "verified_at_destination", "at": iso()}
            self._transition(record, to_state, "recovery verified by operator; original preserved")
            self._save(self.session_dir(session_id), record)
            return {"session_id": session_id, "state": to_state, "original_preserved": True}


def _forbidden(name):
    base = os.path.basename(name)
    return any(fnmatch.fnmatch(base, pat) for pat in FORBIDDEN_EXPORT_DIRS)


def _keep_mode_filter(member, dest):
    """The stdlib 'tar' filter (path/link safety, no setuid) but keeping the original permission bits."""
    safe = tarfile.tar_filter(member, dest)
    return safe.replace(mode=member.mode & 0o777, deep=False) if safe is not None else None


def _check_member(member, session_id):
    name = member.name
    _require(name == session_id or name.startswith(session_id + "/"), "archive_unsafe", "member outside session",
             member=name)
    _require(".." not in Path(name).parts and not os.path.isabs(name), "archive_unsafe", "path traversal", member=name)
    if member.issym() or member.islnk():
        target = member.linkname
        _require(not os.path.isabs(target) and ".." not in Path(target).parts, "archive_unsafe",
                 "link escapes the workspace", member=name)
    _require(member.isfile() or member.isdir() or member.issym() or member.islnk(), "archive_unsafe",
             "special file in archive", member=name)


def _worst_publication(repos):
    for status in ("unpublished_commits", "dirty", "published", "no_changes"):
        if any(r.get("publication") == status for r in repos):
            return status
    return "unknown"


def _account():
    import pwd
    return pwd.getpwuid(os.geteuid()).pw_name


# ---------------------------------------------------------------------- CLI

def build_parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--root", default=os.environ.get("ROOTEDOPS_SESSION_WORKSPACE_ROOT", "~/omnigent-workspaces"))
    p.add_argument("--policy", default=os.environ.get("ROOTEDOPS_SESSION_WORKSPACE_POLICY",
                                                       "~/.config/rootedops/session-workspaces.json"))
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, *args, **kw):
        sp = sub.add_parser(name, **kw)
        for a, k in args:
            sp.add_argument(*a, **k)
        return sp

    sid = (("--session-id",), {"required": True})
    add("provision", sid, (("--project",), {"required": True}), (("--repository",), {"action": "append"}),
        (("--revision",), {"action": "append", "default": [], "help": "REPO=REV (branch, tag or full commit)"}),
        (("--branch",), {}), (("--assignment",), {"help": "assignment markdown file"}),
        (("--worker-host",), {}), (("--harness",), {}), (("--model",), {}))
    add("provision-task", (("--request-json",), {"required": True}), (("--observed-host-name",), {}),
        (("--omnigent-config",), {}), (("--source-digest",), {}),
        help="provision for an orchestration attempt and print a rootedops.workspace_receipt")
    add("add-repo", (("--session-id",), {}), (("--repository",), {"required": True}), (("--revision",), {}),
        (("--cwd",), {"help": "infer the session from a path inside it"}))
    add("verify", sid, (("--cwd",), {}), (("--pid",), {"type": int}), (("--session-json",), {}))
    add("resume", sid)
    add("fork", (("--session-id",), {"required": True, "help": "source session"}), (("--new-session-id",), {"required": True}),
        (("--checkpoint",), {"action": "append", "default": [], "help": "REPO=FULL_SHA, one per repository"}))
    add("state", sid, (("--to",), {"required": True}), (("--note",), {"default": "operator"}))
    add("inventory", (("--verify-remote",), {"action": "store_true"}))
    add("evidence", sid)
    add("run-check", sid, (("--repository",), {"required": True}), (("--timeout",), {"type": int, "default": 600}),
        (("argv",), {"nargs": argparse.REMAINDER}))
    add("review-artifacts", sid, (("--note",), {"required": True}))
    add("archive", sid, (("--note",), {"default": "operator"}))
    add("verify-archive", sid, (("--archive",), {"required": True}))
    add("restore", sid, (("--archive",), {"required": True}))
    add("delete", sid, (("--apply",), {"action": "store_true"}), (("--authorize-data-loss",), {}))
    add("recover-export", sid, (("--output",), {"required": True}),
        (("--include-untracked",), {"action": "append", "default": [], "help": "REPO:PATH (reviewed)"}),
        (("--include-artifact",), {"action": "append", "default": []}), (("--attest-quiescent",), {}))
    add("recover-import", (("--export",), {"required": True}), (("--new-session-id",), {"required": True}),
        (("--branch",), {}), (("--worker-host",), {}), (("--harness",), {}), (("--model",), {}))
    add("recover-confirm", sid, (("--to",), {"default": "interrupted"}))
    return p


def _pairs(items, label):
    out = {}
    for item in items:
        key, sep, value = item.partition("=")
        _require(sep and key and value, "invalid_argument", f"{label} must be NAME=VALUE", value=item)
        out[key] = value
    return out


def session_from_cwd(manager, cwd):
    sessions = os.path.realpath(manager.root / "sessions")
    real = os.path.realpath(cwd)
    _require(real.startswith(sessions + "/"), "not_in_session", "the path is not inside a session workspace")
    return real[len(sessions) + 1:].split("/")[0]


def run(args, manager=None):
    manager = manager or Manager(Path(args.root).expanduser(), load_policy(Path(args.policy).expanduser()))
    c = args.cmd
    worker = {"host": getattr(args, "worker_host", None) or socket.gethostname(), "account": manager.account,
              "harness": getattr(args, "harness", None), "model": getattr(args, "model", None)}
    if c == "provision":
        assignment = Path(args.assignment).read_text() if args.assignment else ""
        return manager.provision(args.session_id, args.project, revisions=_pairs(args.revision, "--revision"),
                                 repositories=args.repository, branch=args.branch, worker=worker, assignment=assignment)
    if c == "provision-task":
        try:
            request = json.loads(args.request_json)
        except ValueError:
            raise SessionWorkspaceError("request_invalid", "--request-json is not valid JSON") from None
        _require(isinstance(request, dict), "request_invalid", "the request must be a JSON object")
        host = args.observed_host_name
        if host is None:
            cleanup = _load("ai_workspace_cleanup", "ai_workspace_cleanup.py")
            host = cleanup.read_omnigent_host_name(str(Path.home()), args.omnigent_config)
        return manager.provision_task(request, observed_host_name=host, source_digest=args.source_digest)
    if c == "add-repo":
        sid = args.session_id or session_from_cwd(manager, args.cwd or os.getcwd())
        return manager.add_repository(sid, args.repository, args.revision)
    if c == "verify":
        return manager.verify(args.session_id, cwd=args.cwd, pid=args.pid, session_json=args.session_json)
    if c == "resume":
        return manager.resume(args.session_id)
    if c == "fork":
        return manager.fork(args.session_id, args.new_session_id, _pairs(args.checkpoint, "--checkpoint"))
    if c == "state":
        return manager.set_state(args.session_id, args.to, args.note)
    if c == "inventory":
        return manager.inventory(verify_remote=args.verify_remote)
    if c == "evidence":
        return manager.evidence(args.session_id)
    if c == "run-check":
        argv = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
        _require(argv, "invalid_argument", "give the command after --")
        return manager.run_check(args.session_id, args.repository, argv, args.timeout)
    if c == "review-artifacts":
        return manager.review_artifacts(args.session_id, args.note)
    if c == "archive":
        return manager.archive(args.session_id, args.note)
    if c == "verify-archive":
        return {"verified": True, "manifest_digest": manager.verify_archive(args.session_id, args.archive)["digest"]}
    if c == "restore":
        return manager.restore(args.session_id, args.archive)
    if c == "delete":
        return manager.delete(args.session_id, apply=args.apply, authorization=args.authorize_data_loss)
    if c == "recover-export":
        inc = {}
        for item in args.include_untracked:
            repo, sep, rel = item.partition(":")
            _require(sep and repo and rel, "invalid_argument", "--include-untracked must be REPO:PATH")
            inc.setdefault(repo, set()).add(rel)
        return manager.recover_export(args.session_id, args.output, include_untracked=inc,
                                      include_artifacts=args.include_artifact, attest_quiescent=args.attest_quiescent)
    if c == "recover-import":
        return manager.recover_import(args.export, args.new_session_id, worker=worker, branch=args.branch)
    if c == "recover-confirm":
        return manager.recover_confirm(args.session_id, args.to)
    raise SessionWorkspaceError("unknown_command", c)


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        result = run(args)
    except SessionWorkspaceError as exc:
        print(json.dumps({"ok": False, "error": exc.code, "detail": exc.detail, **exc.facts}, indent=2, sort_keys=True))
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 1 if result.get("launch_permitted") is False else 0


if __name__ == "__main__":
    sys.exit(main())
