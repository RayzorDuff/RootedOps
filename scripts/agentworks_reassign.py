#!/usr/bin/env python3
"""Move a task's uncommitted and unpublished work, in every repository, to another worker account (#344, #212).

Run as root. It needs no help from the source worker's model, so it works when that worker has no allowance
left. For each repository it drives ``ai_manual_task_recovery.py`` as the account that owns each step:
checkpoint and publish as the source, then provision as the destination. Source workspaces are only read
(plus a ``refs/rootedops/`` snapshot), so they remain as evidence. Without ``--apply`` it only reports.

    sudo python3 /var/lib/agentworks/current/scripts/agentworks_reassign.py SPEC.json [--apply]

Run the deployed copy: the accounts it switches to cannot read the operator's checkout.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
RECOVERY = "ai_manual_task_recovery.py"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{2,60}")


class ReassignError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ReassignError(message)


def load_spec(path, accounts=pwd.getpwnam):
    spec = json.loads(Path(path).read_text(encoding="utf-8"))
    for key in ("task_id", "operator", "approval_ref", "from_account", "to_account", "harness", "session_id",
                "session_status", "destination_root", "workspaces"):
        require(spec.get(key), f"the specification needs {key}")
    require(NAME.fullmatch(spec["task_id"]), "task_id must be a lowercase slug")
    require(spec["from_account"] != spec["to_account"], "source and destination accounts must differ")
    for key in ("operator", "from_account", "to_account"):
        require(accounts(spec[key]).pw_uid != 0, f"{key} may not be root")
    home = accounts(spec["to_account"]).pw_dir
    root = os.path.normpath(spec["destination_root"])
    require(root == spec["destination_root"] and root.startswith(home.rstrip("/") + "/"),
            "destination_root must be a directory inside the destination account's home")
    names = [os.path.basename(os.path.normpath(w["path"])) for w in spec["workspaces"]]
    require(len(set(names)) == len(names), "workspace directory names must differ")
    return spec


class Reassignment:
    def __init__(self, spec, *, runner=subprocess.run, accounts=pwd.getpwnam, scripts=HERE, now=None,
                 broker="/usr/local/bin/rootedops-github"):
        self.spec, self.run, self.accounts, self.scripts, self.broker = spec, runner, accounts, Path(scripts), broker
        self.now = now or dt.datetime.now(dt.timezone.utc)

    def as_user(self, name, argv, *, cwd="/", stdin=None):
        entry = self.accounts(name)
        environment = [f"HOME={entry.pw_dir}", f"USER={name}", f"LOGNAME={name}", "PATH=/usr/local/bin:/usr/bin:/bin",
                       "PYTHONDONTWRITEBYTECODE=1", "GIT_TERMINAL_PROMPT=0"]
        return self.run(["runuser", "-u", name, "--", "env", "-i", *environment, *argv], capture_output=True,
                        text=True, check=False, cwd=cwd, input=stdin)

    def recovery(self, account, args, cwd):
        done = self.as_user(account, [sys.executable, "-B", str(self.scripts / RECOVERY), *args], cwd=cwd)
        try:
            out = json.loads(done.stdout)
        except ValueError:
            raise ReassignError(f"{args[0]} as {account} failed: {(done.stderr or done.stdout)[-500:]}") from None
        if done.returncode:
            error = out.get("error", out)
            raise ReassignError(f"{args[0]} as {account}: {error.get('code')}: {error.get('detail')} "
                                f"{json.dumps(error.get('facts', {}))[:600]}")
        return out

    def private(self, account, name, text):
        """Write a file only that account can read, as that account."""
        path = f"{self.accounts(account).pw_dir}/.local/state/rootedops/reassign/{self.spec['task_id']}/{name}"
        done = self.as_user(account, ["sh", "-c", 'umask 077; mkdir -p "$(dirname "$1")" && cat > "$1"', "sh", path],
                            stdin=text)
        require(done.returncode == 0, f"writing {name} for {account} failed: {done.stderr[-300:]}")
        return path

    def authorization(self, name, action, destination=False):
        auth = {"kind": "rootedops.recovery_authorization",
                "authorization_id": f"reassign-{self.spec['task_id']}-{name}-{action}",
                "operator": self.spec["operator"], "approval_ref": self.spec["approval_ref"],
                "task_id": self.spec["task_id"], "linux_account": self.spec["from_account"],
                "expires_at": (self.now + dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "actions": [action]}
        if destination:
            auth["destination_account"] = self.spec["to_account"]
            if self.spec.get("git_identity"):
                auth["local_git_identity"] = self.spec["git_identity"]
        return auth

    def source_args(self, item, name):
        spec = self.spec
        args = ["--workspace", item["path"], "--task-id", spec["task_id"], "--harness", spec["harness"],
                "--session-id", spec["session_id"], "--session-status", spec["session_status"],
                "--recovery-branch", f"recovery/{spec['task_id']}-{name}".lower()]
        for flag, key in (("--include-untracked", "include_untracked"), ("--leave-untracked", "leave_untracked"),
                          ("--leave-tracked", "leave_tracked")):
            for value in item.get(key, []):
                args += [flag, value]
        for value in spec.get("remaining", []):
            args += ["--remaining", value]
        return args

    def plan(self):
        """Read-only. Every repository must pass before anything is changed in any of them."""
        out, problems = [], []
        for item in self.spec["workspaces"]:
            name = os.path.basename(os.path.normpath(item["path"]))
            try:
                found = self.recovery(self.spec["from_account"], ["plan", *self.source_args(item, name)],
                                      item["path"])
                require(not found["blockers"], f"blocked: {found['blockers']}")
                out.append({"name": name, "repository": found["repository"], "branch": found["branch"],
                            "head": found["head_rev"], "unpublished": found["unpublished_commits"],
                            "destination": f"{self.spec['destination_root']}/{name}"})
            except ReassignError as exc:
                problems.append(f"{name}: {exc}")
        require(not problems, "; ".join(problems))
        return out

    def grant(self, repositories):
        """Give the destination its own bounded assignment before it clones anything."""
        args = [self.broker, "grant", f"{self.spec['task_id']}-{self.spec['to_account']}",
                "--account", self.spec["to_account"], "--workspace", self.spec["destination_root"],
                "--task", self.spec["task_id"], "--pending-session", "--apply"]
        for repository in repositories:
            args += ["--repository", f"{repository.removeprefix('github.com/')}=develop"]
        done = self.as_user(self.spec["operator"], args)
        require(done.returncode == 0, f"the credential broker refused the destination: {done.stdout[-400:]}")

    def apply(self):
        spec, source, target = self.spec, self.spec["from_account"], self.spec["to_account"]
        planned = self.plan()
        receipts = []
        for item, facts in zip(spec["workspaces"], planned):
            name = facts["name"]
            auth = self.private(source, f"{name}-publish.json", json.dumps(self.authorization(name, "publish")))
            saved = self.recovery(source, ["checkpoint", *self.source_args(item, name), "--settle-seconds",
                                           str(spec.get("settle_seconds", 15)), "--min-idle-seconds",
                                           str(spec.get("min_idle_seconds", 120)), "--apply"], item["path"])
            published = self.recovery(source, ["publish", "--receipt", saved["receipt_path"], "--authorization",
                                               auth, "--apply"], item["path"])
            receipts.append((facts, saved["receipt_path"], published))
        # Every checkpoint is published before the source loses access and the destination gains it.
        if spec.get("source_assignment"):
            done = self.as_user(spec["operator"], [self.broker, "suspend", spec["source_assignment"]])
            require(done.returncode == 0, f"suspending the source assignment failed: {done.stdout[-300:]}")
        if spec.get("grant", True):
            self.grant([facts["repository"] for facts, _, _ in receipts])
        made = self.as_user(target, ["mkdir", "-p", spec["destination_root"]])
        require(made.returncode == 0, f"creating the destination failed: {made.stderr[-300:]}")
        results = []
        for facts, receipt_path, _ in receipts:
            name = facts["name"]
            read = self.as_user(source, ["cat", receipt_path])
            require(read.returncode == 0, "the published receipt cannot be read back")
            receipt = self.private(target, f"{name}-receipt.json", read.stdout)
            auth = self.private(target, f"{name}-provision.json",
                                json.dumps(self.authorization(name, "provision", destination=True)))
            args = ["provision", "--receipt", receipt, "--destination", facts["destination"], "--branch",
                    f"continue/{spec['task_id']}-{name}".lower(), "--authorization", auth, "--apply"]
            if spec.get("git_identity"):
                args += ["--git-identity", spec["git_identity"]]
            done = self.recovery(target, args, spec["destination_root"])
            results.append(dict(facts, branch=f"continue/{spec['task_id']}-{name}".lower(), head=done["head_rev"],
                                source_receipt=receipt_path, continuation=done["continuation"]))
        return {"ok": True, "task_id": spec["task_id"], "from": source, "to": target, "repositories": results,
                "source_workspaces": "unchanged and retained; retire them only after verifying the continuation",
                "next": "continue the conversation: agentworks_omnigent.py continue "
                        f"{spec['session_id']} --host-id <destination host> --workspace <destination> --apply"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("spec")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        if os.geteuid() != 0:
            raise ReassignError("run as root; each step runs under the account that owns it")
        task = Reassignment(load_spec(args.spec))
        out = task.apply() if args.apply else {"ok": True, "dry_run": True, "repositories": task.plan()}
    except (ReassignError, OSError, ValueError, KeyError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
