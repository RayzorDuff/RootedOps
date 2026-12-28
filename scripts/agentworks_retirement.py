#!/usr/bin/env python3
"""Evidence, preservation and reversible retirement of legacy workspaces (#344, #332). Linux and macOS.

``evidence``  read-only: what each directory holds and which of it exists nowhere else.
``preserve``  copy what is not published into a private directory and verify the copy.
``plan``      which workspaces may be retired, and why the others may not.
``retire``    after approval of a plan, move those workspaces aside and write a receipt.

Nothing is ever deleted: ``retire`` moves a workspace into a retirement directory on the same disk, from
which it can be moved back. "Published" means the exact content is in a commit reachable from a remote-tracking
ref of the workspace or of a ``--reference`` clone, which also covers squash-merged and deleted branches.
Fetch first. The reports name files, so keep them private. Standard library only (Python 3.9 or newer).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile

# Files that are listed and never copied or archived by this tool; move them by hand if they are needed.
SECRET = re.compile(r"(^|/)(\.env(\..*)?|.*\.(pem|key|p12|pfx)|.*credential.*|.*secret.*|.*token.*|auth\.json|"
                    r"id_(rsa|ed25519|ecdsa)|\.netrc)$", re.IGNORECASE)
CACHE = re.compile(r"(^|/)(__pycache__|node_modules|\.venv|venv|\.pytest_cache|\.mypy_cache|\.DS_Store)(/|$)")


class RetirementError(Exception):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(path, *args, check=True, raw=False):
    # Read-only use: no hooks, no fsmonitor, no lock refresh in somebody's working tree.
    argv = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", f"safe.directory={path}",
            "-C", str(path), *args]
    done = subprocess.run(argv, capture_output=True, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    if done.returncode and check:
        raise RetirementError(f"git {args[0]} failed in {path}: {done.stderr.decode(errors='replace')[-300:]}")
    if raw:
        return done.stdout if not done.returncode else None
    return done.stdout.decode("utf-8", "surrogateescape").rstrip("\n") if not done.returncode else None


def published_blobs(repositories):
    """Every file version reachable from a remote-tracking ref or tag of the given repositories."""
    blobs, commits = set(), set()
    for repo in repositories:
        if git(repo, "rev-parse", "--git-dir", check=False) is None:
            continue
        refs = git(repo, "for-each-ref", "--format=%(refname)", "refs/remotes", "refs/tags") or ""
        if not refs:
            continue
        for line in git(repo, "rev-list", "--objects", "--remotes", "--tags").splitlines():
            blobs.add(line.split(" ", 1)[0])
        commits.update(git(repo, "rev-list", "--remotes", "--tags").splitlines())
    return blobs, commits


def tree_blobs(repo, rev):
    out = {}
    for entry in git(repo, "ls-tree", "-r", "-z", "--full-tree", rev).split("\0"):
        if entry:
            meta, name = entry.split("\t", 1)
            out[name] = meta.split()[2]
    return out


def unpublished_commits(repo, ref, blobs, commits):
    """Commits of ``ref`` not on a remote whose resulting file versions are not all published either."""
    missing = []
    for commit in git(repo, "rev-list", ref).splitlines():
        if commit in commits:
            continue
        changed = git(repo, "diff-tree", "-r", "-z", "--root", "--no-commit-id", "--diff-filter=AMT", commit)
        parts = [p for p in (changed or "").split("\0") if p]
        new = [meta.split()[3] for meta in parts[0::2]]
        if not new or not set(new) <= blobs:
            missing.append(commit)
    return missing


def walk_files(root):
    for directory, names, files in os.walk(root):
        names[:] = [n for n in names if n != ".git" and not CACHE.search(n)]
        for name in files + [n for n in names if os.path.islink(os.path.join(directory, n))]:
            yield os.path.relpath(os.path.join(directory, name), root)


def file_blob(path):
    """The Git object ID of a file's content, without needing a repository."""
    if os.path.islink(path):
        data = os.fsencode(os.readlink(path))
        return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    digest = hashlib.sha1(b"blob %d\0" % os.path.getsize(path))
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def busy_directories():
    """Working directories of running processes, or None when they cannot be listed."""
    if os.path.isdir("/proc/self"):
        found = set()
        for entry in os.listdir("/proc"):
            if entry.isdigit() and int(entry) != os.getpid():
                try:
                    found.add(os.readlink(f"/proc/{entry}/cwd"))
                except OSError:
                    pass
        return found
    if shutil.which("lsof"):
        done = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fn"], capture_output=True, text=True)
        if done.stdout:
            return {line[1:] for line in done.stdout.splitlines() if line.startswith("n")}
    return None


def inside(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def inspect(path, reference_blobs, reference_commits, busy):
    path = Path(path).expanduser()
    if path.is_symlink() or not path.exists():
        raise RetirementError(f"not a real file or directory: {path}")
    path = path.resolve()
    record = {"path": str(path), "kind": "files", "branches": {}, "stashes": 0, "uncommitted": [],
              "unpublished": [], "withheld": [], "linked_worktrees": [], "remote": None}
    is_git = path.is_dir() and (path / ".git").exists()
    if is_git:
        record["kind"] = "linked_worktree" if (path / ".git").is_file() else "clone"
        own_blobs, own_commits = published_blobs([path])
        blobs, commits = own_blobs | reference_blobs, own_commits | reference_commits
        record["remote"] = bool(git(path, "remote"))
        record["head"] = git(path, "rev-parse", "HEAD", check=False)
        record["branch"] = git(path, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
        if record["kind"] == "clone":
            listing = git(path, "worktree", "list", "--porcelain") or ""
            record["linked_worktrees"] = [line[9:] for line in listing.splitlines()
                                          if line.startswith("worktree ") and line[9:] != str(path)]
            refs = (git(path, "for-each-ref", "--format=%(refname)", "refs/heads") or "").split()
        else:
            refs = []  # branches belong to the base repository and survive retiring a worktree
        if record["head"] and (record["kind"] == "linked_worktree" and not record["branch"]
                               or record["kind"] == "clone" and not record["branch"]):
            refs.append("HEAD")
        for ref in refs:
            missing = unpublished_commits(path, ref, blobs, commits)
            if missing:
                record["branches"][ref] = missing
        stashes = (git(path, "stash", "list") or "").splitlines()
        record["stashes"] = len(stashes) if record["kind"] == "clone" else 0
        status = git(path, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching",
                     "--no-renames")
        for entry in [e for e in (status or "").split("\0") if e]:
            state, name = entry[:2], entry[3:]
            if CACHE.search(name):
                continue
            names = walk_files(path / name) if name.endswith("/") else [""]
            for extra in names:
                relative = os.path.join(name, extra) if extra else name.rstrip("/")
                target = path / relative
                if SECRET.search(relative):
                    record["withheld"].append(relative)
                    continue
                if state != "!!":
                    record["uncommitted"].append(f"{state} {relative}")
                # A deletion is only an edit of tracked content, which the history already holds.
                if os.path.lexists(target) and not (target.is_dir() and not target.is_symlink()) \
                        and file_blob(target) not in blobs:
                    record["unpublished"].append(relative)
    else:
        for relative in ([""] if path.is_file() else walk_files(path)):
            target = path / relative if relative else path
            name = relative or path.name
            if SECRET.search(name):
                record["withheld"].append(name)
            elif file_blob(target) not in reference_blobs:
                record["unpublished"].append(name)
    record["active"] = None if busy is None else any(inside(cwd, str(path)) for cwd in busy)
    record["unique"] = bool(record["unpublished"] or record["branches"] or record["stashes"])
    record["digest"] = content_digest(path, record)
    return record


def content_digest(path, record):
    """Changes when anything that was judged changes."""
    state = {k: record[k] for k in ("kind", "branches", "stashes", "uncommitted", "unpublished", "withheld",
                                    "linked_worktrees")}
    state["head"] = record.get("head")
    state["content"] = {name: file_blob(path / name if path.is_dir() else path)
                        for name in record["unpublished"] + record["withheld"]
                        if os.path.lexists(path / name if path.is_dir() else path)}
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def collect(paths, references, busy=busy_directories):
    blobs, commits = published_blobs(references)
    running = busy()
    records = []
    for p in paths:
        try:
            records.append(inspect(p, blobs, commits, running))
        except (RetirementError, OSError) as exc:  # reported and kept; the other directories are still judged
            records.append({"path": str(Path(p).expanduser()), "kind": "unreadable", "error": str(exc)})
    return records


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def preserve(record, out):
    """A verified private copy of what only this workspace holds."""
    path = Path(record["path"])
    name = f"{path.name}-{hashlib.sha256(str(path).encode()).hexdigest()[:8]}"
    target = Path(out) / name
    if target.exists():
        raise RetirementError(f"{target} already exists; use a new directory")
    target.mkdir(parents=True, mode=0o700)
    if record["kind"] != "files":
        if record["kind"] == "clone" and git(path, "for-each-ref", "--count=1"):
            git(path, "bundle", "create", str(target / "all.bundle"), "--all")
            git(path, "bundle", "verify", str(target / "all.bundle"))
        elif record["branches"]:
            git(path, "bundle", "create", str(target / "head.bundle"), "HEAD")
        for label, args in (("staged", ["diff", "--cached", "--binary"]), ("unstaged", ["diff", "--binary"])):
            names = [n for n in (git(path, *args[:-1], "--name-only", "-z") or "").split("\0")
                     if n and not SECRET.search(n)]
            if names:
                (target / f"{label}.patch").write_bytes(git(path, *args, "--", *names, raw=True))
        for index in range(record["stashes"]):
            (target / f"stash-{index}.patch").write_bytes(
                git(path, "stash", "show", "-p", "--binary", "--include-untracked", f"stash@{{{index}}}",
                    raw=True) or git(path, "stash", "show", "-p", "--binary", f"stash@{{{index}}}", raw=True))
    with tarfile.open(target / "files.tar.gz", "w:gz") as tar:
        for relative in record["unpublished"]:
            source = path / relative if path.is_dir() else path
            tar.add(source, arcname=relative, recursive=False)
    with tarfile.open(target / "files.tar.gz") as tar:
        stored = set(tar.getnames())
    if not set(record["unpublished"]) <= stored:
        raise RetirementError(f"the archive of {path} is incomplete")
    files = {p.name: sha256_file(p) for p in sorted(target.iterdir())}
    manifest = {"path": str(path), "digest": record["digest"], "created_at": now(), "files": files,
                "not_copied": record["withheld"]}
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for item in target.iterdir():
        item.chmod(0o600)
    return manifest


def preserved(record, directories):
    """A preservation of exactly this content whose files are still intact."""
    for directory in directories:
        for manifest in Path(directory).glob("*/manifest.json"):
            found = json.loads(manifest.read_text(encoding="utf-8"))
            if found["path"] == record["path"] and found["digest"] == record["digest"] and all(
                    (manifest.parent / n).is_file() and sha256_file(manifest.parent / n) == h
                    for n, h in found["files"].items()):
                return str(manifest.parent)
    return None


def pull_request(record):
    """The branch's pull request as GitHub reports it, or None."""
    if not record.get("branch") or not shutil.which("gh"):
        return None
    done = subprocess.run(["gh", "pr", "list", "--head", record["branch"], "--state", "all", "--limit", "1",
                           "--json", "number,state,mergedAt,closingIssuesReferences"],
                          cwd=record["path"], capture_output=True, text=True)
    try:
        found = json.loads(done.stdout)
    except ValueError:
        return None
    return found[0] if found else None


def classify(record, archive, pull=None):
    """active, retained, archived, published or completed; only the last three may be retired."""
    blockers = []
    if record["active"] is not False:
        blockers.append("a process is working in it" if record["active"] else
                        "running processes could not be listed")
    if record["withheld"]:
        blockers.append("holds files that look like secrets; move or remove them by hand")
    if record["linked_worktrees"]:
        blockers.append("other worktrees depend on it; retire them first")
    if pull and pull["state"] == "OPEN":
        blockers.append(f"pull request #{pull['number']} is open")
    if record["unique"] and not archive:
        blockers.append("holds content that is not published or preserved")
    if record["active"]:
        state = "active"
    elif record["unique"] and not archive:
        state = "retained"
    elif pull and pull["state"] == "MERGED":
        state = "completed"
    else:
        state = "archived" if record["unique"] else "published"
    return state, blockers


def build_plan(records, archives, pulls):
    entries = []
    for record in records:
        if record.get("error"):
            entries.append({"path": record["path"], "kind": record["kind"], "state": "retained", "eligible": False,
                            "blockers": ["it could not be inspected: " + record["error"]], "digest": None,
                            "preservation": None, "pull_request": None})
            continue
        archive = preserved(record, archives)
        pull = pulls(record)
        state, blockers = classify(record, archive, pull)
        entries.append({"path": record["path"], "kind": record["kind"], "state": state,
                        "eligible": not blockers, "blockers": blockers, "digest": record["digest"],
                        "preservation": archive,
                        "pull_request": pull and {"number": pull["number"], "state": pull["state"]}})
    body = {"kind": "rootedops.agentworks_retirement_plan", "schema_version": 1, "entries": entries}
    body["approval"] = hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()[:16]
    return body


def retire(plan, approval, destination, references, busy=busy_directories):
    if approval != plan.get("approval") or approval != hashlib.sha256(
            json.dumps(plan["entries"], sort_keys=True).encode()).hexdigest()[:16]:
        raise RetirementError("the approval does not match this plan")
    destination = Path(destination).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    receipt = {"kind": "rootedops.agentworks_retirement_receipt", "approval": approval, "at": now(), "moved": [],
               "skipped": []}
    blobs, commits = published_blobs(references)
    for entry in plan["entries"]:
        if not entry["eligible"]:
            continue
        path = Path(entry["path"])
        reason = None
        try:
            current = inspect(path, blobs, commits, busy())
            if current["digest"] != entry["digest"] or current["active"] is not False:
                reason = "it changed or became active since the plan was made"
            elif current["unique"] and not preserved(current, [Path(entry["preservation"]).parent]):
                reason = "its preservation is missing or damaged"
            elif inside(str(destination), str(path)):
                reason = "the destination is inside it"
            else:
                target = destination / f"{path.name}-{entry['digest'][:12]}"
                if target.exists() or os.stat(path.parent).st_dev != os.stat(destination).st_dev:
                    reason = "choose an empty destination on the same disk"
                elif current["kind"] == "linked_worktree":
                    git(path, "worktree", "move", str(path), str(target))
                else:
                    os.rename(path, target)
        except (RetirementError, OSError) as exc:
            reason = str(exc)
        if reason:
            receipt["skipped"].append({"path": str(path), "reason": reason})
        else:
            receipt["moved"].append({"from": str(path), "to": str(target), "kind": entry["kind"]})
        name = destination / f"receipt-{approval}.json"
        name.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        name.chmod(0o600)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("evidence", "preserve", "plan", "retire"):
        command = sub.add_parser(name)
        command.add_argument("--reference", action="append", default=[],
                             help="a fetched clone whose published history counts (repeatable)")
        if name != "retire":
            command.add_argument("paths", nargs="+")
        if name == "preserve":
            command.add_argument("--out", required=True)
        if name == "plan":
            command.add_argument("--preservation", action="append", default=[])
            command.add_argument("--github", action="store_true", help="ask gh for each branch's pull request")
        if name == "retire":
            command.add_argument("--plan", required=True)
            command.add_argument("--approve", required=True)
            command.add_argument("--into", required=True)
    args = parser.parse_args(argv)
    references = [Path(r).expanduser() for r in args.reference]
    try:
        if args.command == "retire":
            out = retire(json.loads(Path(args.plan).read_text(encoding="utf-8")), args.approve, args.into,
                         references)
        else:
            records = collect(args.paths, references)
            if args.command == "evidence":
                out = {"observed_at": now(), "workspaces": records}
            elif args.command == "preserve":
                readable = [r for r in records if not r.get("error")]
                out = {"preserved": [preserve(r, args.out) for r in readable if r["unique"]],
                       "nothing_unique": [r["path"] for r in readable if not r["unique"]],
                       "not_inspected": [r for r in records if r.get("error")]}
            else:
                out = build_plan(records, args.preservation, pull_request if args.github else lambda r: None)
    except (RetirementError, OSError, ValueError, KeyError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
