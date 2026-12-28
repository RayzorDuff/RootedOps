#!/usr/bin/env python3
"""Closure-readiness report for one repository, and approved closure of reviewed batches.

``report``  joins live GitHub state, the orchestration store, the deployed revision and a private disposition
            register. It only reads.
``plan``    turns chosen register entries into a batch with an approval digest.
``close``   comments on and closes exactly that batch, after checking nothing changed since review.

It never merges, deletes a branch or creates an issue. A merged pull request alone never makes an item ready:
readiness comes from a reviewed register entry or an accepted AgentWorks assignment.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

CLOSABLE = {"ready_for_closure": "completed", "superseded_residuals_transferred": "not planned",
            "duplicate": "not planned"}
CLASSES = tuple(CLOSABLE) + (
    "awaiting_merge", "awaiting_release_or_deployment", "awaiting_operational_acceptance", "active",
    "outstanding", "blocked_operator_decision", "deferred", "unassessed", "reassess")
OPEN_PHASES = {"submitted", "assigned", "provisioned", "running", "blocked", "awaiting_review"}
REFERENCE = re.compile(r"(?<![\w/])#(\d+)\b")


class ReportError(Exception):
    pass


class GitHub:
    """The ``gh`` command line, under whatever identity the caller already has."""

    def __init__(self, repo, command="gh"):
        self.repo, self.command = repo, command

    def _run(self, *args, text=None):
        result = subprocess.run([self.command, *args], input=text, capture_output=True, text=True)
        if result.returncode:
            raise ReportError(f"gh {args[0]} failed: {result.stderr.strip()[:300]}")
        return result.stdout

    def _list(self, path):
        out = self._run("api", "--method", "GET", "--paginate", path, "--jq", ".[] | @json")
        return [json.loads(line) for line in out.splitlines() if line]

    def open_items(self):
        return self._list(f"repos/{self.repo}/issues?state=open&per_page=100")

    def pulls(self):
        return self._list(f"repos/{self.repo}/pulls?state=all&per_page=100")

    def item(self, number):
        return json.loads(self._run("api", "--method", "GET", f"repos/{self.repo}/issues/{number}"))

    def comment(self, number, body):
        self._run("api", "--method", "POST", f"repos/{self.repo}/issues/{number}/comments", "--input", "-",
                  text=json.dumps({"body": body}))

    def close(self, number, reason):
        body = {"state": "closed", "state_reason": reason.replace(" ", "_")}
        self._run("api", "--method", "PATCH", f"repos/{self.repo}/issues/{number}", "--input", "-",
                  text=json.dumps(body))


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def load_register(path):
    if not path or not Path(path).exists():
        return {}
    entries = json.loads(Path(path).read_text())
    register = {}
    for entry in entries:
        number, kind = entry.get("number"), entry.get("class")
        if not isinstance(number, int) or kind not in CLASSES:
            raise ReportError(f"register entry needs a number and a known class: {number!r} {kind!r}")
        if number in register:
            raise ReportError(f"register lists #{number} twice")
        register[number] = entry
    return register


def assignments(store, repository):
    """Lifecycle assignments by issue number, read without writing to the store."""
    if not store:
        return {}
    if not Path(store).exists():
        raise ReportError(f"no orchestration store at {store}")
    db = sqlite3.connect(Path(store).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='lifecycle_assignments'").fetchone():
            return {}
        found = {}
        for task_id, phase, text in db.execute("SELECT task_id, phase, record FROM lifecycle_assignments"):
            record = json.loads(text)
            if record["project"]["repository"].lower() != repository.lower():
                continue
            checkpoint = db.execute("SELECT record FROM checkpoints WHERE task_id=? AND verified=1 "
                                    "ORDER BY seq DESC LIMIT 1", (task_id,)).fetchone()
            summary = {"task_id": task_id, "phase": phase,
                       "attempts": db.execute("SELECT COUNT(*) FROM attempts WHERE task_id=?",
                                              (task_id,)).fetchone()[0],
                       "commit": checkpoint and json.loads(checkpoint[0])["receipt"]["commit_sha"],
                       "accepted": bool(record.get("acceptance"))}
            for number in record["roles"].values():
                if isinstance(number, int):
                    found.setdefault(number, []).append(summary)
        return found
    finally:
        db.close()


def contained(checkout, commit, deployed):
    """Whether ``deployed`` includes ``commit``; None when it cannot be told."""
    if not (checkout and commit and deployed):
        return None
    code = subprocess.run(["git", "-C", str(checkout), "merge-base", "--is-ancestor", commit, deployed],
                          capture_output=True).returncode
    return {0: True, 1: False}.get(code)


def build_report(github, repository, register, *, store=None, checkout=None, deployed=None):
    pulls = github.pulls()
    linked = {}
    for pull in pulls:
        text = f"{pull.get('title') or ''}\n{pull.get('body') or ''}"
        for number in {int(n) for n in REFERENCE.findall(text)} - {pull["number"]}:
            merged = bool(pull.get("merged_at"))
            linked.setdefault(number, []).append({
                "number": pull["number"], "state": "merged" if merged else pull["state"],
                "head": pull["head"]["sha"],
                "deployed": contained(checkout, pull.get("merge_commit_sha"), deployed) if merged else None})
    work = assignments(store, repository)
    items = []
    for item in sorted(github.open_items(), key=lambda i: i["number"]):
        number, entry = item["number"], register.get(item["number"])
        tasks, related = work.get(number, []), sorted(linked.get(number, []), key=lambda p: p["number"])
        active = [t["task_id"] for t in tasks if t["phase"] in OPEN_PHASES]
        if entry:
            kind, basis = entry["class"], "register"
            if entry.get("assessed_updated_at") != item["updated_at"]:
                kind, basis = "reassess", "item changed after it was assessed"
        elif active:
            kind, basis = "active", "open AgentWorks assignment"
        elif tasks and all(t["accepted"] for t in tasks):
            kind, basis = "ready_for_closure", "accepted AgentWorks assignment"
        else:
            kind, basis = "unassessed", "no reviewed disposition"
        row = {"number": number, "kind": "pr" if "pull_request" in item else "issue", "title": item["title"],
               "class": kind, "basis": basis, "updated_at": item["updated_at"], "pulls": related,
               "assignments": tasks}
        for key in ("evidence", "residual", "successor", "needs", "confidence", "comment", "proposed_issues"):
            if entry and entry.get(key):
                row[key] = entry[key]
        row["blockers"] = blockers(row)
        items.append(row)
    counts = {}
    for row in items:
        counts[row["class"]] = counts.get(row["class"], 0) + 1
    return {"repository": repository, "deployed_revision": deployed, "counts": counts, "items": items}


def blockers(row):
    """Why this row cannot be closed. Empty only for a complete, reviewed closure proposal."""
    reasons = []
    if row["class"] not in CLOSABLE:
        reasons.append(f"class is {row['class']}")
    if not row.get("comment"):
        reasons.append("no closing comment")
    if not row.get("evidence"):
        reasons.append("no evidence")
    if row.get("residual") and not row.get("successor"):
        reasons.append("residual requirements have no successor")
    if row.get("confidence") == "low":
        reasons.append("low confidence")
    if any(t["phase"] in OPEN_PHASES for t in row["assignments"]):
        reasons.append("an assignment is still open")
    if row["class"] == "ready_for_closure" and any(p["state"] == "open" for p in row["pulls"]):
        reasons.append("a related pull request is open")
    return reasons


def make_plan(report, numbers):
    rows = {row["number"]: row for row in report["items"]}
    actions = []
    for number in sorted(set(numbers)):
        row = rows.get(number)
        if not row:
            raise ReportError(f"#{number} is not open")
        if row["blockers"]:
            raise ReportError(f"#{number} is not ready: {'; '.join(row['blockers'])}")
        actions.append({"number": number, "kind": row["kind"], "reason": CLOSABLE[row["class"]],
                        "updated_at": row["updated_at"], "comment": row["comment"]})
    if not actions:
        raise ReportError("choose at least one item")
    body = {"repository": report["repository"], "actions": actions}
    return dict(body, digest=_digest(body))


def close(github, plan, approval, receipt_path):
    body = {"repository": plan["repository"], "actions": plan["actions"]}
    if plan.get("digest") != _digest(body) or approval != plan["digest"]:
        raise ReportError("approval does not match this exact plan")
    if plan["repository"].lower() != github.repo.lower():
        raise ReportError("the plan is for another repository")
    path = Path(receipt_path)
    receipt = json.loads(path.read_text()) if path.exists() else {"digest": plan["digest"], "items": {}}
    if receipt["digest"] != plan["digest"]:
        raise ReportError("the receipt belongs to another plan")

    def save():
        _write(path, receipt)

    # Check every item before the first write, so a stale batch changes nothing.
    pending = []
    for action in plan["actions"]:
        number = str(action["number"])
        done = receipt["items"].get(number, {})
        if done.get("closed"):
            continue
        live = github.item(action["number"])
        if live["state"] == "closed":
            raise ReportError(f"#{number} was closed by someone else")
        # Our own comment, from an interrupted run, is the one change allowed.
        if not done.get("commented") and live["updated_at"] != action["updated_at"]:
            raise ReportError(f"#{number} changed after review; assess it again")
        pending.append((number, action, done))
    for number, action, done in pending:
        if not done.get("commented"):
            github.comment(action["number"], action["comment"])
            receipt["items"][number] = done = {"commented": True}
            save()
        github.close(action["number"], action["reason"])
        if github.item(action["number"])["state"] != "closed":
            raise ReportError(f"#{number} is not shown closed")
        done["closed"] = True
        save()
    return receipt


def _write(path, value, text=None):
    """Owner-only, and never inside a Git checkout: registers and reports can hold private findings."""
    path = Path(path).resolve()
    if any((parent / ".git").exists() for parent in path.parents):
        raise ReportError(f"refusing to write {path.name} inside a Git checkout")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(text if text is not None else json.dumps(value, indent=2) + "\n")
    os.replace(temporary, path)


def markdown(report):
    lines = [f"# Closure readiness: {report['repository']}", "",
             f"Deployed revision: {report['deployed_revision'] or 'not given'}", ""]
    lines += [f"- {name}: {count}" for name, count in sorted(report["counts"].items())]
    for name in CLASSES:
        rows = [r for r in report["items"] if r["class"] == name]
        if not rows:
            continue
        lines += ["", f"## {name}", ""]
        for row in rows:
            pulls = ", ".join(f"#{p['number']} {p['state']}" + {True: " deployed", False: " not deployed"}.get(
                p["deployed"], "") for p in row["pulls"])
            lines.append(f"- #{row['number']} {row['title']}" + (f" ({pulls})" if pulls else ""))
            for label, key in (("Evidence", "evidence"), ("Remaining", "residual")):
                if row.get(key):
                    lines.append(f"  - {label}: {'; '.join(row[key])}")
            if row.get("successor"):
                lines.append("  - Successor: " + ", ".join(f"#{n}" for n in row["successor"]))
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--gh", default="gh")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("report", "plan"):
        sub = commands.add_parser(name)
        sub.add_argument("--register", help="private JSON list of reviewed dispositions")
        sub.add_argument("--store", help="orchestration store, read only")
        sub.add_argument("--checkout", help="clone used to test whether merges are deployed")
        sub.add_argument("--deployed-revision")
        sub.add_argument("--out", required=True)
        if name == "report":
            sub.add_argument("--markdown")
        else:
            sub.add_argument("--item", type=int, action="append", required=True)
    sub = commands.add_parser("close")
    sub.add_argument("--plan", required=True)
    sub.add_argument("--approve", required=True, help="digest printed by plan")
    sub.add_argument("--receipt", required=True)
    args = parser.parse_args(argv)
    try:
        github = GitHub(args.repo, args.gh)
        if args.command == "close":
            receipt = close(github, json.loads(Path(args.plan).read_text()), args.approve, args.receipt)
            print(json.dumps(receipt))
            return 0
        report = build_report(github, args.repo, load_register(args.register), store=args.store,
                              checkout=args.checkout, deployed=args.deployed_revision)
        if args.command == "report":
            _write(args.out, report)
            if args.markdown:
                _write(args.markdown, None, markdown(report))
            print(json.dumps(report["counts"]))
        else:
            plan = make_plan(report, args.item)
            _write(args.out, plan)
            print(json.dumps({"digest": plan["digest"], "items": [a["number"] for a in plan["actions"]]}))
        return 0
    except (ReportError, OSError, ValueError, sqlite3.Error) as error:
        print(json.dumps({"ok": False, "error": str(error)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
