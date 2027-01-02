#!/usr/bin/env python3
"""Publish a prepared release: preview first, then apply exactly the previewed plan (#463).

Without --apply nothing is written anywhere. The preview reads the reviewed commit and GitHub, and prints a plan
with its SHA-256. --apply needs that SHA-256, rebuilds the plan and refuses if any input changed. It creates only
what is missing (annotated tag, then release), never moves a tag or replaces a release or asset, and can be repeated
after an interruption. It builds nothing, runs no test and deploys nothing.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import sys
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
CONFIG = "config/release-publication.json"
EVIDENCE_DAYS = 14
# Wording of a candidate, which an announcement of a publication must not carry.
STALE = re.compile(r"\(candidate\)|\bnot (?:yet )?(?:tagged|published)\b|\bproposed[;)]|\bTODO\b", re.I)
STATUS_LINES = ("Deployment:", "Outstanding acceptance:")


class Refused(RuntimeError):
    pass


class GitHub:
    """The few calls this needs, through the operator's own gh login. No token is read or printed here."""

    def _run(self, args: list[str], data: str | None = None) -> str:
        result = subprocess.run(["gh", *args], input=data, capture_output=True, text=True)
        if result.returncode:
            if "HTTP 404" in result.stderr:
                raise LookupError(args)
            raise Refused(f"GitHub request failed: {result.stderr.strip()[:300]}")
        return result.stdout

    def get(self, path: str):
        return json.loads(self._run(["api", path]))

    def post(self, path: str, body: dict):
        return json.loads(self._run(["api", "-X", "POST", path, "--input", "-"], json.dumps(body)))

    def patch(self, path: str, body: dict):
        return json.loads(self._run(["api", "-X", "PATCH", path, "--input", "-"], json.dumps(body)))

    def upload(self, repo: str, tag: str, path: Path) -> None:
        self._run(["release", "upload", tag, str(path), "--repo", repo])  # no --clobber: never replaces


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(checkout: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(checkout), *args], capture_output=True, text=True)
    if result.returncode:
        raise Refused(f"git {args[0]} failed: {result.stderr.strip()[:300]}")
    return result.stdout


def committed(checkout: Path, commit: str, path: str) -> str:
    try:
        return git(checkout, "show", f"{commit}:{path}")
    except Refused:
        raise Refused(f"{path} is not in commit {commit[:12]}") from None


def repository(checkout: Path) -> str:
    url = git(checkout, "remote", "get-url", "origin").strip()
    match = re.fullmatch(r"(?:https://(?:[^@/]+@)?github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?/?", url)
    if not match:
        raise Refused("origin is not a github.com repository")
    return match[1]


def absolute_links(text: str, repo: str, tag: str, folder: str) -> str:
    """Links that work in the repository do not work in a release body."""
    def fix(match):
        target = match[1]
        if re.match(r"[a-z]+:|#", target):
            return match[0]
        path = posixpath.normpath(posixpath.join(folder, target))
        return f"](https://github.com/{repo}/blob/{quote(tag)}/{path})"
    return re.sub(r"\]\(([^)\s]+)\)", fix, text)


def evidence(api, repo: str, settings: dict, commits: list[str], now: datetime) -> list[dict]:
    """The newest run of each qualification workflow on the tested tree, which must be complete and successful."""
    runs = []
    for commit in commits:
        found = api.get(f"repos/{repo}/actions/runs?head_sha={commit}&per_page=100")
        if found["total_count"] > len(found["workflow_runs"]):
            raise Refused("more workflow runs than one page; the evidence cannot be read completely")
        runs += [r for r in found["workflow_runs"] if r["head_sha"] == commit
                 and (r.get("head_repository") or {}).get("full_name") == repo]
    result, missing = [], []
    for workflow in settings["qualification"]:
        mine = [r for r in runs if r["path"].split("@")[0] == f".github/workflows/{workflow}"]
        if settings["full_runs_only"]:
            # An ordinary pull request or merge run covers only what its change affects.
            mine = [r for r in mine if r["event"] in ("schedule", "workflow_dispatch")
                    or str(r.get("head_branch", "")).startswith("release/")]
        if not mine:
            missing.append(f"{workflow}: no qualifying run")
            continue
        run = max(mine, key=lambda r: r["created_at"])
        jobs = api.get(f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100")
        created = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
        if run["conclusion"] != "success":
            missing.append(f"{workflow}: newest run is {run['conclusion'] or run['status']}")
        elif now - created > timedelta(days=EVIDENCE_DAYS):
            missing.append(f"{workflow}: newest run is older than {EVIDENCE_DAYS} days")
        elif (not jobs["jobs"] or jobs["total_count"] > len(jobs["jobs"])
              or any(job["conclusion"] != "success" for job in jobs["jobs"])):
            missing.append(f"{workflow}: a job of its newest run did not succeed")
        else:
            result.append({"workflow": workflow, "run": run["id"], "attempt": run["run_attempt"],
                           "commit": run["head_sha"]})
    if missing:
        raise Refused("missing qualification evidence (start these with Run workflow on the candidate):\n- "
                      + "\n- ".join(missing))
    return result


def build_plan(api, checkout: Path, settings_file: Path, commit: str, status_file: Path,
               assets: list[Path], now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    repo = repository(checkout)
    settings = json.loads(settings_file.read_text())["repositories"].get(repo)
    if not settings:
        raise Refused(f"{repo} has no entry in {CONFIG}")
    commit = git(checkout, "rev-parse", "--verify", f"{commit}^{{commit}}").strip()
    tree = git(checkout, "rev-parse", f"{commit}^{{tree}}").strip()
    branch = settings["default_branch"]
    try:
        compared = api.get(f"repos/{repo}/compare/{branch}...{commit}")["status"]
        pulls = api.get(f"repos/{repo}/commits/{commit}/pulls")
    except LookupError:
        raise Refused(f"commit {commit[:12]} is not on GitHub") from None
    if compared not in ("identical", "behind"):
        raise Refused(f"commit {commit[:12]} is not on {branch}")
    if not any(p.get("merged_at") and p["base"]["ref"] == branch and p.get("merge_commit_sha") == commit
               for p in pulls):
        raise Refused(f"commit {commit[:12]} is not the merge of a pull request into {branch}")

    version = committed(checkout, commit, "VERSION").strip().removeprefix("v")
    if not re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]+)?", version):
        raise Refused("VERSION is not a semantic version")
    tag, folder = f"v{version}", f"releases/v{version}"
    if not re.search(rf"^## \[?v?{re.escape(version)}\]? - \d{{4}}-\d{{2}}-\d{{2}}\b",
                     committed(checkout, commit, "CHANGELOG.md"), re.M):
        raise Refused(f"CHANGELOG.md has no dated heading for {version}")
    notes = committed(checkout, commit, f"{folder}/RELEASE_NOTES.md")
    title = notes.split("\n", 1)[0].removeprefix("# ").strip()
    if not notes.startswith("# ") or version not in title:
        raise Refused("the release notes must start with a heading that names the version")
    stale = sorted({m[0] for m in STALE.finditer(notes)})
    if stale:
        raise Refused(f"the release notes still read as a candidate ({', '.join(stale)}); correct them by pull request")
    status = status_file.read_text(encoding="utf-8").strip()
    if not all(re.search(rf"^- {re.escape(line)} \S", status, re.M) for line in STATUS_LINES):
        raise Refused("the status file needs lines starting " + " and ".join(f"'- {x}'" for x in STATUS_LINES))
    if STALE.search(status):
        raise Refused("the status file reads as a candidate")
    body = (absolute_links(notes.split("\n", 1)[1].strip(), repo, tag, folder)
            + f"\n\n## Publication status\n\n{status}\n")

    requires = {}
    if git(checkout, "ls-tree", "--name-only", commit, f"{folder}/publication.json").strip():
        requires = json.loads(committed(checkout, commit, f"{folder}/publication.json")).get("requires", {})
    for other, needed in requires.items():
        try:
            if api.get(f"repos/{other}/releases/tags/{needed}")["draft"]:
                raise LookupError
        except LookupError:
            raise Refused(f"requires {other} {needed}, which is not published") from None

    # The tested tree: this commit, or the pull request head it merged when the trees are identical.
    commits = [commit]
    for parent in git(checkout, "rev-list", "--parents", "-n", "1", commit).split()[2:]:
        if git(checkout, "rev-parse", f"{parent}^{{tree}}").strip() == tree:
            commits.append(parent)
    names = [a.name for a in assets]
    if len(set(names)) != len(names):
        raise Refused("two assets have the same name")
    return {"repository": repo, "version": version, "tag": tag, "commit": commit, "tree": tree, "title": title,
            "prerelease": "-" in version, "body": body,
            "assets": [{"name": a.name, "sha256": sha256(a.read_bytes()), "size": a.stat().st_size} for a in assets],
            "requires": requires, "evidence": evidence(api, repo, settings, commits, now)}


def digest(plan: dict) -> str:
    return sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode())


def current_state(api, plan: dict) -> tuple[list[str], dict | None]:
    """The steps still to do and any existing release. Anything that conflicts is refused, never repaired."""
    repo, tag = plan["repository"], plan["tag"]
    try:
        ref = api.get(f"repos/{repo}/git/ref/tags/{tag}")["object"]
    except LookupError:
        ref = None
    if ref:
        if ref["type"] != "tag":
            raise Refused(f"{tag} exists and is not an annotated tag")
        target = api.get(f"repos/{repo}/git/tags/{ref['sha']}")["object"]["sha"]
        if target != plan["commit"]:
            raise Refused(f"{tag} already points to {target[:12]}; tags are never moved")
    # The list includes drafts, which the lookup by tag does not.
    found = [r for r in api.get(f"repos/{repo}/releases?per_page=100") if r["tag_name"] == tag]
    if len(found) > 1:
        raise Refused(f"more than one release exists for {tag}")
    release = found[0] if found else None
    if not release:
        return (["create annotated tag"] if not ref else []) + ["create draft release"] + [
            f"upload {a['name']}" for a in plan["assets"]] + ["publish release"], None
    if not ref:
        raise Refused(f"a release for {tag} exists without its tag")
    if (release["name"], release["body"].replace("\r\n", "\n").strip()) != (plan["title"], plan["body"].strip()) \
            or release["prerelease"] != plan["prerelease"]:
        raise Refused(f"a different release for {tag} exists; it is not replaced")
    wanted = {a["name"]: a for a in plan["assets"]}
    have = {a["name"]: a for a in release["assets"]}
    for name, asset in have.items():
        if name not in wanted or asset.get("digest") != "sha256:" + wanted[name]["sha256"]:
            raise Refused(f"the release asset {name} differs from the plan; it is not replaced")
    missing = [f"upload {name}" for name in wanted if name not in have]
    if not release["draft"]:
        if missing:
            raise Refused(f"{tag} is published without {', '.join(wanted.keys() - have.keys())}")
        return [], release
    return missing + ["publish release"], release


def apply(api, plan: dict, assets: list[Path], receipt: Path) -> dict:
    repo, tag = plan["repository"], plan["tag"]
    steps, release = current_state(api, plan)
    record = {"plan": digest(plan), "repository": repo, "tag": tag, "commit": plan["commit"],
              "evidence": plan["evidence"], "done": [], "complete": False}

    def save(step: str | None = None):
        if step:
            record["done"].append(step)
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(json.dumps(record, indent=2) + "\n")

    save()
    files = {a.name: a for a in assets}
    for step in steps:
        if step == "create annotated tag":
            created = api.post(f"repos/{repo}/git/tags", {"tag": tag, "message": plan["title"],
                                                          "object": plan["commit"], "type": "commit"})
            api.post(f"repos/{repo}/git/refs", {"ref": f"refs/tags/{tag}", "sha": created["sha"]})
        elif step == "create draft release":
            release = api.post(f"repos/{repo}/releases", {"tag_name": tag, "name": plan["title"], "draft": True,
                                                          "body": plan["body"], "prerelease": plan["prerelease"]})
        elif step == "publish release":
            release = api.patch(f"repos/{repo}/releases/{release['id']}", {"draft": False})
        else:
            api.upload(repo, tag, files[step.removeprefix("upload ")])
        save(step)
    left, release = current_state(api, plan)  # read back what is really there
    if left:
        raise Refused(f"publication is incomplete; run the same command again (remaining: {', '.join(left)})")
    record.update(complete=True, url=release["html_url"])
    save()
    return record


def main(argv=None, api=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--checkout", type=Path, default=ROOT, help="the repository to release")
    parser.add_argument("--commit", default="HEAD", help="the reviewed merge commit")
    parser.add_argument("--status", type=Path, required=True, help="reviewed deployment and acceptance status")
    parser.add_argument("--asset", type=Path, action="append", default=[])
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--plan", default="", help="SHA-256 printed by the preview that was approved")
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args(argv)
    api = api or GitHub()
    try:
        plan = build_plan(api, args.checkout.resolve(), ROOT / CONFIG, args.commit, args.status, args.asset)
        steps, _ = current_state(api, plan)
        identity = digest(plan)
        if not args.apply:
            print(json.dumps({k: v for k, v in plan.items() if k != "body"}, indent=2))
            print(f"\n--- release body ---\n{plan['body']}--- end ---\n")
            print("Would: " + ("; ".join(steps) if steps else "nothing, this publication already exists"))
            print(f"Plan SHA-256: {identity}\nNothing was written.")
            return 0
        if args.plan != identity:
            raise Refused("the plan differs from the approved one; preview again and approve the new plan"
                          if args.plan else "--apply needs --plan with the previewed SHA-256")
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        receipt = args.receipt or state / "rootedops-release" / f"{plan['repository'].replace('/', '-')}-{plan['tag']}.json"
        record = apply(api, plan, args.asset, receipt)
        print(f"{'Published' if record['done'] else 'Already published'}: {record['url']}\nReceipt: {receipt}")
        return 0
    except (Refused, OSError, ValueError, KeyError) as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
