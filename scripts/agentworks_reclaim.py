#!/usr/bin/env python3
"""Reclaim one finished managed workspace after preserving what only it holds (RootedOps #212, #332).

Run as the worker account that owns it; never as root. The default only reports. ``--apply DIGEST`` acts on
exactly what was reported, and only when every check still passes:

* the directory is one managed workspace of this account, reached without symlinks,
* the broker knows it, and no open assignment covers it,
* no process works in it, and nothing in it could not be judged.

Every repository and file is first copied into a private recovery directory and the copy verified. A workspace
whose content is all published is then deleted. One holding anything unpublished is moved aside whole
(quarantine) for the operator to judge. Secret-looking files, linked worktrees and nested repositories keep the
workspace where it is. Rebuildable caches (``node_modules``, virtual environments) are not preserved.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import sys

HERE = Path(__file__).resolve().parent


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


retirement = _load("agentworks_retirement", "agentworks_retirement.py")
sessions = _load("agentworks_sessions", "agentworks_sessions.py")


class ReclaimError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ReclaimError(message)


def _nested(root):
    """Things that a copy of the top-level repository or file would silently lose."""
    found = []
    for directory, names, files in os.walk(root):
        where = os.path.relpath(directory, root)
        if directory != str(root) and (".git" in names or ".git" in files):
            found.append(f"nested repository: {where}")
        names[:] = [n for n in names if n != ".git" and not retirement.CACHE.search(n)]
    return found


def mount_points(table="/proc/self/mountinfo"):
    """Every mount target, bind mounts on the same disk included; None when they cannot be listed."""
    try:
        lines = Path(table).read_text(errors="surrogateescape").splitlines()
        return [re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), line.split()[4]) for line in lines]
    except (OSError, IndexError):
        return None


def inspect(workspace, home, state, busy=retirement.busy_directories, mounts=mount_points):
    """``state`` is the broker's answer for this directory. Returns the report that an approval covers."""
    path = sessions.managed_workspace(workspace, home)
    require(path, "Not a managed workspace of this account, or reached through a symlink")
    require(os.path.isdir(path) and os.stat(path).st_uid == os.geteuid(), "No such workspace owned by this account")
    blockers, entries = [], []
    known = state.get("assignments", [])
    if not known:
        blockers.append("the broker knows no assignment for it")
    blockers += [f"assignment {a['id']} is {a['state']}" for a in known if a["state"] in ("active", "suspended")]
    running = busy()
    if running is None or any(retirement.inside(cwd.removesuffix(" (deleted)"), path) for cwd in running):
        blockers.append("a process is working in it, or processes could not be listed")
    mounted = mounts()
    if mounted is None:
        blockers.append("mount points could not be listed")
    blockers += [f"mount point: {os.path.relpath(m, path)}" for m in mounted or () if retirement.inside(m, path)]
    for child in sorted(os.scandir(path), key=lambda e: e.name):
        if child.is_symlink():
            entries.append({"name": child.name, "kind": "symlink", "target": os.readlink(child.path)})
            continue
        if not (child.is_dir() or child.is_file()):
            blockers.append(f"{child.name}: not a file or directory")
            continue
        try:
            if child.is_dir():
                blockers += [f"{child.name}/{found}" for found in _nested(Path(child.path))]
            record = retirement.inspect(child.path, set(), set(), running)
        except (retirement.RetirementError, OSError) as exc:
            blockers.append(f"{child.name}: could not be inspected ({type(exc).__name__})")
            continue
        if record["withheld"]:
            blockers.append(f"{child.name}: holds files that look like secrets: "
                            + ", ".join(record["withheld"][:5]))
        if record["linked_worktrees"] or record["kind"] == "linked_worktree":
            blockers.append(f"{child.name}: is, or has, a linked worktree")
        entries.append({"name": child.name, "kind": record["kind"], "unique": record["unique"],
                        "digest": record["digest"], "record": record})
    body = {"workspace": path, "entries": [{k: v for k, v in e.items() if k != "record"} for e in entries]}
    return {**body, "blockers": blockers, "action": "retain" if blockers else
            "quarantine" if any(e.get("unique") for e in entries) else "delete",
            "approval": hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16],
            "records": {e["name"]: e["record"] for e in entries if "record" in e}}


def apply(report, approval, home, state_dir):
    require(approval == report["approval"], "The approval does not match what is there now; review it again")
    require(report["action"] != "retain", "This workspace is retained: " + "; ".join(report["blockers"]))
    path = Path(report["workspace"])
    key = f"{path.name}-{report['approval']}"
    recovery, quarantine = Path(state_dir) / "recovery" / key, Path(state_dir) / "quarantine"
    recovery.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name, record in report["records"].items():
        if retirement.preserved(record, [recovery]):
            continue  # an earlier, interrupted run already made and verified this copy
        partial = recovery / f"{name}-{hashlib.sha256(record['path'].encode()).hexdigest()[:8]}"
        shutil.rmtree(partial, ignore_errors=True)
        retirement.preserve(record, recovery)
        require(retirement.preserved(record, [recovery]), f"The copy of {name} did not verify")
    receipt = {"kind": "rootedops.agentworks_reclaim_receipt", "workspace": str(path), "approval": approval,
               "action": report["action"], "at": retirement.now(), "recovery": str(recovery),
               "entries": report["entries"]}
    _save(recovery / "receipt.json", receipt)
    if report["action"] == "quarantine":
        quarantine.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = quarantine / key
        require(not target.exists() and os.stat(path).st_dev == os.stat(quarantine).st_dev,
                "The quarantine destination is taken or on another disk")
        os.rename(path, target)
        receipt["moved_to"] = str(target)
    else:
        # Renamed first, so an interrupted deletion never leaves a half-removed workspace under its own name.
        target = path.with_name(f".reclaiming-{key}")
        require(not target.exists(), "An earlier reclaim is unfinished; run with --finish")
        os.rename(path, target)
        shutil.rmtree(target)
    _save(recovery / "receipt.json", receipt)
    return receipt


def finish(home):
    """Complete deletions that were interrupted after their copies were verified."""
    base = Path(home) / "omnigent-workspaces" / "managed"
    done = []
    for target in sorted(base.glob(".reclaiming-*")):
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
            done.append(str(target))
    return {"finished": done}


def _save(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    path.chmod(0o600)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("workspace", nargs="?")
    parser.add_argument("--apply", metavar="DIGEST", help="act on the reported state with this approval digest")
    parser.add_argument("--finish", action="store_true", help="complete an interrupted deletion")
    parser.add_argument("--socket", default="/run/rootedops-github-broker/broker.sock")
    args = parser.parse_args(argv)
    try:
        require(os.geteuid() != 0, "Run as the worker account that owns the workspace, not root")
        home = pwd.getpwuid(os.geteuid()).pw_dir
        if args.finish:
            print(json.dumps(finish(home), indent=2))
            return 0
        require(args.workspace, "Name the managed workspace")
        client = _load("omnigent_github_broker", "omnigent_github_broker.py")
        state = client.call("workspace-state", {"path": args.workspace}, path=args.socket)
        report = inspect(args.workspace, home, state)
        if args.apply:
            out = apply(report, args.apply, home, Path(home) / ".local/state/rootedops")
        else:
            out = {k: v for k, v in report.items() if k != "records"}
    except Exception as exc:  # noqa: BLE001 - a broker refusal or preservation failure changes nothing further
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
