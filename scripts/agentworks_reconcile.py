#!/usr/bin/env python3
"""Read-only reconciliation of sessions, processes, assignments, credentials and admissions (#216).

These are different things and are reported separately: a native Omnigent session, a running execution, an
operator-approved assignment, a live broker credential, a durable task and a capacity admission. An assignment or
lease is not a running worker, a drained task store does not prove native execution stopped, and a healthy
assignment without a process is not a fault. Nothing is revoked, released, stopped or deleted here: each finding
names what the operator may decide to do.

Run as the Linode operator. ``--token-file`` adds native session state; without it sessions are ``unknown``.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import urllib.parse

HERE = Path(__file__).resolve().parent
KIND = "rootedops.agentworks_reconciliation"
OPEN = ("active", "suspended")


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _within(path, root):
    return bool(path and root) and (path == root or path.startswith(root.rstrip("/") + "/"))


def runs(execution, item):
    session = item.get("session_id")
    if session and (execution.get("session_id") == session
                    or execution.get("codex_key") == hashlib.sha256(session.encode()).hexdigest()[:32]):
        return True
    return _within(execution.get("workspace"), item.get("workspace"))


def finding(code, severity, detail, remediation, **facts):
    return {"code": code, "severity": severity, "detail": detail, "remediation": remediation, **facts}


def reconcile(assignments, leases, capacity_report, sessions, drain=None):
    """``sessions`` maps session ID to ``present``, ``archived`` or ``not_found``; an absent ID is unknown."""
    observation = (capacity_report or {}).get("observation") or {}
    processes = observation.get("processes") or {}
    known = bool(processes.get("complete")) and not (capacity_report or {}).get("telemetry_problems")
    executions = processes.get("executions", [])
    admissions = {r["id"]: r for r in (capacity_report or {}).get("admissions", [])}
    leased = {l["assignment"] for l in leases or []}
    ids = {a["id"]: a for a in assignments}
    rows, findings, claimed = [], [], []

    sessions_of = {}
    for item in assignments:
        if item["state"] in OPEN and item.get("session_id"):
            sessions_of.setdefault(item["session_id"], []).append(item["id"])
    for session, holders in sorted(sessions_of.items()):
        if len(holders) > 1:
            findings.append(finding("session_bound_twice", "conflict", "one session holds two open assignments",
                                    "inspect both, then revoke the one that is not in use", session=session,
                                    assignments=holders))

    for item in assignments:
        mine = [e for e in executions if runs(e, item)]
        claimed += mine
        is_open = item["state"] in OPEN
        if not is_open and not mine and item["id"] not in leased:
            continue
        session = "none" if not item.get("session_id") else (sessions or {}).get(item["session_id"], "unknown")
        execution = "observed" if mine else "not_observed" if known else "unknown"
        row = {"assignment": item["id"], "account": item["account"], "assignment_state": item["state"],
               "session_id": item.get("session_id"), "native_session": session, "execution": execution,
               "credential": "live" if item["id"] in leased else "none",
               "admission": (admissions.get(item["id"]) or {}).get("state", "none"),
               "expires_at": item.get("expires_at"), "workspace": item.get("workspace"),
               "workspace_work": "unverified", "findings": []}
        add = row["findings"].append
        if not is_open and mine:
            add(finding("execution_outlives_access", "attention", "the assignment ended but processes remain",
                        "stop the session in Omnigent; keep the workspace until its work is published"))
        if not is_open and item["id"] in leased:
            add(finding("credential_outlives_assignment", "conflict", "a live token exists for an ended assignment",
                        "rootedops-github health; revocation is retried automatically"))
        if is_open and session == "not_found":
            add(finding("session_gone_access_open", "attention",
                        "the bound session is deleted, or not visible to this token",
                        f"confirm in Omnigent, then rootedops-github end-session {item.get('session_id')}"))
        if is_open and session == "archived":
            add(finding("archived_access_open", "notice", "an archived session still holds access; it ends on Archive only with lifecycle.archive on",
                        f"after its work is published: rootedops-github revoke {item['id']}"))
        if item["state"] == "active" and session == "none" and execution == "not_observed":
            add(finding("unbound", "notice", "no session is bound and nothing runs",
                        f"if the launch was abandoned: rootedops-github revoke {item['id']}"))
        if is_open and item.get("session_id") and session != "not_found" and execution == "not_observed":
            add(finding("idle_or_stopped", "info", "access is open and no process runs; this consumes no capacity",
                        "none; it expires on its own"))
        if execution == "unknown":
            add(finding("execution_unknown", "attention", "processes could not be fully inspected",
                        "check rootedops-github capacity on the host"))
        rows.append(row)

    for execution in executions:
        if execution not in claimed:
            findings.append(finding("unattributed_execution", "attention",
                                    "processes run with no assignment; they still consume host capacity",
                                    "identify the session in Omnigent; do not assume it is abandoned",
                                    account=execution["account"], session=execution.get("session_id"),
                                    workspace=execution.get("workspace")))
    for admission_id, admission in sorted(admissions.items()):
        if admission_id not in ids and admission["state"] == "reserved":
            findings.append(finding("admission_without_assignment", "notice",
                                    "capacity is reserved for a launch that has no assignment yet",
                                    f"if that launch failed: rootedops-github release-admission {admission_id}",
                                    admission=admission_id))
    if drain is not None and drain.get("drained") and executions:
        findings.append(finding("drained_store_with_executions", "notice",
                                "the task store is drained while native processes run",
                                "the store only lists work started through it", executions=len(executions)))
    for task in (drain or {}).get("active", []):
        if task["state"] == "cancelled_unconfirmed":
            findings.append(finding("cancelled_task_unconfirmed", "attention",
                                    "a cancelled task's session has not been seen to stop",
                                    f"stop it, then ai_worker_orchestration.py confirm-stopped {task['task_id']}",
                                    task=task["task_id"]))
    every = findings + [f for r in rows for f in r["findings"]]
    return {"kind": KIND, "read_only": True,
            "complete": {"processes": known, "sessions": sessions is not None, "orchestration": drain is not None},
            "summary": {"open_assignments": sum(a["state"] in OPEN for a in assignments),
                        "executions_observed": len(executions),
                        "open_assignments_executing": sum(r["execution"] == "observed" and
                                                          r["assignment_state"] in OPEN for r in rows),
                        "live_credentials": len(leased),
                        "live_admissions": len(admissions),
                        "findings": {s: sum(f["severity"] == s for f in every)
                                     for s in ("conflict", "attention", "notice", "info")}},
            "assignments": rows, "findings": findings}


def session_states(api, session_ids, stop):
    """Read-only lookups. A failure other than 404 leaves the session unknown."""
    found = {}
    for session in sorted(set(session_ids)):
        try:
            info = api.get(f"/v1/sessions/{urllib.parse.quote(session, safe='')}"
                           "?include_items=false&include_live_status=false")
            found[session] = "archived" if info.get("archived") is True else "present"
        except stop as exc:
            if "HTTP 404" in str(exc):
                found[session] = "not_found"
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--token-file", help="operator device-grant token, to read native session state")
    parser.add_argument("--orchestration-db", type=Path, help="task store (default: the operator's)")
    args = parser.parse_args(argv)
    smoke = _load("omnigent_cli_smoke", "omnigent_cli_smoke.py")
    try:
        listing = smoke.broker("list")["assignments"]
        leases = smoke.broker("leases")["leases"]
        try:
            report = smoke.broker("capacity")
        except smoke.Stop:
            report = None  # a broker older than 0.1.5: executions are then unknown
        sessions = None
        if args.token_file:
            api = smoke.API(smoke.private_token(args.token_file))
            sessions = session_states(api, [a["session_id"] for a in listing
                                            if a.get("session_id") and a["state"] in OPEN], smoke.Stop)
        orch = _load("ai_worker_orchestration", "ai_worker_orchestration.py")
        db = args.orchestration_db or orch.DEFAULT_DB
        drain = None
        if db.is_file():
            store = orch.Store(db, create=False)
            try:
                drain = orch.drain_status(store)
            finally:
                store.close()
    except (smoke.Stop, KeyError, ValueError, OSError) as exc:
        print("STOP:", exc if isinstance(exc, smoke.Stop) else type(exc).__name__, file=sys.stderr)
        return 1
    print(json.dumps(reconcile(listing, leases, report, sessions, drain), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
