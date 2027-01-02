#!/usr/bin/python3 -I
"""Repository-scoped GitHub App credential broker for native workers (RootedOps #317).

Runs as root and is the only holder of the App private key. It listens on a
Unix socket, identifies each caller by the kernel's peer credentials, and mints
a short-lived installation token for one repository of one authorized
assignment. Operators authorize repositories and assignments; workers can only
ask for the credential of the assignment they are standing in.

Isolation: assignments are told apart by workspace directory and Omnigent
session ID, read from the calling process. That stops one session picking up
another's credentials by accident. It is not a boundary against a hostile
process running under the same Linux account.
"""
import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import signal
import socket
import socketserver
import sqlite3
import struct
import stat
import sys
import threading
import time
import types

_HERE = Path(__file__).resolve().parent


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, _HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


app = _load("omnigent_gh_access", "omnigent_gh_access.py")  # JWT, API, scope and key checks
launching = _load("omnigent_github_launch", "omnigent_github_launch.py")  # operator-approved UI launches
capacity = _load("agentworks_capacity", "agentworks_capacity.py")  # shared-host admission
admitting = _load("agentworks_admission", "agentworks_admission.py")  # configuration checks and activation
sessions = _load("agentworks_sessions", "agentworks_sessions.py")  # ownership of worker processes
Refused = app.Refused

CONFIG = Path("/etc/rootedops/github-broker/config.json")
SOCKET = "/run/rootedops-github-broker/broker.sock"
STATE_DB = "broker.sqlite3"
TOKEN_LIFETIME = 3600       # GitHub's upper bound for an installation token
REPOSITORY = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
BASE = {"metadata": "read", "contents": "read", "issues": "read", "pull_requests": "read",
        "checks": "read", "actions": "read"}
CAPABILITIES = {"read": {}, "contents": {"contents": "write"}, "pulls": {"pull_requests": "write"},
                # Changing .github/workflows/ needs its own App permission as well as contents write.
                "workflows": {"contents": "write", "workflows": "write"},
                "issues": {"issues": "write"}, "checks": {"checks": "write"}, "actions": {"actions": "write"}}
ALIASES = {"develop": ("contents", "pulls"), "review": ("pulls", "checks")}
MAX_HOURS = 72
REVOKE_RETRY = 60           # between attempts at a token revocation GitHub has not confirmed
RENEW_MARGIN = 600          # hand out only tokens with more than ten minutes left
ADMIN_OPS = ("authorize-repo", "withdraw-repo", "deauthorize-repo", "assign", "grant", "bind", "suspend", "resume",
             "revoke", "list",
             "leases", "health", "export-policy", "import-policy", "audit", "hold-launches", "resume-launches", "capacity", "admit",
             "release-admission",
             "check-approval", "end-session", "requests", "clear-request", "ping", "lifecycle", "end-execution")
WORKER_OPS = ("credential", "erase", "context", "workspace-state")

SCHEMA = """
CREATE TABLE IF NOT EXISTS repositories (name TEXT PRIMARY KEY, record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS assignments (id TEXT PRIMARY KEY, account TEXT NOT NULL, state TEXT NOT NULL,
  record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS admissions (id TEXT PRIMARY KEY, record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, event TEXT NOT NULL,
  detail TEXT NOT NULL);
"""


def require(condition, message):
    if not condition:
        raise Refused(message)


def capabilities(names):
    out = set()
    for name in names or []:
        expanded = ALIASES.get(name, (name,))
        require(all(c in CAPABILITIES for c in expanded), f"Unknown capability profile: {name}")
        out.update(expanded)
    out.add("read")
    return sorted(out)


def permissions_for(caps):
    permissions = dict(BASE)
    for cap in caps:
        permissions.update(CAPABILITIES[cap])
    return permissions


def missing_permissions(permissions, granted):
    return sorted(f"{k}:{v}" for k, v in permissions.items()
                  if granted.get(k) not in (("write",) if v == "write" else ("read", "write")))


def within(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def iso(timestamp):
    return dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


SESSION_KEYS = ("OMNIGENT_TERMINAL_LAUNCH_SESSION_ID", "OMNIGENT_RUNNER_PRIMARY_SESSION_ID",
                "OMNIGENT_SESSION_ID", "CODEX_HOME")
WORKSPACE_KEY = "ROOTEDOPS_GH_WORKSPACE"  # set by the host launcher to the session's own workspace


def machine_id():
    try:
        return hashlib.sha256(Path("/etc/machine-id").read_bytes().strip()).hexdigest()
    except OSError:
        return "unknown"


def read_process(pid):
    """Working directory and the few session variables of a connected peer."""
    keys = (*SESSION_KEYS, WORKSPACE_KEY)
    cwd = os.readlink(f"/proc/{pid}/cwd")
    raw = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    env = dict(item.decode("utf-8", "replace").split("=", 1) for item in raw if b"=" in item)
    return cwd, {k: env[k] for k in keys if env.get(k)}


def codex_home_key(session_id):
    # Omnigent 0.24.0 keeps each Codex session under ~/.omnigent/codex-native/<sha256(session)[:32]>/.
    return hashlib.sha256(session_id.encode()).hexdigest()[:32]


def matches_session(evidence, session_id):
    if session_id in (evidence.get("OMNIGENT_TERMINAL_LAUNCH_SESSION_ID"),
                      evidence.get("OMNIGENT_RUNNER_PRIMARY_SESSION_ID"), evidence.get("OMNIGENT_SESSION_ID")):
        return True
    return codex_home_key(session_id) in (evidence.get("CODEX_HOME") or "").split("/")


class Broker:
    def __init__(self, config, *, api=None, sign=None, clock=time.time, accounts=None, home_of=None,
                 process=read_process, machine=None, sample=None, host=None):
        self.config = config
        self.api = api or app.api
        self.clock = clock
        self.process = process
        self.sample = sample            # stand-in host telemetry for tests
        self.host = host or sessions.Host()
        self.retiring = threading.Lock()  # one pass over pending retirements at a time
        self.admission = config.get("admission")  # absent: capacity is reported, nothing is enforced
        self.launch_sample = None
        self.sign = sign or (lambda: app.jwt(config["app_id"], app.trusted_key(Path(config["private_key"]))))
        workers = config["worker_accounts"]
        operators = config.get("operator_accounts", [])
        require(workers and not set(workers) & set(operators), "A worker account cannot also be an operator")
        uid = (lambda name: pwd.getpwnam(name).pw_uid) if accounts is None else accounts.__getitem__
        self.workers = {uid(name): name for name in workers}
        self.operators = {0} | {uid(name) for name in operators}
        require(len(self.workers) == len(workers), "Workers must have distinct UIDs")
        self.home_of = home_of or (lambda name: pwd.getpwnam(name).pw_dir)
        state = Path(config["state_dir"])
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        old = os.umask(0o077)
        try:
            self.db = sqlite3.connect(state / STATE_DB, check_same_thread=False, isolation_level=None)
        finally:
            os.umask(old)
        self.db.executescript(SCHEMA)
        self.run_dir = Path(config["run_dir"])
        self.run_dir.mkdir(parents=True, exist_ok=True, mode=0o755)
        self.lock = threading.RLock()
        self.actor = None           # operator UID of the request being served
        self.tokens = {}            # (assignment, repo) -> (token, expires)
        self.unrevoked = []         # (token, expires) whose revocation GitHub has not confirmed
        self.unrevoked_of = {}      # token -> the assignment it was issued to
        self.retry_at = 0
        self.revoke_leftovers()
        self.refuse_moved_state(machine or machine_id())
        self.launcher = (launching.Launch(self, types.SimpleNamespace(**globals()), config["launch"])
                         if config.get("launch") else None)

    def refuse_moved_state(self, machine):
        """Assignments never travel: state copied or restored to another machine is ended."""
        row = self.db.execute("SELECT value FROM meta WHERE key='machine'").fetchone()
        if row and row[0] != machine:
            for item in self.assignments():
                if item["state"] in ("active", "suspended"):
                    self.end(item, "revoked", "state restored from another machine")
            for entry in self.admissions():  # capacity of another machine means nothing here
                self.settle(entry, "released", "state restored from another machine")
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('machine', ?)", (machine,))

    # ------------------------------------------------------------- records

    def audit(self, event, **detail):
        """Metadata only; no caller passes a token or key here."""
        line = json.dumps(detail, sort_keys=True)
        self.db.execute("INSERT INTO audit (at, event, detail) VALUES (?,?,?)", (iso(self.clock()), event, line))
        print(f"audit {event} {line}", file=sys.stderr, flush=True)

    def repositories(self):
        return {n: json.loads(r) for n, r in self.db.execute("SELECT name, record FROM repositories")}

    def assignment(self, assignment_id):
        row = self.db.execute("SELECT record, state FROM assignments WHERE id=?", (assignment_id,)).fetchone()
        require(row, "No such assignment")
        return dict(json.loads(row[0]), state=row[1])

    def assignments(self, *, state=None):
        rows = self.db.execute("SELECT record, state FROM assignments ORDER BY id")
        return [dict(json.loads(r), state=s) for r, s in rows if state is None or s == state]

    def save(self, record, state):
        body = {k: v for k, v in record.items() if k != "state"}
        self.db.execute("INSERT OR REPLACE INTO assignments VALUES (?,?,?,?)",
                        (record["id"], record["account"], state, json.dumps(body, sort_keys=True)))

    # ------------------------------------------------------ host capacity (#216)

    def admission_state(self):
        if self.admission is None:
            return "off"
        return "invalid" if admitting.problems({"admission": self.admission}, capacity) else "enforced"

    def capacity_policy(self):
        require(self.admission is None or isinstance(self.admission, dict),
                'The "admission" setting is invalid; run: rootedops-github check-config')
        try:
            return capacity.load_policy((self.admission or {}).get("policy"))
        except capacity.CapacityError as exc:  # a bad policy refuses launches, never credentials
            raise Refused(str(exc)) from None

    def observe(self):
        """A read-only sample of this machine. It sleeps briefly, so callers take it before the lock."""
        policy = self.capacity_policy()
        accounts = {uid: name for uid, name in self.workers.items()}
        if self.sample:
            return self.sample(accounts, policy)
        return capacity.observe(accounts, policy["disk_paths"],
                                sample_seconds=policy["observation"]["sample_seconds"], clock=self.clock)

    def admissions(self, *, live=True):
        rows = [json.loads(r) for (r,) in self.db.execute("SELECT record FROM admissions ORDER BY id")]
        return [r for r in rows if not live or r["state"] in capacity.LIVE]

    def store_admission(self, row):
        self.db.execute("INSERT OR REPLACE INTO admissions VALUES (?,?)", (row["id"], json.dumps(row, sort_keys=True)))

    def settle(self, row, state, reason):
        row["state"] = state
        if state == "started":
            row["started_at"] = row.get("started_at") or self.clock()
        else:
            row["released_at"], row["release_reason"] = self.clock(), reason
        self.store_admission(row)
        self.audit("admission_" + state, admission=row["id"], reason=reason)

    def admission_row(self, admission_id):
        return next((r for r in self.admissions() if r["id"] == admission_id), None)

    def reconciled_admissions(self, observation, policy, *, persist):
        """Live admissions as the evidence now supports them; only ``persist`` records the changes."""
        states = {i["id"]: i["state"] for i in self.assignments()}
        rows = {r["id"]: r for r in self.admissions()}
        changes = capacity.reconcile(rows.values(), observation, states, policy, self.clock())
        for admission_id, state, reason in changes:
            row = rows[admission_id]
            if persist:
                self.settle(row, state, reason)
            else:
                row["state"] = state
                if state == "started":
                    row["started_at"] = self.clock()
        return [r for r in rows.values() if r["state"] in capacity.LIVE], changes

    def capacity_report(self, observation=None, **_):
        """What is measured, what is admitted and what would be admitted now. Changes nothing."""
        policy = self.capacity_policy()
        observation = observation or self.observe()
        rows, changes = self.reconciled_admissions(observation, policy, persist=False)
        now = self.clock()
        return {"enforced": self.admission is not None, "hold": self.launch_hold(), "observed_at": iso(now),
                "observation": observation, "admissions": rows,
                "pending_changes": [{"id": i, "state": s, "reason": r} for i, s, r in changes],
                "pressure": ([] if capacity.telemetry_problems(observation, policy, now)
                             else capacity.pressure_reasons(observation, policy)),
                "telemetry_problems": capacity.telemetry_problems(observation, policy, now),
                "admissible_now": {name: capacity.admissible_now(observation, rows, policy, now, name)
                                   for name in sorted(self.workers.values())}}

    def launch_hold(self):
        row = self.db.execute("SELECT value FROM meta WHERE key='launch_hold'").fetchone()
        return row[0] if row else None

    def admit(self, requests=None, apply=False, observation=None, **_):
        """Decide, and with ``apply`` reserve, host capacity for a list of launches, atomically under the lock."""
        require(isinstance(requests, list) and 1 <= len(requests) <= 24, "Give 1-24 admission requests")
        require(type(apply) is bool, "Invalid apply flag")
        ids = [r.get("id") if isinstance(r, dict) else None for r in requests]
        require(len(set(ids)) == len(ids), "Admission IDs must be distinct")
        for request in requests:
            require(isinstance(request, dict) and request.get("account") in self.workers.values(),
                    "Each request names a configured worker account")
            workspace = request.get("workspace")
            require(workspace is None or (isinstance(workspace, str)
                                          and within(workspace, self.home_of(request["account"]))),
                    "The workspace must be inside the worker's home")
        policy = self.capacity_policy()
        observation = observation or self.observe()
        rows, _ = self.reconciled_admissions(observation, policy, persist=apply)
        now = self.clock()
        row = self.db.execute("SELECT value FROM meta WHERE key='admission_cooldown'").fetchone()
        decisions, admitted = capacity.plan_admissions(
            requests, observation, rows, policy, now, hold=self.launch_hold(),
            cooling_until=float(row[0]) if row else 0)
        if apply:
            for item in admitted:
                self.store_admission(item)
                self.audit("admission_reserved", admission=item["id"], account=item["account"],
                           workload=item["workload"])
            strained = {"cpu_pressure", "memory_pressure", "io_pressure", "swap_paging"}
            if any(strained & {r["code"] for r in d["reasons"]} for d in decisions):
                self.db.execute("INSERT OR REPLACE INTO meta VALUES ('admission_cooldown', ?)",
                                (str(now + policy["admission"]["cooldown_seconds"]),))
        return {"enforced": self.admission is not None, "applied": apply, "observed_at": iso(observation["observed_at"]),
                "decisions": decisions}

    def release_admission(self, id, reason="operator", **_):
        row = self.admission_row(id)
        if row:
            self.settle(row, "released", str(reason)[:300])
        return {"id": id, "released": bool(row)}

    # ------------------------------------------- session retirement (#212, #331)

    def lifecycle_settings(self):
        found = self.config.get("lifecycle")
        return {k: isinstance(found, dict) and found.get(k) is True for k in admitting.LIFECYCLE}

    def retirement(self, assignment_id):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (f"retirement:{assignment_id}",)).fetchone()
        return json.loads(row[0]) if row else None

    def save_retirement(self, record):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)",
                        (f"retirement:{record['assignment']}", json.dumps(record, sort_keys=True)))

    def retire(self, item, trigger):
        """Remember that this session is finished, until its processes and workspace are accounted for."""
        found = self.retirement(item["id"])
        # An archive or deletion after expiry asks for more than expiry did, so it is looked at again.
        if found is None or (found["trigger"] == "expired" and trigger != "expired"):
            self.save_retirement({"assignment": item["id"], "session_id": item["session_id"], "trigger": trigger,
                                  "at": iso(self.clock()), "execution": "pending"})

    def execution_target(self, item):
        """What identifies this assignment's processes now, leaving out anything another open one may own."""
        account = item["account"]
        others = [i for i in self.assignments() if i["id"] != item["id"] and i["account"] == account
                  and i["state"] in ("active", "suspended")]
        workspace = sessions.managed_workspace(item["workspace"], self.home_of(account))
        if any(within(o["workspace"], item["workspace"]) or within(item["workspace"], o["workspace"])
               for o in others):
            workspace = None
        session = item["session_id"]
        if any(o["session_id"] == session for o in others):
            session = None
        uid = next(u for u, name in self.workers.items() if name == account)
        return {"uid": uid, "session": session, "workspace": workspace,
                "other_sessions": sorted(o["session_id"] for o in others if o["session_id"]),
                "other_workspaces": [o["workspace"] for o in others]}

    def end_execution(self, id, apply=False, grace=10):
        """Preview or end one assignment's processes. Signals are sent without holding the broker lock."""
        require(type(apply) is bool, "Invalid apply flag")
        require(isinstance(grace, (int, float)) and 0 <= grace <= 60, "Grace must be 0-60 seconds")
        with self.lock:
            target = self.execution_target(self.assignment(id))

        def unchanged():
            with self.lock:
                return self.execution_target(self.assignment(id)) == target

        found = sessions.end(self.host, target, apply=apply, grace=grace, allowed=unchanged)
        with self.lock:
            if apply:
                self.audit("execution_ended", assignment=id, result=found["result"],
                           signalled=len(found["signalled"]))
            record = self.retirement(id)
            if record:
                self.save_retirement(dict(record, execution=found["result"], scanned_at=iso(self.clock())))
        return dict(found, assignment=id, managed_workspace=bool(target["workspace"]))

    def process_retirements(self):
        """Scan, and where configured end, what finished sessions left. Pending records survive a restart."""
        if not self.retiring.acquire(blocking=False):
            return
        try:
            with self.lock:
                rows = self.db.execute("SELECT value FROM meta WHERE key LIKE 'retirement:%'").fetchall()
            for record in [json.loads(v) for v, in rows]:
                if record["execution"] != "pending":
                    continue
                apply = record["trigger"] != "expired" and self.lifecycle_settings()["terminate_residual"]
                try:
                    self.end_execution(record["assignment"], apply=apply)
                except Exception as exc:  # noqa: BLE001 - the sweep that expires access must survive this
                    print(f"retirement of {record['assignment']} is unresolved: {type(exc).__name__}",
                          file=sys.stderr, flush=True)
        finally:
            self.retiring.release()

    def lifecycle(self, **_):
        """Each finished session: access, processes and workspace, observed now where that is cheap."""
        out = []
        for (value,) in self.db.execute("SELECT value FROM meta WHERE key LIKE 'retirement:%' ORDER BY key"):
            record = json.loads(value)
            item = self.assignment(record["assignment"])
            if item["state"] in ("active", "suspended"):
                access = "open"
            else:
                access = "revocation_unconfirmed" if self.unconfirmed(item["id"]) else "ended"
            workspace = "retained" if os.path.lexists(item["workspace"]) else "absent"
            out.append(dict(record, account=item["account"], workspace_path=item["workspace"], access=access,
                            workspace=workspace, complete=access == "ended" and workspace == "absent"
                            and record["execution"] == "absent"))
        return {"settings": self.lifecycle_settings(), "sessions": out}

    def workspace_state(self, account, path):
        """For reclamation: which assignments cover a directory of the calling account. No other detail."""
        require(isinstance(path, str) and os.path.normpath(path) == path
                and within(path, self.home_of(account)), "The directory must be inside the caller's home")
        return {"assignments": [{"id": i["id"], "state": i["state"]} for i in self.assignments()
                                if i["account"] == account
                                and (within(i["workspace"], path) or within(path, i["workspace"]))]}

    # ---------------------------------------------------------- GitHub side

    def installation(self):
        signed = self.sign()
        install = self.api(f"/app/installations/{self.config['installation_id']}", signed)
        app.verify_installation(install, int(self.config["app_id"]), False)
        require(not install.get("suspended_at"), "The GitHub App installation is suspended")
        return signed, install

    def scope_gaps(self, install, registered=None):
        """What authorized repositories and active assignments ask for that the installation cannot give."""
        granted = install.get("permissions") or {}
        gaps, unreachable = [], []
        for name, entry in sorted(self.repositories().items()):
            missing = missing_permissions(permissions_for(entry["capabilities"]), granted)
            if missing:
                gaps.append({"repository": name, "scope": "policy", "missing": missing})
            try:
                if self.discover(name) != entry["id"]:
                    unreachable.append(name)
            except Refused:
                unreachable.append(name)
        for assignment in self.assignments(state="active"):
            for name, repo in sorted(assignment["repositories"].items()):
                missing = missing_permissions(permissions_for(repo["capabilities"]), granted)
                if missing:
                    gaps.append({"repository": name, "scope": "assignment", "assignment": assignment["id"],
                                 "account": assignment["account"], "missing": missing})
        for gap in gaps:
            gap["remedy"] = ("accept the pending permission request on the installation"
                             if not missing_permissions(dict(p.split(":") for p in gap["missing"]), registered or {})
                             else "add the permission to the App registration, then accept it on the installation")
        return gaps, unreachable

    def mint_raw(self, signed, payload):
        return self.api(f"/app/installations/{self.config['installation_id']}/access_tokens", signed, "POST",
                        payload)

    def discover(self, name):
        """Repository identity from GitHub itself, using a metadata-only token."""
        signed, install = self.installation()
        owner, repo = name.split("/")
        require(owner.lower() == install["account"]["login"].lower(), "The repository belongs to another owner")
        try:
            response = self.mint_raw(signed, {"repositories": [repo], "permissions": {"metadata": "read"}})
        except Refused:
            raise Refused(f"{name} is not accessible to the App installation: check that it exists, was not "
                          "renamed or transferred, and is selected in the installation") from None
        token = response.get("token")
        try:
            found = response.get("repositories") or []
            require(len(found) == 1, f"{name} could not be identified")
            require(found[0]["full_name"] == name,
                    f"GitHub knows this repository as {found[0]['full_name']}; use that name")
            return found[0]["id"]
        finally:
            self.drop(token)

    def mint(self, assignment, name):
        repo = assignment["repositories"][name]
        key = (assignment["id"], name)
        held = self.tokens.get(key)
        if held and held[1] - self.clock() > RENEW_MARGIN:
            return held
        signed, install = self.installation()
        permissions = permissions_for(repo["capabilities"])
        granted = install.get("permissions") or {}
        if granted.get("statuses"):
            permissions["statuses"] = "read"
        missing = missing_permissions(permissions, granted)
        require(not missing, "The GitHub App installation lacks " + ", ".join(missing)
                + "; the operator must add it to the App and accept the change on the installation")
        try:
            response = self.mint_raw(signed, {"repository_ids": [repo["id"]], "permissions": permissions})
        except Refused:
            raise Refused(f"GitHub refused a token for {name}: it may have been removed from the installation, "
                          "renamed or transferred") from None
        token = response["token"]
        try:
            expires = app.verify_scope(token, permissions, {name.lower(): repo["id"]}, response,
                                       request=self.api)
        except Exception:
            self.drop(token)
            raise
        if held:
            self.drop(held[0])
        self.tokens[key] = (token, expires)
        self.persist_tokens()
        self.audit("token_issued", assignment=assignment["id"], account=assignment["account"], repository=name,
                   permissions=permissions, expires=iso(expires))
        return token, expires

    def drop(self, token):
        if not token:
            return True
        try:
            self.api("/installation/token", token, "DELETE")
            return True
        except Exception:  # noqa: BLE001 - GitHub expires it within the hour regardless
            return False

    def persist_tokens(self):
        """Root-only, on tmpfs, so a restarted broker can revoke. Never in state or backups."""
        path = self.run_dir / "tokens.json"
        temporary = self.run_dir / ".tokens.json.new"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as file:
            self.unrevoked = [(t, e) for t, e in self.unrevoked if e > self.clock()]
            json.dump([t for t, _ in [*self.tokens.values(), *self.unrevoked]], file)
        os.replace(temporary, path)

    def revoke_leftovers(self):
        path = self.run_dir / "tokens.json"
        try:
            leftovers = json.loads(path.read_text())
        except (OSError, ValueError):
            return
        self.unrevoked = [(t, self.clock() + TOKEN_LIFETIME) for t in leftovers if not self.drop(t)]
        unconfirmed = len(self.unrevoked)
        self.persist_tokens()
        self.audit("stale_tokens_revoked", count=len(leftovers), unconfirmed=unconfirmed)

    def forget(self, assignment_id, name=None):
        unconfirmed = 0
        for key in [k for k in self.tokens if k[0] == assignment_id and name in (None, k[1])]:
            token, expires = self.tokens.pop(key)
            if not self.drop(token):
                unconfirmed += 1
                self.unrevoked.append((token, expires))
                self.unrevoked_of[token] = assignment_id
        self.persist_tokens()
        return unconfirmed

    def unconfirmed(self, assignment_id):
        return sum(1 for token, expires in self.unrevoked
                   if self.unrevoked_of.get(token) == assignment_id and expires > self.clock())

    def retry_revocations(self):
        """Bounded: one pass a minute, and GitHub's own expiry ends the list within the hour."""
        if not self.unrevoked or self.clock() < self.retry_at:
            return
        self.retry_at = self.clock() + REVOKE_RETRY
        before = len(self.unrevoked)
        self.unrevoked = [(t, e) for t, e in self.unrevoked if e > self.clock() and not self.drop(t)]
        self.persist_tokens()
        if len(self.unrevoked) < before:
            self.audit("token_revocation_retried", settled=before - len(self.unrevoked), pending=len(self.unrevoked))

    def expire(self):
        for item in self.assignments():
            if item["state"] not in ("active", "suspended"):
                continue
            if item["expires_at"] <= self.clock():
                self.save(item, "expired")
                self.forget(item["id"])
                self.audit("assignment_expired", assignment=item["id"])
                self.retire(item, "expired")
            elif item["session_id"] is None and (item.get("launch") or {}).get("bind_by", float("inf")) <= self.clock():
                self.end(item, "revoked", "no session was bound to the launch in time")
        self.retry_revocations()

    # --------------------------------------------------------- operator ops

    def authorize_repo(self, repository, accounts, profiles, replace=False, dry_run=False, reason="operator", **_):
        """Add accounts and capabilities to a repository's authorization, or replace it when asked to."""
        require(REPOSITORY.fullmatch(repository or ""), "Repository must be OWNER/NAME")
        require(accounts and set(accounts) <= set(self.workers.values()), "Name configured worker accounts")
        before = self.repositories().get(repository)
        identity = self.discover(repository)
        requested = capabilities(profiles)
        if before and not replace:
            require(before["id"] == identity, f"{repository} is now a different repository than the one authorized; "
                    "review it and use --replace")
            accounts = set(accounts) | set(before["accounts"])
            requested = sorted(set(requested) | set(before["capabilities"]))
        after = {"id": identity, "accounts": sorted(set(accounts)), "capabilities": requested}
        return self.change_authorization(repository, before, after, dry_run=dry_run, reason=reason)

    def withdraw_repo(self, repository, accounts=None, profiles=None, dry_run=False, reason="operator", **_):
        """Remove named accounts or capability profiles and leave the rest of the authorization alone."""
        before = self.repositories().get(repository)
        require(before, "The repository is not authorized")
        require(accounts or profiles, "Name the accounts or profiles to remove, or use deauthorize-repo")
        removed = set(capabilities(profiles)) - {"read"} if profiles else set()
        require(not profiles or removed, "read cannot be removed; remove the account instead")
        after = {"id": before["id"], "accounts": sorted(set(before["accounts"]) - set(accounts or ())),
                 "capabilities": sorted(set(before["capabilities"]) - removed)}
        require(after["accounts"], "That removes every account; use deauthorize-repo")
        return self.change_authorization(repository, before, after, dry_run=dry_run, reason=reason)

    def affected_by(self, repository, record):
        """Open assignments that hold more than ``record`` allows; ``None`` means nothing is allowed."""
        found = []
        for item in self.assignments():
            have = item["repositories"].get(repository)
            if have and item["state"] in ("active", "suspended") and (
                    record is None or item["account"] not in record["accounts"]
                    or not set(have["capabilities"]) <= set(record["capabilities"])
                    or have["id"] != record["id"]):
                found.append(item["id"])
        return found

    def change_authorization(self, repository, before, after, *, dry_run, reason):
        old = before or {"accounts": [], "capabilities": []}
        report = dict(after, repository=repository, before=before, changed=before != after, applied=False,
                      removed={k: sorted(set(old[k]) - set(after[k])) for k in ("accounts", "capabilities")},
                      affected_assignments=self.affected_by(repository, after))
        if dry_run or not report["changed"]:
            return report
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("INSERT OR REPLACE INTO repositories VALUES (?,?)", (repository, json.dumps(after)))
            self.audit("repository_authorized", repository=repository, operator_uid=self.actor, reason=reason,
                       before=before, after=after, affected_assignments=report["affected_assignments"])
            # Narrowing takes effect at once; a revoked assignment is never revived by restoring access.
            for assignment_id in report["affected_assignments"]:
                self.end(self.assignment(assignment_id), "revoked", "repository authorization narrowed")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")
        return dict(report, applied=True)

    def deauthorize_repo(self, repository, dry_run=False, reason="operator", **_):
        before = self.repositories().get(repository)
        require(before, "The repository is not authorized")
        ended = self.affected_by(repository, None)
        if not dry_run:
            self.db.execute("DELETE FROM repositories WHERE name=?", (repository,))
            for assignment_id in ended:
                self.end(self.assignment(assignment_id), "revoked", "repository deauthorized")
            self.audit("repository_deauthorized", repository=repository, operator_uid=self.actor, reason=reason,
                       before=before, affected_assignments=ended)
        return {"repository": repository, "revoked_assignments": ended, "applied": not dry_run}

    def eligible_unassigned(self):
        """Accounts that may be assigned a repository but hold no open assignment: eligibility is not access."""
        held = {(i["account"], name) for i in self.assignments() if i["state"] in ("active", "suspended")
                for name in i["repositories"]}
        return {name: [a for a in entry["accounts"] if (a, name) not in held]
                for name, entry in self.repositories().items()}

    def grant(self, *, id, account, workspace, repositories, hours=12, isolation="shared-uid",
              task=None, session_id=None, pending_session=False, apply=False, **_):
        """Preview or grant access under existing policy, binding a known session in one operation."""
        require(type(apply) is bool and type(pending_session) is bool, "Invalid grant flags")
        require((session_id is not None) != pending_session,
                "Specify either a session ID or explicit pending-session")
        return self.assign(id, account, workspace, repositories, hours, isolation, task,
                           session_id=session_id, grant=True, preview=not apply)

    def assign(self, id, account, workspace, repositories, hours=12, isolation="shared-uid", task=None,
               *, session_id=None, grant=False, preview=False, **_):
        require(re.fullmatch(r"[A-Za-z0-9._:-]{1,80}", id or ""), "Invalid assignment ID")
        require(account in self.workers.values(), "Unknown worker account")
        require(isinstance(hours, (int, float)) and 0 < hours <= MAX_HOURS, f"Hours must be 0-{MAX_HOURS}")
        require(isolation in ("shared-uid", "exclusive"), "Isolation must be shared-uid or exclusive")
        home = self.home_of(account)
        require(isinstance(workspace, str) and os.path.normpath(workspace) == workspace
                and within(workspace, home) and workspace != home,
                "The workspace must be a normalized directory inside the worker's home")
        require(repositories, "Name at least one repository")
        approved = self.repositories()
        chosen = {}
        for name, profiles in repositories.items():
            entry = approved.get(name)
            require(entry, f"{name} is not authorized; authorize-repo it first")
            require(account in entry["accounts"], f"{account} is not authorized for {name}")
            caps = capabilities(profiles)
            require(set(caps) <= set(entry["capabilities"]),
                    f"{name} does not authorize: " + ", ".join(sorted(set(caps) - set(entry["capabilities"]))))
            chosen[name] = {"id": entry["id"], "capabilities": caps}
        if session_id is not None:
            require(isinstance(session_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{4,128}", session_id),
                    "Invalid session ID")
            require(all(o["session_id"] != session_id or o["id"] == id for o in self.assignments()
                        if o["state"] in ("active", "suspended")),
                    "The session is bound to another assignment")
        record = {"id": id, "account": account, "workspace": workspace, "repositories": chosen,
                  "primary": next(iter(repositories)), "isolation": isolation, "task": task, "session_id": session_id,
                  "created_at": self.clock(), "expires_at": self.clock() + hours * 3600}
        row = self.db.execute("SELECT 1 FROM assignments WHERE id=?", (id,)).fetchone()
        if row:
            old = self.assignment(id)
            same = all(old[k] == record[k] for k in ("account", "workspace", "repositories", "isolation"))
            require(old["state"] == "active" and same, "The assignment ID exists with other settings or has ended")
            if not grant:
                return self.describe(old)
            require(old["primary"] == record["primary"] and old["task"] == task,
                    "The assignment ID exists with other settings or has ended")
            require(old["session_id"] in (None, session_id), "The assignment is bound to another session")
            bind_needed = session_id is not None and old["session_id"] is None
            if preview:
                return self.describe(old) | {"preview": True, "action": "bind" if bind_needed else "unchanged",
                                             "requested_session_id": session_id}
            if bind_needed:
                return self.bind(id, session_id)
            return self.describe(old)
        live = [i for i in self.assignments() if i["account"] == account and i["state"] in ("active", "suspended")]
        for other in live:
            require(not (within(workspace, other["workspace"]) or within(other["workspace"], workspace)),
                    f"The workspace overlaps assignment {other['id']}")
        require(not live or (isolation != "exclusive" and all(i["isolation"] != "exclusive" for i in live)),
                "Exclusive isolation: the account already has another open assignment")
        if preview:
            return self.describe(dict(record, state="planned")) | {"preview": True, "action": "create"}
        self.save(record, "active")
        self.audit("assignment_opened", assignment=id, account=account, workspace=workspace,
                   repositories={n: r["capabilities"] for n, r in chosen.items()}, task=task,
                   expires=iso(record["expires_at"]))
        if session_id is not None:
            self.audit("session_bound", assignment=id, session=session_id)
        return self.describe(dict(record, state="active"))

    def bind(self, id, session_id, **_):
        item = self.assignment(id)
        require(item["state"] == "active", "The assignment is not active")
        require(re.fullmatch(r"[A-Za-z0-9_-]{4,128}", session_id or ""), "Invalid session ID")
        require(item["session_id"] in (None, session_id), "The assignment is bound to another session")
        require(not self.db.execute("SELECT 1 FROM meta WHERE key=?", (f"ended-session:{session_id}",)).fetchone(),
                "That session was deleted")
        require(all(o["session_id"] != session_id or o["id"] == id for o in self.assignments(state="active")),
                "The session is bound to another assignment")
        item["session_id"] = session_id
        self.save(item, "active")
        self.audit("session_bound", assignment=id, session=session_id)
        row = self.admission_row(id)
        if row:
            row["session_id"] = session_id
            self.settle(row, "started", "session bound")
        return self.describe(item)

    def end(self, item, state, reason):
        self.save(item, state)
        row = self.admission_row(item["id"])
        if row and row["state"] == "reserved" and not item.get("session_id"):
            self.settle(row, "released", "assignment " + state + " before any session")
        unconfirmed = self.forget(item["id"])
        self.audit("assignment_" + state, assignment=item["id"], reason=reason, unconfirmed_revocations=unconfirmed)
        return {"id": item["id"], "state": state, "unconfirmed_revocations": unconfirmed}

    def revoke(self, id=None, task=None, reason="operator", **_):
        require(id or task, "Name an assignment or a task")
        found = [i for i in self.assignments() if (id and i["id"] == id) or (task and i["task"] == task)]
        return {"ended": [self.end(i, "revoked", reason) for i in found if i["state"] in ("active", "suspended")]}

    def suspend(self, id, reason="operator", **_):
        item = self.assignment(id)
        require(item["state"] in ("active", "suspended"), "The assignment has ended")
        return self.end(item, "suspended", reason)

    def resume(self, id, **_):
        item = self.assignment(id)
        require(item["state"] == "suspended", "Only a suspended assignment resumes")
        self.save(item, "active")
        self.audit("assignment_resumed", assignment=id)
        return self.describe(dict(item, state="active"))

    def describe(self, item):
        launched = {k: item[k] for k in ("project", "checkouts", "session_missing_since")
                    if item.get(k)}  # set by browser launches and their sessions
        return {k: item.get(k) for k in ("id", "account", "workspace", "isolation", "task", "session_id", "state",
                                         "primary")} | launched | {
            "repositories": {n: r["capabilities"] for n, r in item["repositories"].items()},
            "expires_at": iso(item["expires_at"])}

    def operator(self, op, args):
        if op == "list":
            return {"repositories": self.repositories(), "eligible_unassigned": self.eligible_unassigned(),
                    "assignments": [self.describe(i) for i in self.assignments()]}
        if op == "ping":  # readiness: no GitHub call, nothing read from disk
            return {"ready": True, "admission": self.admission_state()}
        if op == "lifecycle":
            return self.lifecycle()
        if op == "leases":
            return {"leases": [{"assignment": a, "repository": r, "expires_at": iso(e)}
                               for (a, r), (_, e) in sorted(self.tokens.items())]}
        if op == "audit":
            rows = self.db.execute("SELECT at, event, detail FROM audit ORDER BY seq DESC LIMIT 100").fetchall()
            return {"audit": [{"at": a, "event": e, "detail": json.loads(d)} for a, e, d in reversed(rows)]}
        if op == "health":
            signed, install = self.installation()
            registered = self.api("/app", signed).get("permissions") or {}
            gaps, unreachable = self.scope_gaps(install, registered)
            return {"ok": True, "owner": install["account"]["login"], "app_id": int(install["app_id"]),
                    "permission_gaps": gaps, "unreachable_repositories": unreachable,
                    "installation_id": int(self.config["installation_id"]),
                    "repository_selection": install.get("repository_selection"),
                    "installation_permissions": install.get("permissions"),
                    "app_permissions": registered,
                    "pending_installation_approval": missing_permissions(registered,
                                                                         install.get("permissions") or {}),
                    "active_assignments": len(self.assignments(state="active")), "live_tokens": len(self.tokens),
                    "unconfirmed_revocations": len([1 for _, e in self.unrevoked if e > self.clock()]),
                    "admission": self.admission_state()}
        if op == "capacity":
            return self.capacity_report(**args)
        if op == "hold-launches":
            reason = str(args.get("reason") or "maintenance")[:300]
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('launch_hold', ?)", (reason,))
            self.audit("launches_held", operator_uid=self.actor, reason=reason)
            return {"held": reason}
        if op == "check-approval":
            require(self.launcher, "No launch page is configured")
            return launching.probe(self.launcher.config, self.launcher.post)
        if op == "resume-launches":
            self.db.execute("DELETE FROM meta WHERE key='launch_hold'")
            self.audit("launches_resumed", operator_uid=self.actor)
            return {"held": None}
        if op in ("end-session", "requests", "clear-request"):
            require(self.launcher, "No launch page is configured")
            if op == "end-session":  # a deletion the server could not report, or from before it did
                return self.launcher.session_ended([args.get("session_id")])
            if op == "clear-request":
                item = self.launcher.request(args.get("request"))
                require(item["status"] != "active", "That request has a running worker; revoke it first")
                self.db.execute("DELETE FROM meta WHERE key=?", (f"request:{item['id']}",))
                self.audit("launch_request_cleared", request=item["id"], operator_uid=self.actor)
            return {"requests": self.launcher.requests()}
        if op == "export-policy":
            return {"kind": "rootedops.github_broker_policy", "repositories": self.repositories()}
        if op == "import-policy":
            policy = args.get("policy") or {}
            require(policy.get("kind") == "rootedops.github_broker_policy", "Not a broker policy export")
            done = []
            for name, entry in policy["repositories"].items():
                # Re-discovered, so a renamed or replaced repository is not silently restored.
                require(self.discover(name) == entry["id"], f"{name} is now a different repository")
                done.append(self.authorize_repo(name, entry["accounts"], entry["capabilities"])["repository"])
            return {"imported": done}
        handler = getattr(self, op.replace("-", "_"))
        return handler(**args)

    # ----------------------------------------------------------- worker ops

    def resolve(self, account, pid):
        """The one open assignment this calling process is working in."""
        try:
            cwd, evidence = self.process(pid)
        except OSError:
            raise Refused("The calling process could not be identified") from None
        mine = [i for i in self.assignments() if i["account"] == account]
        live = [i for i in mine if i["state"] == "active"]
        bound = [i for i in live if i["session_id"] and matches_session(evidence, i["session_id"])]
        pinned = evidence.get(WORKSPACE_KEY)
        if pinned:
            # A launched session only ever uses its own workspace's assignment, wherever it stands.
            live = [i for i in live if within(pinned, i["workspace"])]
            here = [i for i in live if within(cwd, i["workspace"])] or live
            cwd = pinned
        else:
            here = [i for i in live if within(cwd, i["workspace"])]
        if not here and len(bound) == 1:
            here = bound
        if not here:
            ended = [i for i in mine if within(cwd, i["workspace"])]
            require(not ended, f"The assignment for this workspace is {ended[-1]['state'] if ended else ''}")
            eligible = any(account in entry["accounts"] for entry in self.repositories().values())
            raise Refused("No assignment authorizes this directory or session" + (
                ". This account is eligible for repositories, but eligibility is not access: ask the operator "
                "to open an assignment" if eligible else ""))
        require(len(here) == 1, "More than one assignment covers this directory")
        item = here[0]
        require(not bound or item in bound, "This session belongs to another assignment")
        if item["session_id"] and any(evidence.get(k) for k in SESSION_KEYS):
            require(matches_session(evidence, item["session_id"]), "This workspace belongs to another session")
        return item

    def worker(self, account, pid, op, args):
        if op == "workspace-state":  # asked after access has ended, so no open assignment is needed
            return self.workspace_state(account, args.get("path"))
        item = self.resolve(account, pid)
        if op == "context":
            return self.describe(item)
        requested = args.get("repository")
        if requested:
            matched = [n for n in item["repositories"] if n.lower() == requested.lower()]
            require(matched, f"{requested} is not part of this assignment")
            name = matched[0]
        else:
            name = item["primary"]
        if op == "erase":
            self.forget(item["id"], name)
            return {}
        entry = self.repositories().get(name)
        require(entry and account in entry["accounts"]
                and set(item["repositories"][name]["capabilities"]) <= set(entry["capabilities"]),
                f"Authorization for {name} has been withdrawn")
        token, expires = self.mint(item, name)
        return {"token": token, "expires_at": int(expires), "repository": name}

    def handle(self, uid, pid, request):
        op, args = request.get("op"), request.get("args") or {}
        observation = None
        if op in ("capacity", "admit") and uid in self.operators:
            args = {k: v for k, v in args.items() if k != "observation"}  # never the caller's own telemetry
            observation = self.observe()
        if op == "end-execution":  # waits for processes, so it manages the lock itself
            require(uid in self.operators, "Only an operator account may run " + op)
            return self.end_execution(**args)
        with self.lock:
            self.expire()
            if op in ADMIN_OPS:
                require(uid in self.operators, "Only an operator account may run " + op)
                self.actor = uid
                if observation is not None:
                    args["observation"] = observation
                return self.operator(op, args)
            require(op in WORKER_OPS, "Unknown operation")
            require(uid in self.workers, "Only a configured worker account may request credentials")
            try:
                return self.worker(self.workers[uid], pid, op, args)
            except Refused as exc:
                if op == "credential":
                    self.audit("credential_denied", account=self.workers[uid], reason=str(exc),
                               repository=args.get("repository"))
                raise

    def launch(self, request, uid=None):
        """A request from the launcher socket. The caller is not trusted and gets no operator operation."""
        op, args = request.get("op"), request.get("args") or {}
        # Approval may create a worker, which needs capacity; sample before taking the lock.
        sampled = self.observe() if self.admission is not None and op == "launch-approve" else None
        with self.lock:
            self.expire()
            require(self.launcher and op in launching.OPS, "Unknown operation")
            self.launch_sample = sampled
            # Session lifecycle is the server's report. A worker must not end another account's work with it.
            require(op not in launching.LIFECYCLE_OPS or uid not in self.workers
                    or uid == self.config["launch"].get("server_uid", 0), "Only the Omnigent server may report that")
            self.actor = None
            try:
                return self.launcher.handle(op, args)
            except Refused as exc:
                self.audit("launch_refused", operation=op, reason=str(exc))
                raise

    def shutdown(self):
        with self.lock:
            for assignment_id in {k[0] for k in self.tokens}:
                self.forget(assignment_id)
            # One more attempt; whatever stays is left in tokens.json for the next start.
            self.unrevoked = [(t, e) for t, e in self.unrevoked if not self.drop(t)]
            self.persist_tokens()


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path, broker, *, launcher=False):
        self.broker, self.launcher = broker, launcher
        Path(path).unlink(missing_ok=True)
        super().__init__(str(path), Handler)
        os.chmod(path, 0o666)  # authorization is by peer UID, not by file mode


class Handler(socketserver.StreamRequestHandler):
    timeout = 30

    def handle(self):
        pid, uid, _gid = struct.unpack("3i", self.request.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        try:
            line = self.rfile.readline(1024 * 1024)
            request = json.loads(line)
            result = (self.server.broker.launch(request, uid) if self.server.launcher
                      else self.server.broker.handle(uid, pid, request))
            reply = {"ok": True, "result": result}
        except Refused as exc:
            reply = {"ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - never echo internal data to a caller
            print(f"request failed: {type(exc).__name__}", file=sys.stderr, flush=True)
            reply = {"ok": False, "error": "Broker error: " + type(exc).__name__}
        self.wfile.write(json.dumps(reply).encode() + b"\n")


def notify_ready(environ=os.environ):
    address = environ.get("NOTIFY_SOCKET")
    if address:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as conn:
            conn.sendto(b"READY=1", "\0" + address[1:] if address.startswith("@") else address)


def load_config(path=CONFIG):
    info = os.lstat(path)
    require(info.st_uid == 0 and not info.st_mode & 0o022, "The configuration must be root-owned and not writable")
    config = json.loads(Path(path).read_text())
    for key in ("app_id", "installation_id", "private_key", "worker_accounts"):
        require(config.get(key), f"Configuration lacks {key}")
    config.setdefault("state_dir", "/var/lib/rootedops-github-broker")
    config.setdefault("run_dir", "/run/rootedops-github-broker")
    return config


def call(op, args=None, *, path=SOCKET):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(90)
        conn.connect(path)
        conn.sendall(json.dumps({"op": op, "args": args or {}}).encode() + b"\n")
        reply = json.loads(conn.makefile("rb").readline() or b'{"ok": false, "error": "No reply"}')
    require(reply["ok"], reply.get("error", "Refused"))
    return reply["result"]


def build_parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--socket", default=SOCKET)
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("serve", help="run the broker (root, via systemd)")
    s.add_argument("--config", default=str(CONFIG))
    c = sub.add_parser("check-config", help="validate the configuration without contacting the broker")
    c.add_argument("--config", default=str(CONFIG))
    m = sub.add_parser("admission", help="turn capacity admission on or off, with validation and rollback")
    m.add_argument("action", choices=("status", "enable", "disable"))
    m.add_argument("--config", default=str(CONFIG))
    m.add_argument("--policy", default=admitting.POLICY)
    m.add_argument("--apply", action="store_true", help="write and restart; default validates and reports")
    sub.add_parser("ping", help="is the broker answering")
    sub.add_parser("lifecycle", help="finished sessions: access, processes and workspace")
    x = sub.add_parser("end-execution", help="show, or with --apply end, the processes of one assignment")
    x.add_argument("id")
    x.add_argument("--apply", action="store_true")
    a = sub.add_parser("authorize-repo", help="add accounts and profiles to a repository; its ID is discovered")
    a.add_argument("repository")
    a.add_argument("--account", action="append", required=True)
    a.add_argument("--profile", action="append", default=[], help="read, contents, pulls, issues, checks, "
                   "actions, workflows, develop, review")
    a.add_argument("--replace", action="store_true", help="set exactly these accounts and profiles, removing others")
    w = sub.add_parser("withdraw-repo", help="remove accounts or profiles and keep the rest")
    w.add_argument("repository")
    w.add_argument("--account", action="append")
    w.add_argument("--profile", action="append")
    d = sub.add_parser("deauthorize-repo")
    d.add_argument("repository")
    for command in (a, w, d):
        command.add_argument("--dry-run", action="store_true", help="show the change and affected assignments")
        command.add_argument("--reason", default="operator")
    g = sub.add_parser("assign", help="open an assignment")
    g.add_argument("id")
    g.add_argument("--account", required=True)
    g.add_argument("--workspace", required=True)
    g.add_argument("--repository", action="append", required=True, metavar="OWNER/NAME=PROFILE[,PROFILE]")
    g.add_argument("--hours", type=float, default=12)
    g.add_argument("--isolation", choices=("shared-uid", "exclusive"), default="shared-uid")
    g.add_argument("--task")
    g = sub.add_parser("grant", help="preview or grant an assignment under existing policy")
    g.add_argument("id")
    g.add_argument("--account", required=True)
    g.add_argument("--workspace", required=True)
    g.add_argument("--repository", action="append", required=True, metavar="OWNER/NAME=PROFILE[,PROFILE]")
    g.add_argument("--hours", type=float, default=12)
    g.add_argument("--isolation", choices=("shared-uid", "exclusive"), default="shared-uid")
    g.add_argument("--task")
    session = g.add_mutually_exclusive_group(required=True)
    session.add_argument("--session-id")
    session.add_argument("--pending-session", action="store_true", help="workspace access before a session exists")
    g.add_argument("--apply", action="store_true", help="grant access; default is preview only")
    b = sub.add_parser("bind", help="bind an assignment to an Omnigent session")
    b.add_argument("id")
    b.add_argument("session_id")
    for name in ("suspend", "resume"):
        sub.add_parser(name).add_argument("id")
    r = sub.add_parser("revoke")
    r.add_argument("id", nargs="?")
    r.add_argument("--task")
    r.add_argument("--reason", default="operator")
    for name in ("list", "leases", "health", "export-policy", "audit"):
        sub.add_parser(name)
    sub.add_parser("import-policy").add_argument("file")
    sub.add_parser("hold-launches", help="refuse new browser launches and renewals").add_argument("--reason",
                                                                                              default="maintenance")
    sub.add_parser("resume-launches")
    sub.add_parser("end-session", help="revoke the access of a deleted Omnigent session").add_argument("session_id")
    sub.add_parser("requests", help="automation launch requests and their status")
    sub.add_parser("clear-request", help="forget a request so that its issue can ask again").add_argument("request")
    sub.add_parser("capacity", help="host capacity, admissions and what would be admitted now")
    p_admit = sub.add_parser("admit", help="preview or reserve host capacity for launches")
    p_admit.add_argument("--requests", required=True, help="JSON list of {id, account, workload, harness, workspace}")
    p_admit.add_argument("--apply", action="store_true")
    p_release = sub.add_parser("release-admission", help="give back a reservation for a launch that will not run")
    p_release.add_argument("id")
    p_release.add_argument("--reason", default="operator")
    sub.add_parser("check-approval", help="test that the token endpoint is reachable and refuses an invalid code; not a live approval")
    return p


def failure(exc):
    """What to tell the caller; exception text is repeated only for refusals."""
    if isinstance(exc, Refused):
        return str(exc)
    hint = f"; check: systemctl status {admitting.SERVICE}, journalctl -u {admitting.SERVICE}, " \
           "rootedops-github check-config"
    if isinstance(exc, FileNotFoundError):
        return "The broker socket does not exist: it is not running, or still starting" + hint
    if isinstance(exc, ConnectionError):
        return "The broker socket refuses connections: it stopped, or is restarting" + hint
    if isinstance(exc, TimeoutError):
        return "The broker did not answer in time" + hint
    if isinstance(exc, PermissionError):
        return "This account may not open what was asked for" + hint
    return f"Failed: {type(exc).__name__}"


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.command == "serve":
            require(os.geteuid() == 0, "The broker runs as root")
            config = load_config(Path(args.config))
            app.trusted_key(Path(config["private_key"]))
            if config.get("launch"):  # whoever can replace this key can approve launches
                key = os.lstat(config["launch"].get("public_key") or "")
                require(stat.S_ISREG(key.st_mode) and key.st_uid == 0 and not key.st_mode & 0o022,
                        "The approval public key must be root-owned and not group or world writable")
            for problem in admitting.problems(config, capacity):  # served anyway: credentials stay enforced
                print("configuration: " + problem, file=sys.stderr, flush=True)
            broker = Broker(config)
            server = Server(Path(config["run_dir"]) / "broker.sock", broker)

            launcher = None
            if broker.launcher:
                directory = Path(config["run_dir"]) / "launch"   # the only directory the Omnigent server mounts
                directory.mkdir(exist_ok=True, mode=0o755)
                directory.chmod(0o755)
                launcher = Server(directory / "launch.sock", broker, launcher=True)
                threading.Thread(target=launcher.serve_forever, daemon=True).start()

            def stop(*_):
                threading.Thread(target=server.shutdown, daemon=True).start()

            signal.signal(signal.SIGTERM, stop)
            signal.signal(signal.SIGINT, stop)

            def sweep():
                while True:
                    time.sleep(30)
                    with broker.lock:
                        broker.expire()
                    broker.process_retirements()

            threading.Thread(target=sweep, daemon=True).start()
            notify_ready()  # both sockets exist: "systemctl restart" returns only now
            try:
                server.serve_forever()
            finally:
                broker.shutdown()
                server.server_close()
                if launcher:
                    launcher.shutdown()
                    launcher.server_close()
            return 0
        if args.command == "check-config":
            found = admitting.check(args.config, capacity)
            print(json.dumps({"ok": not found, "problems": found}, indent=2))
            return 1 if found else 0
        if args.command == "admission":
            ping = lambda: call("ping", path=args.socket)  # noqa: E731
            if args.action == "status":
                found = admitting.check(args.config, capacity)
                state = admitting.wait_ready(ping, timeout=5)
                result = {"ok": not found and state is not None, "problems": found, "broker": state}
            else:
                require(not args.apply or os.geteuid() == 0, "Applying a change needs root")
                result = admitting.change(args.action, args.config, capacity, ping, policy=args.policy,
                                          apply=args.apply)
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["ok"] else 1
        values = {k: v for k, v in vars(args).items() if k not in ("command", "socket")}
        if args.command == "authorize-repo":
            values = {"repository": args.repository, "accounts": args.account, "profiles": args.profile,
                      "replace": args.replace, "dry_run": args.dry_run, "reason": args.reason}
        elif args.command == "withdraw-repo":
            values = {"repository": args.repository, "accounts": args.account, "profiles": args.profile,
                      "dry_run": args.dry_run, "reason": args.reason}
        elif args.command in ("assign", "grant"):
            repositories = {}
            for item in args.repository:
                name, _, profiles = item.partition("=")
                if args.command == "grant":
                    require(name not in repositories, "Duplicate repository in grant")
                repositories[name] = [p for p in profiles.split(",") if p]
            values["repositories"] = repositories
            del values["repository"]
        elif args.command == "admit":
            values["requests"] = json.loads(args.requests)
        elif args.command == "import-policy":
            values = {"policy": json.loads(Path(args.file).read_text())}
        print(json.dumps(call(args.command, values, path=args.socket), indent=2, sort_keys=True))
        return 0
    except (Refused, OSError, ValueError, KeyError) as exc:
        print(failure(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
