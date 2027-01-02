#!/usr/bin/env python3
"""AgentWorks release identity: one version file, a manifest tied to an exact commit, and installed stamps.

AgentWorks is versioned independently of RootedOps. A version label alone identifies nothing: every manifest
and installed stamp also records the commit it came from and whether that checkout was clean.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = "config/agentworks/VERSION"
COMPATIBILITY = "config/agentworks/compatibility.json"
CHANGELOG = "docs/agentworks/CHANGELOG.md"
NOTES = "docs/agentworks/releases/{version}.md"
STAMP = "agentworks-release.json"
# What a release installs or runs; the manifest records a digest of each.
ARTIFACTS = ("scripts/agentworks_deploy.py", "scripts/agentworks_coordinator.py",
             "scripts/agentworks_reassign.py", "scripts/agentworks_omnigent.py", "scripts/agentworks_retirement.py",
             "scripts/agentworks_lifecycle_report.py",
             "scripts/agentworks_egress_proxy.py", "scripts/ai_manual_task_recovery.py",
             "config/agentworks/nginx-boot-readiness.conf",
             "scripts/omnigent_github_broker.py", "scripts/omnigent_github_client.py",
             "docker/agentworks-workers/Dockerfile", "docker/agentworks-workers/docker-compose.yml",
             "scripts/omnigent_github_host.py", "scripts/omnigent_gh_access.py",
             "scripts/omnigent_github_launch.py", "docker/docker-compose.omnigent-launch.yml",
             "scripts/agentworks_capacity.py", "config/agentworks/capacity.json",
             "scripts/agentworks_admission.py", "scripts/agentworks_sessions.py", "scripts/agentworks_reclaim.py",
             "scripts/agentworks_queue.py", "scripts/agentworks_reconcile.py",
             "docker/omnigent/enforcement/rootedops_launch.py",
             "docker/omnigent/enforcement/launch_ui/launch.html", "docker/omnigent/enforcement/launch_ui/launch.js",
    "docker/omnigent/enforcement/launch_ui/nav.js",
             "scripts/install_omnigent_github_broker.sh", "scripts/omnigent_rollout.py",
             "scripts/ai_issue_lifecycle.py", "scripts/ai_worker_orchestration.py",
             "scripts/ai_workspace_cleanup.py", "scripts/ai_session_authorize.py",
             "config/omnigent/rootedops-github-broker.service",
             "docker/omnigent/enforcement/rootedops_authz.py",
             "docker/omnigent/enforcement/rootedops_host_gate.py",
             "docker/omnigent/enforcement/rootedops_runner_gate.py",
             "docker/omnigent/enforcement/rootedops_server_gate.py",
             "docker/omnigent/enforcement/sitecustomize.py",
             "scripts/agentworks_chat.py", "scripts/agentworks_memory.py", "scripts/install_agentworks_memory.sh",
             "config/agentworks/chat.json", "config/agentworks/dejavu.json", "docker/docker-compose.omnigent-chat.yml",
             "docker/omnigent/enforcement/rootedops_chat_lock.py",
             "docker/omnigent/enforcement/rootedops_chat_claude.py",
             "docker/omnigent/enforcement/rootedops_isolation.py", "scripts/agentworks_isolation.py",
             "docker/docker-compose.omnigent-isolation.yml", "config/agentworks/isolation.example.json",
             "docker/omnigent/enforcement/rootedops_admission.py",
             "docker/omnigent/enforcement/rootedops_lifecycle.py")
SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")


class ReleaseError(Exception):
    pass


def version(repo: Path = ROOT) -> str:
    try:
        found = (repo / VERSION_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        raise ReleaseError(f"{VERSION_FILE} is missing") from None
    if not SEMVER.fullmatch(found):
        raise ReleaseError(f"{VERSION_FILE} is not MAJOR.MINOR.PATCH")
    return found


def git(repo: Path, *args: str) -> str:
    # safe.directory: installers run as root in a checkout the operator owns.
    done = subprocess.run(["git", "-c", f"safe.directory={repo}", "-C", str(repo), *args],
                          capture_output=True, text=True)
    if done.returncode:
        raise ReleaseError("not a readable Git checkout")
    return done.stdout.strip()


def identity(repo: Path = ROOT) -> dict:
    marker = repo / "REVISION"  # an export made by the deployment coordinator, without .git
    if marker.is_file() and not (repo / ".git").exists():
        revision = marker.read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ReleaseError("REVISION is not a commit ID")
        return {"version": version(repo), "revision": revision, "clean": True}
    return {"version": version(repo), "revision": git(repo, "rev-parse", "HEAD"),
            "clean": not git(repo, "status", "--porcelain", "--untracked-files=all")}


def problems(repo: Path = ROOT) -> list[str]:
    """Why the release files disagree with each other or with the code they describe."""
    found = []
    number = version(repo)
    text = lambda name: (repo / name).read_text(encoding="utf-8") if (repo / name).is_file() else ""
    changelog = text(CHANGELOG)
    if not re.search(rf"^## \[{re.escape(number)}\]", changelog, re.MULTILINE):
        found.append(f"{CHANGELOG} has no section for {number}")
    if number not in text(NOTES.format(version=number)):
        found.append(f"{NOTES.format(version=number)} is missing or names another version")
    try:
        compat = json.loads(text(COMPATIBILITY))
        omnigent = compat["omnigent"]
        example = text(".env.example")
        for key, variable in (("server_image", "OMNIGENT_SERVER_IMAGE"), ("postgres_image",
                                                                          "OMNIGENT_POSTGRES_IMAGE")):
            if f"\n{variable}={omnigent[key]}\n" not in example:
                found.append(f"{COMPATIBILITY} {key} differs from .env.example")
        launcher = re.search(r'^SUPPORTED = \(([^)]*)\)', text("scripts/omnigent_github_host.py"), re.MULTILINE)
        if not launcher or re.findall(r'"([^"]+)"', launcher.group(1)) != [omnigent["version"]]:
            found.append(f"{COMPATIBILITY} omnigent version differs from the host launcher")
        if f'OMNIGENT_VERSION="{omnigent["version"]}"' not in text("scripts/install_omnigent_host.sh"):
            found.append(f"{COMPATIBILITY} omnigent version differs from the host installer")
    except (ValueError, KeyError, TypeError):
        found.append(f"{COMPATIBILITY} is missing or malformed")
    found += [f"release artifact is missing: {name}" for name in ARTIFACTS if not (repo / name).is_file()]
    return found


def manifest(repo: Path = ROOT, *, now: dt.datetime | None = None) -> dict:
    """The record of exactly what a release is. Refused for a dirty or inconsistent checkout."""
    bad = problems(repo)
    if bad:
        raise ReleaseError("; ".join(bad))
    who = identity(repo)
    if not who["clean"]:
        raise ReleaseError("the checkout has uncommitted or untracked files")
    return {"kind": "rootedops.agentworks_release", "schema_version": 1, "version": who["version"],
            "revision": who["revision"],
            "created_at": (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "compatibility": json.loads((repo / COMPATIBILITY).read_text(encoding="utf-8")),
            "artifacts": {name: hashlib.sha256((repo / name).read_bytes()).hexdigest() for name in ARTIFACTS}}


def stamp(directory: Path, repo: Path = ROOT) -> dict:
    """Record beside installed files which source they came from. An unknown source is recorded as unknown."""
    try:
        who = identity(repo)
    except ReleaseError:
        who = {"version": "unknown", "revision": "unknown", "clean": False}
    path = Path(directory) / STAMP
    path.write_text(json.dumps(who, sort_keys=True) + "\n", encoding="utf-8")
    path.chmod(0o644)
    return who


def installed(directory: Path) -> dict | None:
    try:
        return json.loads((Path(directory) / STAMP).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", type=Path, default=ROOT)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate", help="check the release files against the code")
    sub.add_parser("identity", help="version, commit and cleanliness of this checkout")
    sub.add_parser("manifest", help="print the release manifest of a clean checkout")
    sub.add_parser("stamp", help="write the installed-source stamp").add_argument("directory", type=Path)
    sub.add_parser("installed", help="read an installed stamp").add_argument("directory", type=Path)
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    try:
        if args.command == "validate":
            bad = problems(repo)
            out = {"ok": not bad, "version": version(repo), "problems": bad}
        elif args.command == "identity":
            out = identity(repo)
        elif args.command == "manifest":
            out = manifest(repo)
        elif args.command == "stamp":
            out = stamp(args.directory, repo)
        else:
            out = installed(args.directory) or {"ok": False, "error": "not_installed"}
    except (ReleaseError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0 if out.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
