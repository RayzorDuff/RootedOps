#!/usr/bin/env python3
"""Which identity does this account's Omnigent login act as, and is that safe for its role (#368, #335)?

Run as the account being checked. It asks the server only who the stored login is (``GET /v1/me``): it never
lists, searches or reads a conversation, and it prints no credential.

    python3 scripts/agentworks_isolation.py check --server https://omnigent.example.net --role worker \
        --policy config/agentworks/isolation.example.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "docker/omnigent/enforcement"))
import agentworks_memory as memory  # noqa: E402
import agentworks_omnigent as omni  # noqa: E402
import rootedops_isolation as isolation  # noqa: E402

ROLES = ("worker", "chat")
WORKSPACES = "omnigent-workspaces/managed"


def whoami(server: str, paths) -> dict:
    token = memory.token_for(server, paths)
    if not token:
        raise memory.MemoryError_(f"this account has no login for {server}")
    return omni.Api(server, token).call("GET", "/me")


def leftovers(paths) -> dict:
    """What an earlier, wider login may have left on this account. Names and counts only."""
    scopes = paths.state / "scopes"
    managed = paths.home / WORKSPACES
    listing = lambda folder: sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []
    return {"search_indexes": listing(scopes), "development_workspaces": len(listing(managed))}


def evaluate(role: str, who: dict, policy: dict | None, found: dict) -> tuple[list[str], list[str]]:
    """(problems that make the account unsafe for the role, things the operator must still look at)."""
    problems, notes = [], []
    user = who.get("user_id")
    folded = (user or "").casefold()
    named = lambda key: folded in {n.casefold() for n in policy[key]}
    if not user:
        problems.append("the server does not identify this login")
    if role == "worker":
        if who.get("is_admin") is not False:
            problems.append("a worker identity must not be an administrator")
        if policy is None:
            notes.append("no policy given: whether this identity belongs to the operator was not checked")
        elif user and named("operators"):
            problems.append("this account is signed in as an operator")
        elif user and not named("workers"):
            problems.append("this identity is not listed as a worker in the policy")
        if found["search_indexes"]:
            notes.append("search indexes exist: any built with an earlier login hold that login's conversations; "
                         "delete them and run agentworks-memory sync")
    else:
        if found["development_workspaces"]:
            problems.append("an account that runs development work must not hold the operator's login")
        if policy is not None and user and not named("operators"):
            problems.append("a chat account for the operator signs in as an operator")
    return problems, notes


def main(argv=None, *, identify=whoami):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="as the account: is its login safe for its role")
    check.add_argument("--server", required=True)
    check.add_argument("--role", required=True, choices=ROLES)
    check.add_argument("--policy", type=Path, help="the isolation policy the server enforces")
    args = parser.parse_args(argv)
    try:
        paths = memory.Paths()
        policy = isolation.load_policy(args.policy) if args.policy else None
        found = leftovers(paths)
        who = identify(args.server, paths)
        problems, notes = evaluate(args.role, who, policy, found)
    except (memory.MemoryError_, omni.OmnigentError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "problems": [str(exc)]}, indent=2))
        return 1
    print(json.dumps({"ok": not problems, "role": args.role, "identity": who.get("user_id"),
                      "administrator": who.get("is_admin"), "problems": problems, "notes": notes,
                      "left_on_this_account": found,
                      "not_checked": "copies of another login elsewhere on the account; rotate the cookie secret"},
                     indent=2))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
