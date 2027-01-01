#!/usr/bin/env python3
"""Durable task orchestration, shared-quota reservations and worker handoff.

Phase 2 of the RootedOps Omnigent worker system (#216). This module keeps a
provider-independent task record that outlives any one Omnigent conversation,
harness or worker, and drives it through an explicit lifecycle:

* ``submit`` creates or idempotently returns a task (duplicate-safe);
* ``recommend`` runs the Phase 1 recommender (``ai_worker_routing.py``) against
  every other active reservation;
* ``reserve`` claims shared quota pools inside one write transaction, so two
  tasks can never both take the same remaining allowance;
* ``record-checkpoint`` / ``record-failure`` / ``record-session`` record what a
  worker reports;
* ``prepare-handoff`` / ``authorize-handoff`` transfer a *task* (never a
  conversation) to a replacement worker only after unpublished work is verified
  preserved and every uncertain external effect is resolved;
* ``reconcile`` recovers after a restart without replaying anything whose
  external effect is uncertain.

State is a SQLite database in WAL mode. Every mutation is one ``BEGIN
IMMEDIATE`` transaction; uniqueness (one task per submission key, one active
attempt, one active reservation per task) is enforced by the database. Session
dispatch is disabled in this increment: nothing here launches a session,
provisions a workspace or calls a provider. Decision record:
docs/engineering/decisions/omnigent-task-orchestration.md.
"""

import argparse
import contextlib
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

_HERE = Path(__file__).resolve().parent


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, _HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


routing = _load("ai_worker_routing", "ai_worker_routing.py")
adapter = _load("ai_worker_omnigent_adapter", "ai_worker_omnigent_adapter.py")
guard = _load("ai_billing_guard", "ai_billing_guard.py")
authz = _load("rootedops_authz", "../docker/omnigent/enforcement/rootedops_authz.py")

SCHEMA_VERSION = 1
TASK_KIND = "rootedops.task"
HANDOFF_KIND = "rootedops.task_handoff"
WORKSPACE_REQUEST_KIND = "rootedops.workspace_request"
WORKSPACE_RECEIPT_KIND = "rootedops.workspace_receipt"
CHECKPOINT_RECEIPT_KIND = "rootedops.checkpoint_receipt"
DEFAULT_DB = Path.home() / ".local" / "state" / "rootedops" / "orchestration.sqlite3"

# ----------------------------------------------------------- lifecycle model

STATES = ("submitted", "recommended", "awaiting_approval", "provisioning", "running", "paused",
          "quota_blocked", "approval_blocked", "checkpointed", "awaiting_handoff",
          "completed", "failed", "cancelled")
TERMINAL = frozenset({"completed", "failed", "cancelled"})
TRANSITIONS = {
    "submitted": {"recommended", "cancelled", "failed"},
    "recommended": {"submitted", "awaiting_approval", "cancelled"},
    "awaiting_approval": {"provisioning", "recommended", "awaiting_handoff", "cancelled"},
    "provisioning": {"running", "approval_blocked", "quota_blocked", "recommended", "awaiting_handoff", "failed",
                     "cancelled"},
    "running": {"paused", "quota_blocked", "approval_blocked", "checkpointed", "awaiting_handoff",
                "completed", "failed", "cancelled"},
    "paused": {"running", "checkpointed", "awaiting_handoff", "cancelled"},
    "quota_blocked": {"running", "awaiting_handoff", "recommended", "cancelled"},
    "approval_blocked": {"running", "awaiting_handoff", "failed", "cancelled"},
    "checkpointed": {"running", "paused", "quota_blocked", "approval_blocked", "awaiting_handoff",
                     "recommended", "completed", "failed", "cancelled"},
    "awaiting_handoff": {"recommended", "awaiting_approval", "failed", "cancelled"},
    "completed": set(), "failed": set(), "cancelled": set(),
}
ACTIVE_ATTEMPT_STATES = ("planned", "dispatch_prepared", "dispatched", "dispatch_uncertain")

# Handoff reasons and the structured failure codes that produce them.
HANDOFF_REASONS = ("quota_exhausted", "auth_failed", "context_exhausted", "wrong_harness", "wrong_model",
                   "worker_disconnected", "session_ended", "operator_request")
# Orchestration-level codes (not native provider codes; those go through
# ai_worker_routing.classify_failure).
ORCHESTRATION_FAILURES = {
    "worker_disconnected": "disconnected",
    "session_not_found": "disconnected",
    "host_unreachable": "disconnected",
    "wrong_harness_selected": "wrong_harness",
    "model_mismatch": "wrong_model",
    "publication_failed": "publication_failed",
    "workspace_receipt_missing": "workspace_missing",
    "tests_failed": "task_error",
}
CATEGORY_EFFECT = {
    # category: (task state, handoff reason or None)
    "quota_exhausted": ("quota_blocked", "quota_exhausted"),
    "rate_limited": ("quota_blocked", None),
    "auth_failed": ("awaiting_handoff", "auth_failed"),
    "context_limit": ("awaiting_handoff", "context_exhausted"),
    "disconnected": ("awaiting_handoff", "worker_disconnected"),
    "wrong_harness": ("awaiting_handoff", "wrong_harness"),
    "wrong_model": ("awaiting_handoff", "wrong_model"),
}
SHA = re.compile(r"[0-9a-f]{40}")
BRANCH = re.compile(r"(?!/)(?!.*\.\.)(?!.*//)[A-Za-z0-9._/-]{1,200}(?<!/)(?<!\.lock)")
REPOSITORY = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
PRIORITIES = ("low", "normal", "high", "urgent")

APPROVAL_HOLD_SECONDS = 900          # an unapproved reservation lapses after this
RESERVATION_GRACE_SECONDS = 900      # added to the expected duration once approved
DISPATCH_GRACE_SECONDS = 300         # a prepared dispatch older than this is uncertain
MAX_BOUNDED_MANUAL_MINUTES = 60
PREFLIGHT_FRESH_SECONDS = 900        # issue-bound prompt release after verification
BOUNDED_KINDS = ("bounded_manual", "bounded_probe")


class OrchestrationError(ValueError):
    """A contract violation; ``code`` is machine-readable."""

    def __init__(self, code, detail, **facts):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.facts = code, detail, facts

    def as_dict(self):
        out = {"error": self.code, "detail": self.detail}
        if self.facts:
            out["facts"] = self.facts
        return out


def utc_now():
    return dt.datetime.now(dt.timezone.utc)


iso = routing.iso
parse_time = routing.parse_time
digest = routing.canonical_digest


def _require(condition, code, detail, **facts):
    if not condition:
        raise OrchestrationError(code, detail, **facts)


# ------------------------------------------------------------------- store

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tasks (
  task_id TEXT PRIMARY KEY,
  submission_key TEXT NOT NULL UNIQUE,
  content_digest TEXT NOT NULL,
  state TEXT NOT NULL,
  version INTEGER NOT NULL,
  priority TEXT NOT NULL,
  deadline TEXT,
  record TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  task_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  at TEXT NOT NULL,
  kind TEXT NOT NULL,
  from_state TEXT,
  to_state TEXT,
  actor TEXT NOT NULL,
  payload TEXT NOT NULL,
  prev_digest TEXT,
  digest TEXT NOT NULL,
  PRIMARY KEY (task_id, seq)
);
CREATE TABLE IF NOT EXISTS attempts (
  attempt_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  number INTEGER NOT NULL,
  state TEXT NOT NULL,
  dispatch_key TEXT NOT NULL UNIQUE,
  worker TEXT NOT NULL,
  workspace_receipt TEXT,
  launch_request_digest TEXT,
  session_id TEXT,
  outcome TEXT,
  created_at TEXT NOT NULL,
  prepared_at TEXT,
  started_at TEXT,
  ended_at TEXT,
  UNIQUE (task_id, number)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_attempt ON attempts(task_id)
  WHERE state IN ('planned', 'dispatch_prepared', 'dispatched', 'dispatch_uncertain');
CREATE UNIQUE INDEX IF NOT EXISTS one_session_per_attempt ON attempts(session_id) WHERE session_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS reservations (
  reservation_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  attempt_id TEXT NOT NULL,
  worker_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  pools TEXT NOT NULL,
  fraction REAL,
  state TEXT NOT NULL,
  observation TEXT,
  fresh_until TEXT,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  closed_at TEXT,
  close_reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_reservation ON reservations(task_id) WHERE state = 'active';
CREATE TABLE IF NOT EXISTS checkpoints (
  checkpoint_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  attempt_id TEXT,
  seq INTEGER NOT NULL,
  commit_sha TEXT,
  verified INTEGER NOT NULL,
  record TEXT NOT NULL,
  recorded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS failures (
  failure_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  attempt_id TEXT,
  record TEXT NOT NULL,
  recorded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS effects (
  effect_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  attempt_id TEXT,
  state TEXT NOT NULL,
  record TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS queue_jobs (
  job_key TEXT PRIMARY KEY,
  seq INTEGER NOT NULL UNIQUE,
  state TEXT NOT NULL,
  record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS handoffs (
  handoff_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  state TEXT NOT NULL,
  record TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
"""


def _dumps(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


# from version -> statements that bring a store to the next one. Version 1 is the first.
MIGRATIONS = {}


def stored_schema_version(path):
    """The schema of an existing store, or None; read without creating or changing anything."""
    if not Path(path).exists():
        return None
    with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    return int(row[0]) if row else None


def migrate_store(path, *, target=None, migrations=None):
    """Create the store, or bring it to this release's schema in one transaction."""
    target = SCHEMA_VERSION if target is None else target
    migrations = MIGRATIONS if migrations is None else migrations
    found = stored_schema_version(path)
    if found is not None and found != target:
        _require(found < target and all(v in migrations for v in range(found, target)), "schema_version_mismatch",
                 "no migration leads from this orchestration database to this release", found=found,
                 expected=target)
        with contextlib.closing(sqlite3.connect(str(path), timeout=30, isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                for version in range(found, target):
                    for statement in migrations[version]:
                        db.execute(statement)
                db.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(target),))
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
    if target == SCHEMA_VERSION:
        Store(path).close()
    return {"from": found, "to": target}


class Store:
    """Transactional orchestration state. One instance per process/connection."""

    def __init__(self, path, *, create=True):
        self.path = Path(path)
        if str(path) != ":memory:":
            if create:
                self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            elif not self.path.exists():
                raise OrchestrationError("store_missing", "orchestration database does not exist",
                                         path=str(self.path))
            old = os.umask(0o077)
            try:
                self.db = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
            finally:
                os.umask(old)
            self.db.execute("PRAGMA journal_mode=WAL")
        else:
            self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.execute("PRAGMA synchronous=FULL")
        with self.transaction():
            for statement in [s for s in SCHEMA.split(";") if s.strip()]:
                self.db.execute(statement)
            row = self.db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if row is None:
                self.db.execute("INSERT INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
            elif int(row["value"]) != SCHEMA_VERSION:
                raise OrchestrationError("schema_version_mismatch", "unsupported orchestration database",
                                         found=row["value"], expected=SCHEMA_VERSION)

    def close(self):
        self.db.close()

    @contextlib.contextmanager
    def transaction(self):
        """One serialized write transaction (BEGIN IMMEDIATE takes the write lock)."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    # ---- rows

    def task_row(self, task_id):
        row = self.db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        _require(row is not None, "task_not_found", "no such task", task_id=task_id)
        return row

    def task(self, task_id):
        row = self.task_row(task_id)
        record = json.loads(row["record"])
        record.update(state=row["state"], version=row["version"], updated_at=row["updated_at"])
        return record

    def active_attempt(self, task_id):
        return self.db.execute(
            "SELECT * FROM attempts WHERE task_id=? AND state IN (?,?,?,?)",
            (task_id, *ACTIVE_ATTEMPT_STATES)).fetchone()

    def latest_attempt(self, task_id):
        return self.db.execute("SELECT * FROM attempts WHERE task_id=? ORDER BY number DESC LIMIT 1",
                               (task_id,)).fetchone()

    def attempt(self, attempt_id):
        row = self.db.execute("SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
        _require(row is not None, "attempt_not_found", "no such attempt", attempt_id=attempt_id)
        return row

    def append_event(self, task_id, kind, now, *, actor, payload=None, from_state=None, to_state=None):
        last = self.db.execute("SELECT seq, digest FROM events WHERE task_id=? ORDER BY seq DESC LIMIT 1",
                               (task_id,)).fetchone()
        seq = (last["seq"] + 1) if last else 1
        prev = last["digest"] if last else None
        body = {"task_id": task_id, "seq": seq, "at": iso(now), "kind": kind, "from": from_state,
                "to": to_state, "actor": actor, "payload": payload or {}, "prev": prev}
        self.db.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (task_id, seq, iso(now), kind, from_state, to_state, actor, _dumps(payload or {}),
                         prev, digest(body)))
        return seq

    def transition(self, task_id, to_state, now, *, actor, kind="transition", payload=None, expect_version=None):
        row = self.task_row(task_id)
        current = row["state"]
        _require(to_state in STATES, "invalid_state", "unknown lifecycle state", state=to_state)
        _require(current not in TERMINAL, "task_terminal", "task is already in a terminal state",
                 state=current)
        _require(to_state in TRANSITIONS[current], "invalid_transition",
                 f"{current} cannot move to {to_state}", from_state=current, to_state=to_state,
                 allowed=sorted(TRANSITIONS[current]))
        if expect_version is not None:
            _require(row["version"] == expect_version, "version_conflict",
                     "task changed since it was read", expected=expect_version, found=row["version"])
        updated = self.db.execute(
            "UPDATE tasks SET state=?, version=version+1, updated_at=? WHERE task_id=? AND version=?",
            (to_state, iso(now), task_id, row["version"]))
        _require(updated.rowcount == 1, "version_conflict", "concurrent update of the task")
        self.append_event(task_id, kind, now, actor=actor, payload=payload, from_state=current, to_state=to_state)
        return current

    def note(self, task_id, kind, now, *, actor, payload=None):
        """Record a non-transition event and bump the task version."""
        self.db.execute("UPDATE tasks SET version=version+1, updated_at=? WHERE task_id=?", (iso(now), task_id))
        self.append_event(task_id, kind, now, actor=actor, payload=payload)

    def update_record(self, task_id, record, now):
        record = {k: v for k, v in record.items() if k not in ("state", "version", "updated_at")}
        self.db.execute("UPDATE tasks SET record=?, updated_at=? WHERE task_id=?",
                        (_dumps(record), iso(now), task_id))

    def verify_history(self, task_id):
        """Recompute the event chain; returns the first broken sequence number or None."""
        prev = None
        for row in self.db.execute("SELECT * FROM events WHERE task_id=? ORDER BY seq", (task_id,)):
            body = {"task_id": task_id, "seq": row["seq"], "at": row["at"], "kind": row["kind"],
                    "from": row["from_state"], "to": row["to_state"], "actor": row["actor"],
                    "payload": json.loads(row["payload"]), "prev": prev}
            if row["prev_digest"] != prev or digest(body) != row["digest"]:
                return row["seq"]
            prev = row["digest"]
        return None


# ------------------------------------------------------------------- tasks

def validate_submission(spec):
    _require(isinstance(spec, dict), "invalid_submission", "submission must be an object")
    objectives = spec.get("objectives")
    _require(isinstance(objectives, list) and objectives and all(isinstance(o, str) and o.strip()
                                                                  for o in objectives),
             "invalid_submission", "objectives must be a nonempty list of statements")
    criteria = spec.get("acceptance_criteria", [])
    _require(isinstance(criteria, list) and all(isinstance(c, str) and c.strip() for c in criteria),
             "invalid_submission", "acceptance_criteria must be a list of statements")
    repository = spec.get("repository")
    if repository is not None:
        _require(isinstance(repository, str) and REPOSITORY.fullmatch(repository), "invalid_submission",
                 "repository must be OWNER/NAME")
        _require(isinstance(spec.get("source_revision"), str) and SHA.fullmatch(spec["source_revision"]),
                 "invalid_submission", "repository tasks need the exact 40-character source revision")
        _require(isinstance(spec.get("task_branch"), str) and BRANCH.fullmatch(spec["task_branch"]),
                 "invalid_submission", "repository tasks need a valid task branch")
    issue = spec.get("issue")
    _require(issue is None or (isinstance(issue, int) and not isinstance(issue, bool) and issue > 0),
             "invalid_submission", "issue must be a positive GitHub issue number")
    priority = spec.get("priority", "normal")
    _require(priority in PRIORITIES, "invalid_submission", "priority must be one of " + ", ".join(PRIORITIES))
    deadline = spec.get("deadline")
    _require(deadline is None or parse_time(deadline) is not None, "invalid_submission",
             "deadline must be an ISO-8601 time with a zone")
    key = spec.get("idempotency_key")
    _require(key is None or (isinstance(key, str) and 0 < len(key) <= 200), "invalid_submission",
             "idempotency_key must be a short string")
    routing_request = dict(spec.get("routing") or {})
    for field in ("complexity", "capabilities", "urgency", "supervision", "expected_minutes",
                  "context_tokens", "data_classification", "beneficiary", "preferred_sponsor",
                  "allow_bounded_probe"):
        if field in spec and field not in routing_request:
            routing_request[field] = spec[field]
    if repository:
        routing_request.setdefault("repository", repository)
        routing_request.setdefault("base_ref", spec["source_revision"])
    routing_request["task_id"] = "pending"
    routing.validate_request(routing_request)  # raises RoutingError on a bad request
    content = {"repository": repository, "issue": issue, "objectives": [o.strip() for o in objectives],
               "source_revision": spec.get("source_revision"), "task_branch": spec.get("task_branch")}
    return content, [c.strip() for c in criteria], priority, deadline, key, routing_request


READ_ONLY_HINTS = ("review", "audit", "inspect", "investigate", "summarize", "summarise", "explain", "report on")


def classify(spec, *, now=None):
    """Deterministic, explainable classification of a web submission.

    Fills only fields the operator left out; explicit fields always win and
    every inferred field is listed with its rule. Unattended supervision is
    refused in this increment.
    """
    now = now or utc_now()
    _require(isinstance(spec, dict), "invalid_submission", "submission must be an object")
    out, inferred = dict(spec), []

    def infer(field, value, rule):
        if field not in spec:
            out[field] = value
            inferred.append({"field": field, "value": value, "rule": rule})

    _require(spec.get("supervision", "supervised") == "supervised", "unattended_dispatch_disabled",
             "unattended dispatch is not enabled in this increment")
    infer("supervision", "supervised", "default: supervised execution")
    text = " ".join(spec.get("objectives") or []).lower()
    if spec.get("repository"):
        read_only = any(h in text for h in READ_ONLY_HINTS) and not any(
            w in text for w in ("implement", "fix", "add ", "change", "update", "refactor", "write"))
        infer("capabilities", ["text", "read-only-development"] if read_only
              else ["text", "supervised-workspace-write"],
              "repository task: " + ("read-only wording" if read_only else "change wording or default"))
    else:
        infer("capabilities", ["text"], "no repository: text only, isolated scratch workspace")
    n = len(spec.get("objectives") or []) + len(spec.get("acceptance_criteria") or [])
    complexity = "trivial" if n <= 1 else "routine" if n <= 5 else "complex"
    infer("complexity", complexity, f"{n} objectives and acceptance criteria")
    infer("expected_minutes", {"trivial": 15, "routine": 45, "complex": 120}[complexity],
          f"default for {complexity}")
    infer("context_tokens", 16384 if complexity != "complex" else 32768, f"default for {complexity}")
    deadline = parse_time(spec.get("deadline")) if spec.get("deadline") else None
    hours = (deadline - now).total_seconds() / 3600 if deadline else None
    if hours is not None and hours <= 24:
        infer("priority", "urgent", "deadline within 24 hours")
        infer("urgency", "high", "deadline within 24 hours")
    elif hours is not None and hours <= 72:
        infer("priority", "high", "deadline within 72 hours")
        infer("urgency", "high", "deadline within 72 hours")
    else:
        infer("priority", "normal", "no near deadline")
        infer("urgency", "normal", "no near deadline")
    infer("data_classification", "internal", "default classification")
    validate_submission(out)  # the classified submission must be acceptable as-is
    return {"submission": out, "inferred": inferred, "explicit": sorted(set(spec) & set(out))}


def task_identity(content, idempotency_key):
    submission_key = "key:" + idempotency_key if idempotency_key else "content:" + digest(content)
    return "task-" + digest(submission_key)[:20], submission_key


# ---------------------------------------------------------------- maintenance

def maintenance_hold(store):
    row = store.db.execute("SELECT value FROM meta WHERE key='maintenance_hold'").fetchone()
    return json.loads(row["value"]) if row else None


def set_maintenance_hold(store, reason, *, now=None, actor="operator"):
    """Stop new work starting before maintenance. Sessions already running are not touched."""
    _require(isinstance(reason, str) and reason.strip(), "reason_required", "say why work is held")
    hold = {"reason": reason.strip()[:300], "actor": actor, "since": iso(now or utc_now())}
    with store.transaction() as db:
        db.execute("INSERT OR REPLACE INTO meta VALUES ('maintenance_hold', ?)", (json.dumps(hold),))
    return hold


def clear_maintenance_hold(store):
    with store.transaction() as db:
        cleared = db.execute("DELETE FROM meta WHERE key='maintenance_hold'").rowcount
    return {"cleared": bool(cleared)}


def require_no_maintenance_hold(store):
    hold = maintenance_hold(store)
    _require(hold is None, "maintenance_hold", "no new work starts while maintenance is held", **(hold or {}))


BROKER_CLIENT = "/usr/local/bin/rootedops-github"


def hold_launch_page(command, db, *args, client=BROKER_CLIENT, runner=subprocess.run):
    """Pass a hold on to the broker so the browser launch page honours it (#368).

    Only for the operator's own store, so a scratch database never holds real launches. ``None`` means
    there is nothing to tell; a failure is reported, because launches would then still be possible.
    """
    if Path(db).resolve() != DEFAULT_DB.resolve() or not Path(client).exists():
        return None
    try:
        done = runner([client, command, *args], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"NOT updated: {type(exc).__name__}"
    return "updated" if done.returncode == 0 else "NOT updated: " + (done.stderr or done.stdout).strip()[-300:]


def unconfirmed_executions(store):
    """Cancelled attempts whose native session has not been seen to stop."""
    out = []
    for row in store.db.execute("SELECT task_id, payload FROM events WHERE kind='execution_unconfirmed' "
                                "ORDER BY task_id, seq").fetchall():
        attempt_id = json.loads(row["payload"])["attempt_id"]
        if not _attempt_events(store, row["task_id"], attempt_id, "execution_stopped"):
            out.append(store.attempt(attempt_id))
    return out


def confirm_stopped(store, task_id, evidence, *, now=None, actor="operator"):
    """The operator attests that a cancelled task's session is no longer executing."""
    now = now or utc_now()
    _require(isinstance(evidence, str) and evidence.strip(), "evidence_required",
             "say how it was established that the session stopped")
    with store.transaction():
        found = [a for a in unconfirmed_executions(store) if a["task_id"] == task_id]
        _require(found, "nothing_unconfirmed", "the task has no execution awaiting confirmation")
        for attempt in found:
            store.note(task_id, "execution_stopped", now, actor=actor,
                       payload={"attempt_id": attempt["attempt_id"], "evidence": evidence.strip()[:300]})
    return {"task_id": task_id, "confirmed": [a["attempt_id"] for a in found]}


def drain_status(store):
    """What maintenance would interrupt, and whether each piece has a verified checkpoint to resume from."""
    rows = store.db.execute("SELECT task_id, attempt_id, state, session_id, worker FROM attempts "
                            "WHERE state IN (?,?,?,?) ORDER BY created_at", ACTIVE_ATTEMPT_STATES).fetchall()
    active = []
    for row in rows:
        worker = json.loads(row["worker"])
        active.append({"task_id": row["task_id"], "attempt_id": row["attempt_id"], "state": row["state"],
                       "session_id": row["session_id"], "linux_account": worker.get("linux_account"),
                       "verified_checkpoint": _latest_verified_checkpoint(store, row["task_id"]) is not None})
    for attempt in unconfirmed_executions(store):
        worker = json.loads(attempt["worker"])
        active.append({"task_id": attempt["task_id"], "attempt_id": attempt["attempt_id"],
                       "state": "cancelled_unconfirmed", "session_id": attempt["session_id"],
                       "linux_account": worker.get("linux_account"),
                       "verified_checkpoint": _latest_verified_checkpoint(store, attempt["task_id"]) is not None})
    return {"hold": maintenance_hold(store), "active": active,
            "drained": not active, "unpreserved": [a["task_id"] for a in active if not a["verified_checkpoint"]]}


def submit(store, spec, *, now=None, actor="operator"):
    """Create a task, or return the existing one for a duplicate submission."""
    now = now or utc_now()
    content, criteria, priority, deadline, key, routing_request = validate_submission(spec)
    task_id, submission_key = task_identity(content, key)
    content_digest = digest({"content": content, "criteria": criteria})
    with store.transaction() as db:
        existing = db.execute("SELECT task_id, content_digest FROM tasks WHERE submission_key=?",
                              (submission_key,)).fetchone()
        if existing:
            _require(existing["content_digest"] == content_digest, "submission_conflict",
                     "this submission key already names a task with different content",
                     task_id=existing["task_id"])
            store.append_event(existing["task_id"], "duplicate_submission", now, actor=actor)
            return {"task_id": existing["task_id"], "duplicate": True, "task": store.task(existing["task_id"])}
        routing_request["task_id"] = task_id
        record = {"schema_version": SCHEMA_VERSION, "kind": TASK_KIND, "task_id": task_id, **content,
                  "acceptance_criteria": [{"id": f"ac-{i + 1}", "text": text, "status": "open"}
                                          for i, text in enumerate(criteria)],
                  "priority": priority, "deadline": iso(parse_time(deadline)) if deadline else None,
                  "routing_request": routing_request, "recommendation": None, "approval": None,
                  "handoff_reason": None, "created_at": iso(now)}
        db.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (task_id, submission_key, content_digest, "submitted", 1, priority, record["deadline"],
                    _dumps(record), iso(now), iso(now)))
        store.append_event(task_id, "submitted", now, actor=actor, to_state="submitted",
                           payload={"submission_key": submission_key})
    return {"task_id": task_id, "duplicate": False, "task": store.task(task_id)}


def queue(store, *, include_terminal=False):
    """Deterministic queue order: priority, deadline, creation time, ID."""
    rank = {p: i for i, p in enumerate(reversed(PRIORITIES))}
    rows = store.db.execute("SELECT task_id, state, priority, deadline, created_at FROM tasks").fetchall()
    items = [dict(r) for r in rows if include_terminal or r["state"] not in TERMINAL]
    items.sort(key=lambda r: (rank[r["priority"]], r["deadline"] or "9999", r["created_at"], r["task_id"]))
    return items


# ------------------------------------------------------------ reservations

def expire_reservations(store, now, *, actor="system"):
    expired = store.db.execute("SELECT * FROM reservations WHERE state='active' AND expires_at<=?",
                               (iso(now),)).fetchall()
    for row in expired:
        store.db.execute("UPDATE reservations SET state='expired', closed_at=?, close_reason=? "
                         "WHERE reservation_id=?", (iso(now), "expired", row["reservation_id"]))
        store.append_event(row["task_id"], "reservation_expired", now, actor=actor,
                           payload={"reservation_id": row["reservation_id"]})
    return [r["reservation_id"] for r in expired]


def housekeeping(store, now):
    """Expire lapsed reservations in a separate commit, so a later refusal keeps it."""
    with store.transaction():
        return expire_reservations(store, now)


def active_ledger(store, *, exclude_task=None):
    """Pool key -> fraction held by active, sized reservations of other tasks."""
    ledger = {}
    for row in store.db.execute("SELECT task_id, pools, fraction FROM reservations WHERE state='active'"):
        if row["task_id"] == exclude_task or row["fraction"] is None:
            continue
        for key in json.loads(row["pools"]):
            ledger[key] = round(ledger.get(key, 0) + row["fraction"], 4)
    return ledger


def _routing_context(routing_state, now):
    """Phase 1 inputs: (policy, ingested state, failure events)."""
    _require(isinstance(routing_state, dict) and "policy" in routing_state and "state" in routing_state,
             "routing_state_required", "a policy and ingested observations are required")
    state = dict(routing_state["state"], now=now)
    state.setdefault("local_health", {})
    return routing_state["policy"], state, list(routing_state.get("failures", ()))


def _excluded(worker, exclusions):
    return worker["worker_id"] in exclusions.get("workers", ()) \
        or worker["harness"] in exclusions.get("harnesses", ()) \
        or (worker.get("host_name"), worker["provider"]) in exclusions.get("host_providers", ())


def _excluded_by(worker, exclusions):
    return worker["worker_id"] in exclusions.get("workers", []) \
        or worker["harness"] in exclusions.get("harnesses", []) \
        or [worker.get("host_name"), worker["provider"]] in exclusions.get("host_providers", [])


def _replacement_gate(store, task, reason=None):
    """Conditions before any worker may take over a task a session worked on.

    Evaluated in the caller's transaction and enforced by ``reserve`` itself,
    so neither ``recommend``/``reserve`` nor a race with ``authorize-handoff``
    can bypass it. Preservation needs a verified receipt for the previous
    attempt's own workspace, verified after that attempt ended.
    """
    db = store.db
    task_id = task["task_id"]
    ran = db.execute("SELECT * FROM attempts WHERE task_id=? AND started_at IS NOT NULL "
                     "ORDER BY number DESC LIMIT 1", (task_id,)).fetchone()
    latest_verified = _latest_verified_checkpoint(store, task_id)
    blockers, preservation = [], "not_applicable"
    if ran is not None and ran["state"] != "ended":
        blockers.append(routing.reason("session_active", "the previous session has not been recorded as ended",
                                       attempt_id=ran["attempt_id"]))
        preservation = "unknown"
    elif task.get("repository"):
        if ran is None:
            preservation = "not_started"  # no session ever ran; the source revision is intact
        elif latest_verified is None:
            blockers.append(routing.reason("checkpoint_unverified", "no verified published checkpoint"))
            preservation = "unverified"
        else:
            receipt = json.loads(latest_verified["record"])["receipt"] or {}
            verified_at = parse_time(receipt.get("verified_at"))
            ended = parse_time(ran["ended_at"])
            previous_ws = (json.loads(ran["workspace_receipt"]) or {}).get("workspace_id") \
                if ran["workspace_receipt"] else None
            newer_unverified = db.execute("SELECT COUNT(*) AS n FROM checkpoints WHERE task_id=? AND seq>? "
                                          "AND verified=0", (task_id, latest_verified["seq"])).fetchone()["n"]
            if newer_unverified:
                blockers.append(routing.reason("checkpoint_unverified",
                                               "a newer checkpoint failed verification (unpublished work)"))
                preservation = "unverified"
            elif previous_ws is not None and receipt.get("workspace_id") != previous_ws:
                blockers.append(routing.reason("checkpoint_workspace_mismatch",
                                               "the verified receipt does not describe the previous attempt's "
                                               "workspace", expected=previous_ws))
                preservation = "unknown"
            elif verified_at is None or ended is None or verified_at < ended:
                blockers.append(routing.reason(
                    "unpublished_state_unknown",
                    "no receipt verified after the previous attempt ended; obtain a #212 inventory of its "
                    "workspace and record it as a checkpoint receipt"))
                preservation = "unknown"
            else:
                preservation = "verified"
    uncertain = _unresolved_effects(store, task_id)
    if uncertain:
        blockers.append(routing.reason("effects_unresolved",
                                       "external effects with uncertain outcome must be resolved by the operator; "
                                       "they are never replayed automatically", effects=uncertain))
    reason = reason or task.get("handoff_reason")
    exclusions = {"workers": [], "harnesses": [], "host_providers": []}
    if ran is not None:
        worker = json.loads(ran["worker"])
        exclusions["workers"].append(worker["worker_id"])
        if reason == "wrong_harness":
            exclusions["harnesses"].append(worker["harness"])
        if reason == "auth_failed":
            # Never rotate to another identity of the same provider account on that host.
            exclusions["host_providers"].append([worker["host_name"], worker["provider"]])
    return {"ran": ran, "latest_verified": latest_verified, "blockers": blockers, "preservation": preservation,
            "uncertain": uncertain, "exclusions": exclusions}


def recommend(store, task_id, routing_state, *, now=None, actor="operator", exclusions=None):
    """Run the Phase 1 recommender against every other active reservation."""
    now = now or utc_now()
    policy, state, failures = _routing_context(routing_state, now)
    exclusions = exclusions or {}
    housekeeping(store, now)
    with store.transaction():
        task = store.task(task_id)
        _require(task["state"] in ("submitted", "recommended", "quota_blocked", "checkpointed",
                                   "awaiting_handoff"),
                 "invalid_transition", f"cannot recommend a task in {task['state']}", state=task["state"])
        _require(store.active_attempt(task_id) is None, "attempt_active",
                 "the task has a live attempt; record its end (session closed, failure or handoff) first")
        gate = _replacement_gate(store, task)
        merged = {k: set(map(tuple, v)) if k == "host_providers" else set(v)
                  for k, v in gate["exclusions"].items()}
        for k, v in exclusions.items():
            merged.setdefault(k, set()).update(map(tuple, v) if k == "host_providers" else v)
        exclusions = merged
        trimmed = dict(policy, workers=[w for w in policy["workers"] if not _excluded(w, exclusions)])
        result = routing.recommend([task["routing_request"]], trimmed, state, failures=failures,
                                   reservations=active_ledger(store, exclude_task=task_id), now=now)[0]
        summary = {"decision": result["decision"], "evaluated_at": result["evaluated_at"],
                   "policy_digest": result["policy_digest"],
                   "worker_id": (result["recommendation"] or {}).get("worker_id"),
                   "recommendation_id": (result["recommendation"] or {}).get("recommendation_id"),
                   "alternatives": result["alternatives"],
                   "exclusions": {k: sorted(list(x) if isinstance(x, tuple) else x for x in v)
                                  for k, v in exclusions.items()}}
        task["recommendation"] = summary
        store.update_record(task_id, task, now)
        if result["recommendation"] and task["state"] != "awaiting_handoff":
            if task["state"] != "recommended":
                store.transition(task_id, "recommended", now, actor=actor, payload=summary)
            else:
                store.note(task_id, "recommended_again", now, actor=actor, payload=summary)
        else:
            store.note(task_id, "recommendation", now, actor=actor, payload=summary)
    return result


def _attempt_identity(task_id, number):
    return f"{task_id}-a{number}", digest(["dispatch", task_id, number])[:32]


def _evaluate_named_worker(store, task, worker_id, routing_state, now):
    policy, state, failures = _routing_context(routing_state, now)
    worker = next((w for w in policy["workers"] if w["worker_id"] == worker_id), None)
    _require(worker is not None, "worker_unknown", "worker is not in the reviewed policy", worker_id=worker_id)
    request = routing.validate_request(dict(task["routing_request"]))
    failure_map = routing.failure_index(failures, state, policy)
    ledger = active_ledger(store, exclude_task=task["task_id"])
    sponsor = routing.preferred_sponsor(request, policy)
    evaluation = routing.evaluate_worker(worker, request, policy, state, now, ledger, failure_map, sponsor)
    return policy, state, worker, request, evaluation


def reserve(store, task_id, worker_id, routing_state, *, now=None, actor="operator", bounded_manual=None,
            approval_hold_seconds=APPROVAL_HOLD_SECONDS, handoff_id=None):
    """Durably claim shared quota for one attempt, or refuse deterministically.

    The Phase 1 evaluation runs inside the write transaction with every other
    active reservation deducted, so two concurrent callers cannot both claim
    the last allowance of a pool: the second sees the first's row.
    """
    require_no_maintenance_hold(store)
    now = now or utc_now()
    housekeeping(store, now)
    with store.transaction() as db:
        require_no_maintenance_hold(store)
        task = store.task(task_id)
        _require(task["state"] in ("recommended", "awaiting_handoff"), "invalid_transition",
                 f"cannot reserve a worker for a task in {task['state']}", state=task["state"])
        existing = db.execute("SELECT reservation_id, worker_id FROM reservations WHERE task_id=? AND state='active'",
                              (task_id,)).fetchone()
        _require(existing is None, "reservation_exists", "the task already holds an active reservation",
                 reservation_id=existing and existing["reservation_id"])
        _require(store.active_attempt(task_id) is None, "attempt_active",
                 "the task already has an active attempt; end or reconcile it first")
        handoff = None
        if task["state"] == "awaiting_handoff" or handoff_id is not None:
            handoff = db.execute("SELECT * FROM handoffs WHERE task_id=? AND state='prepared' "
                                 "ORDER BY created_at DESC LIMIT 1", (task_id,)).fetchone()
            _require(handoff is not None and (handoff_id is None or handoff["handoff_id"] == handoff_id),
                     "handoff_not_prepared", "no current prepared handoff (it may be superseded)")
        policy, state, worker, request, evaluation = _evaluate_named_worker(store, task, worker_id,
                                                                            routing_state, now)
        # The replacement gate is enforced here, in the reserving transaction,
        # for every path: recommend/reserve, authorize-handoff and the CLI.
        gate = _replacement_gate(store, task)
        _require(not gate["blockers"], "handoff_blocked", "a replacement cannot take over this task yet",
                 blockers=gate["blockers"])
        _require(not _excluded_by(worker, gate["exclusions"]), "replacement_excluded",
                 "this worker is excluded after the previous attempt", exclusions=gate["exclusions"])
        assignment = task.get("assignment")
        if assignment:
            account = (routing.host_index(policy).get(worker.get("host_name")) or {}).get("linux_account")
            _require(account in assignment["allowed_accounts"], "worker_not_authorized_for_project",
                     "the project does not authorize this worker account", account=account)
        _require(worker["cost_tier"] != "metered", "paid_resource_disallowed",
                 "metered paid execution is never reserved")
        codes = [r["code"] for r in evaluation["reasons"]] if not evaluation["eligible"] else []
        if bounded_manual is not None:
            _validate_bounded_manual(bounded_manual, worker, request, codes)
            kind, pools, fraction, fresh_until = "bounded_manual", [], None, None
            observation = {"bounded_manual": dict(bounded_manual)}
        else:
            if not evaluation["eligible"]:
                contested = any(r["code"] in ("allowance_insufficient_for_duration", "premium_reserve_protected")
                                for r in evaluation["reasons"]) and active_ledger(store, exclude_task=task_id)
                raise OrchestrationError("reservation_conflict" if contested else "worker_ineligible",
                                         "the worker cannot be reserved for this task",
                                         worker_id=worker_id, reasons=evaluation["reasons"])
            allowance = evaluation["allowance"]
            kind = "bounded_probe" if allowance.get("bounded_probe") else "allowance"
            pools = allowance.get("pools", [])
            fraction = allowance.get("estimated_consumption") if pools else None
            governing = allowance.get("governing_observation")
            observation, fresh_until = None, None
            if governing:
                observation = dict(governing)
                freshness = policy["freshness_seconds"].get(worker["provider"],
                                                            policy["freshness_seconds"]["default"])
                fresh_until = iso(parse_time(governing["observed_at"]) + dt.timedelta(seconds=freshness))
        if kind in BOUNDED_KINDS:
            # Unknown allowance never enters the sized ledger, so at most one
            # bounded execution per worker may be active at a time.
            dup = db.execute("SELECT reservation_id FROM reservations WHERE worker_id=? AND kind IN (?,?) "
                             "AND state='active'", (worker_id, *BOUNDED_KINDS)).fetchone()
            _require(dup is None, "bounded_manual_active" if kind == "bounded_manual" else "bounded_probe_active",
                     "this worker already has an active bounded execution",
                     reservation_id=dup and dup["reservation_id"])
        number = 1 + (db.execute("SELECT COALESCE(MAX(number), 0) AS n FROM attempts WHERE task_id=?",
                                 (task_id,)).fetchone()["n"])
        attempt_id, dispatch_key = _attempt_identity(task_id, number)
        host = routing.host_index(policy).get(worker.get("host_name")) or {}
        worker_facts = {"worker_id": worker_id, "provider": worker["provider"], "harness": worker["harness"],
                        "model": worker.get("model"), "host_name": worker.get("host_name"),
                        "linux_account": host.get("linux_account"), "cost_tier": worker["cost_tier"],
                        "omnigent_host_id": host.get("omnigent_host_id"),
                        # Billing policy comes from the routing policy, never from the launch caller.
                        "paid_models_present": bool(worker.get("paid_models_present")),
                        "zero_cost_enforced": bool(worker.get("zero_cost_enforced")),
                        "free_model_allowlist": worker.get("free_model_allowlist"),
                        "free_only_router_qualified": worker.get("free_only_router_qualified") is True,
                        # Effective limit from RootedOps inventory, known before any inference.
                        "context_window": worker.get("context_window"),
                        "model_assurance": adapter.MODEL_ASSURANCE.get(worker["harness"])}
        db.execute("INSERT INTO attempts (attempt_id, task_id, number, state, dispatch_key, worker, created_at) "
                   "VALUES (?,?,?,?,?,?,?)",
                   (attempt_id, task_id, number, "planned", dispatch_key, _dumps(worker_facts), iso(now)))
        reservation_id = "res-" + digest([task_id, attempt_id, worker_id, iso(now)])[:20]
        expires = now + dt.timedelta(seconds=approval_hold_seconds)
        if fresh_until:
            expires = min(expires, parse_time(fresh_until))
        db.execute("INSERT INTO reservations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (reservation_id, task_id, attempt_id, worker_id, kind, _dumps(pools), fraction, "active",
                    _dumps(observation) if observation else None, fresh_until, iso(now), iso(expires), None, None))
        payload = {"reservation_id": reservation_id, "attempt_id": attempt_id, "worker_id": worker_id,
                   "kind": kind, "pools": pools, "fraction": fraction,
                   "allowance": "unknown" if fraction is None and worker["allowance"] != "local" else "sized",
                   "expires_at": iso(expires)}
        if bounded_manual is not None:
            payload["bounded_manual"] = bounded_manual
        if handoff is not None:
            db.execute("UPDATE handoffs SET state='authorized', updated_at=? WHERE handoff_id=?",
                       (iso(now), handoff["handoff_id"]))
            payload["handoff_id"] = handoff["handoff_id"]
        store.transition(task_id, "awaiting_approval", now, actor=actor, kind="reserved", payload=payload)
    return payload


def _validate_bounded_manual(spec, worker, request, codes):
    _require(isinstance(spec, dict), "bounded_manual_invalid", "bounded manual authorization must be an object")
    approval = spec.get("approval")
    minutes = spec.get("max_minutes")
    _require(isinstance(approval, str) and approval.strip(), "bounded_manual_invalid",
             "an operator approval reference is required")
    _require(isinstance(minutes, int) and not isinstance(minutes, bool)
             and 0 < minutes <= MAX_BOUNDED_MANUAL_MINUTES, "bounded_manual_invalid",
             f"max_minutes must be 1..{MAX_BOUNDED_MANUAL_MINUTES}")
    _require(request["supervision"] == "supervised", "bounded_manual_invalid",
             "bounded manual executions are supervised")
    _require(request["expected_minutes"] <= minutes, "bounded_manual_invalid",
             "the task's expected duration exceeds the authorized bound")
    _require(worker["allowance"] == "undeclared", "bounded_manual_not_applicable",
             "bounded manual execution applies only where allowance is unknown")
    other = [c for c in codes if c != "allowance_unknown"]
    _require(not other, "worker_ineligible", "bounded manual authorization does not override hard boundaries",
             reasons=other)


def release_reservation(store, task_id, *, now=None, actor="operator", reason="released"):
    """Give allowance back. Before dispatch, also retire the planned attempt so the
    task can be recommended again (this is the exit after an approval hold lapses)."""
    now = now or utc_now()
    with store.transaction():
        task = store.task(task_id)
        attempt = store.active_attempt(task_id)
        state = task["state"]
        if state in ("awaiting_approval", "provisioning"):
            _require(attempt is None or attempt["state"] == "planned", "attempt_active",
                     "a dispatch was prepared; reconcile or resolve it before releasing",
                     attempt_state=attempt and attempt["state"])
        released = _close_active_reservation(store, task_id, now, "released", reason, actor)
        if state in ("awaiting_approval", "provisioning"):
            if attempt is not None:
                _end_attempt(store, task_id, attempt["attempt_id"], now, {"released": reason}, actor)
            ran = store.db.execute("SELECT 1 FROM attempts WHERE task_id=? AND started_at IS NOT NULL",
                                   (task_id,)).fetchone()
            target = "awaiting_handoff" if ran else "recommended"
            store.transition(task_id, target, now, actor=actor, kind="released", payload={"reason": reason})
            state = target
    return {"task_id": task_id, "released": released, "state": state}


def _close_active_reservation(store, task_id, now, state, reason, actor):
    row = store.db.execute("SELECT reservation_id FROM reservations WHERE task_id=? AND state='active'",
                           (task_id,)).fetchone()
    if row is None:
        return None
    store.db.execute("UPDATE reservations SET state=?, closed_at=?, close_reason=? WHERE reservation_id=?",
                     (state, iso(now), reason, row["reservation_id"]))
    store.append_event(task_id, f"reservation_{state}", now, actor=actor,
                       payload={"reservation_id": row["reservation_id"], "reason": reason})
    return row["reservation_id"]


def approve(store, task_id, approval_ref, *, now=None, actor="operator",
            grace_seconds=RESERVATION_GRACE_SECONDS):
    """Operator approval: the reservation must still be active and its observation fresh."""
    now = now or utc_now()
    _require(isinstance(approval_ref, str) and approval_ref.strip(), "approval_required",
             "an approval reference is required")
    housekeeping(store, now)
    with store.transaction() as db:
        require_no_maintenance_hold(store)
        task = store.task(task_id)
        _require(task["state"] == "awaiting_approval", "invalid_transition",
                 f"cannot approve a task in {task['state']}", state=task["state"])
        res = db.execute("SELECT * FROM reservations WHERE task_id=? AND state='active'", (task_id,)).fetchone()
        _require(res is not None, "reservation_missing",
                 "no active reservation; it expired or was released, reserve again")
        if res["fresh_until"]:
            _require(parse_time(res["fresh_until"]) > now, "reservation_observation_stale",
                     "the allowance observation behind this reservation is no longer fresh; reserve again",
                     fresh_until=res["fresh_until"])
        minutes = task["routing_request"].get("expected_minutes", 30)
        expires = now + dt.timedelta(minutes=minutes, seconds=grace_seconds)
        db.execute("UPDATE reservations SET expires_at=? WHERE reservation_id=?", (iso(expires),
                                                                                  res["reservation_id"]))
        task["approval"] = {"reference": approval_ref.strip(), "approved_at": iso(now), "by": actor,
                            "reservation_id": res["reservation_id"]}
        store.update_record(task_id, task, now)
        store.transition(task_id, "provisioning", now, actor=actor, kind="approved",
                         payload={"approval": approval_ref.strip(), "reservation_id": res["reservation_id"],
                                  "expires_at": iso(expires)})
    return {"task_id": task_id, "state": "provisioning", "reservation_expires_at": iso(expires)}


# ------------------------------------------------- workspace and dispatch

def workspace_request(store, task_id):
    """#212 workspace request for the task's planned attempt (consumer: #212 provisioning).

    Repository tasks get an isolated worktree at an exact SHA: the source
    revision, or on handoff the latest verified published checkpoint on the
    existing task branch. Tasks without a repository get an isolated scratch
    directory, so every external-host launch has a provisioned workspace.
    """
    task = store.task(task_id)
    attempt = store.active_attempt(task_id)
    _require(attempt is not None, "attempt_missing", "the task has no planned attempt")
    worker = json.loads(attempt["worker"])
    request = {"schema_version": SCHEMA_VERSION, "kind": WORKSPACE_REQUEST_KIND,
               "task_id": task_id, "attempt_id": attempt["attempt_id"], "dispatch_key": attempt["dispatch_key"],
               "owner_linux_account": worker["linux_account"], "omnigent_host_name": worker["host_name"],
               "recommendation_id": (task.get("recommendation") or {}).get("recommendation_id")}
    if task.get("repository"):
        base = _latest_verified_checkpoint(store, task_id)
        request.update({
            "workspace_type": "repository", "repository": task["repository"],
            "base_sha": base["commit_sha"] if base else task["source_revision"], "branch": task["task_branch"],
            "existing_branch": base is not None,
            "write_access": routing.requires_write(routing.validate_request(dict(task["routing_request"])))})
        if (task.get("assignment") or {}).get("git_auth") == "github-app":
            request["git_auth"] = "github-app"
            extra = _additional_repositories(store, task_id, attempt["attempt_id"])
            if extra:
                request["additional_repositories"] = extra
    else:
        request["workspace_type"] = "scratch"
    request["request_digest"] = digest(request)
    return request


def _additional_repositories(store, task_id, attempt_id):
    """Further repositories recorded for this attempt, from the task's tamper-evident history (#344)."""
    rows = store.db.execute("SELECT payload FROM events WHERE task_id=? AND kind='additional_repositories' "
                            "ORDER BY seq DESC", (task_id,))
    found = (json.loads(r["payload"]) for r in rows)
    return next((p["repositories"] for p in found if p["attempt_id"] == attempt_id), None)


RECEIPT_COUNTS = ("dirty_count", "untracked_count", "stash_count", "unpublished_commits")


def validate_workspace_receipt(receipt, request):
    """Check a #212 receipt against the request; returns a list of reasons (empty = valid)."""
    problems = []
    if not isinstance(receipt, dict) or receipt.get("kind") != WORKSPACE_RECEIPT_KIND:
        return [routing.reason("workspace_receipt_invalid", "not a rootedops.workspace_receipt")]
    wtype = request.get("workspace_type", "repository")
    expect = {"request_digest": request["request_digest"], "task_id": request["task_id"],
              "attempt_id": request["attempt_id"], "dispatch_key": request["dispatch_key"],
              "linux_account": request["owner_linux_account"], "omnigent_host_name": request["omnigent_host_name"],
              "workspace_type": wtype}
    if wtype == "repository":
        expect.update({"repository": request["repository"], "branch": request["branch"],
                       "base_rev": request["base_sha"], "head_rev": request["base_sha"]})
    for key, value in expect.items():
        if receipt.get(key) != value:
            problems.append(routing.reason("workspace_receipt_mismatch", f"receipt {key} does not match the request",
                                           field=key))
    if not (isinstance(receipt.get("workspace_id"), str) and re.fullmatch(r"ws-[0-9a-f]{16}",
                                                                          receipt["workspace_id"])):
        problems.append(routing.reason("workspace_receipt_invalid", "workspace_id must be a #212 ws- identifier"))
    if not (isinstance(receipt.get("path"), str) and receipt["path"].startswith("/") and "~" not in receipt["path"]):
        problems.append(routing.reason("workspace_receipt_invalid", "path must be absolute on the worker host"))
    for key in RECEIPT_COUNTS:
        if receipt.get(key) != 0:
            problems.append(routing.reason("workspace_not_clean", "a new workspace must start clean", field=key))
    if wtype == "repository":
        if receipt.get("start_verified") is not True:
            problems.append(routing.reason("workspace_start_unverified",
                                           "the provisioner did not verify the exact starting commit"))
        auth = receipt.get("authorization") or {}
        if auth.get("read") != "verified_fetch":
            problems.append(routing.reason("repository_authorization_unverified",
                                           "read access to the repository was not verified"))
        if request["write_access"] and auth.get("write") != "verified_push_dry_run":
            problems.append(routing.reason("repository_authorization_unverified",
                                           "write access to the task branch was not verified"))
    if request.get("git_auth") and receipt.get("git_auth") != request["git_auth"]:
        problems.append(routing.reason("workspace_git_auth_mismatch",
                                       "this task uses the GitHub App broker; its workspace must be provisioned "
                                       "for it (never with the account's SSH keys)"))
    wanted = request.get("additional_repositories") or []
    found = receipt.get("additional_workspaces") or []
    if [(w["repository"], w["base_sha"], w["branch"]) for w in wanted] != [
            (w.get("repository"), w.get("head_rev"), w.get("branch")) for w in found if isinstance(w, dict)]:
        problems.append(routing.reason("workspace_receipt_mismatch",
                                       "the additional repositories were not provisioned as requested",
                                       field="additional_workspaces"))
    else:
        for want, have in zip(wanted, found):
            auth = have.get("authorization") or {}
            if (have.get("path") != str(Path(str(receipt.get("path"))).parent / want["repository"].split("/")[-1])
                    or any(have.get(k) != 0 for k in RECEIPT_COUNTS) or auth.get("read") != "verified_fetch"
                    or (want["write_access"] and auth.get("write") != "verified_push_dry_run")):
                problems.append(routing.reason("workspace_receipt_mismatch", "an additional workspace is unclean, "
                                               "misplaced or unverified", field=want["repository"]))
    provisioner = receipt.get("provisioner")
    if not (isinstance(provisioner, dict) and isinstance(provisioner.get("name"), str)
            and isinstance(provisioner.get("revision"), str)):
        problems.append(routing.reason("workspace_receipt_invalid", "provisioner name and revision are required"))
    return problems


def provision(store, task_id, provisioner, *, now=None, actor="provisioner"):
    """Provision the planned attempt's workspace through ``provisioner`` and record it.

    ``provisioner(request) -> receipt`` runs as the worker account (see
    ai_workspace_cleanup.provision_task_workspace / invoke_worker_provision).
    A refusal is recorded durably and the task stays in ``provisioning``; the
    operator may retry or release the reservation. Idempotent: an attempt that
    already has a receipt is returned unchanged.
    """
    now = now or utc_now()
    with store.transaction():
        require_no_maintenance_hold(store)
        task = store.task(task_id)
        _require(task["state"] == "provisioning", "invalid_transition",
                 "workspaces are provisioned after approval", state=task["state"])
        attempt = store.active_attempt(task_id)
        _require(attempt is not None, "attempt_missing", "the task has no planned attempt")
        if attempt["workspace_receipt"]:
            receipt = json.loads(attempt["workspace_receipt"])
            return {"task_id": task_id, "attempt_id": attempt["attempt_id"],
                    "workspace_id": receipt["workspace_id"], "already_provisioned": True}
        request = workspace_request(store, task_id)
    # The provisioner runs outside the store transaction: it may take minutes.
    try:
        receipt = provisioner(request)
    except Exception as exc:  # noqa: BLE001 - every refusal is recorded, never swallowed
        code = getattr(exc, "code", None) or "workspace_provision_failed"
        facts = getattr(exc, "facts", None) or {}
        with store.transaction():
            store.note(task_id, "workspace_provision_failed", now, actor=actor,
                       payload={"attempt_id": request["attempt_id"], "error": code, "facts": facts})
        raise OrchestrationError("workspace_provision_failed", "the worker refused or failed provisioning",
                                 cause=code, **({"facts": facts} if facts else {})) from None
    out = record_workspace(store, task_id, receipt, now=now, actor=actor)
    return dict(out, already_provisioned=False)


def record_workspace(store, task_id, receipt, *, now=None, actor="operator"):
    now = now or utc_now()
    with store.transaction() as db:
        task = store.task(task_id)
        _require(task["state"] == "provisioning", "invalid_transition",
                 "a workspace receipt is recorded while provisioning", state=task["state"])
        request = workspace_request(store, task_id)
        problems = validate_workspace_receipt(receipt, request)
        _require(not problems, "workspace_receipt_rejected", "the workspace receipt does not satisfy the request",
                 reasons=problems)
        attempt = store.active_attempt(task_id)
        db.execute("UPDATE attempts SET workspace_receipt=? WHERE attempt_id=?", (_dumps(receipt),
                                                                                 attempt["attempt_id"]))
        store.note(task_id, "workspace_recorded", now, actor=actor,
                   payload={"attempt_id": attempt["attempt_id"], "workspace_id": receipt["workspace_id"]})
    return {"task_id": task_id, "attempt_id": attempt["attempt_id"], "workspace_id": receipt["workspace_id"]}


BILLING_KEYS = ("authorization_id",)


def _trusted_authorization(attempt, worker, billing, now):
    """Resolve ``billing`` to a record in the issuer-owned registry that covers exactly this attempt."""
    record = None
    records = authz.load_registry(os.environ.get("ROOTEDOPS_AUTHZ_REGISTRY") or authz.DEFAULT_REGISTRY,
                                  authz.trusted_uids())
    record = next((r for r in records if r["authorization_id"] == billing.get("authorization_id")), None)
    if record is None:
        raise authz.Refused("workspace_not_provisioned", "no such authorization")
    if record.get("state") != "active":
        raise authz.Refused("authorization_revoked")
    if record.get("purpose") == authz.QUALIFICATION:
        raise authz.Refused("model_not_qualified", "a qualification grant never authorizes ordinary dispatch")
    if record.get("linux_account") != worker.get("linux_account"):
        raise authz.Refused("host_not_eligible", "authorization is for another Linux account")
    host = record.get("host") or {}
    if host.get("host_name") != worker.get("host_name") or \
            (worker.get("omnigent_host_id") and host.get("host_id") != worker["omnigent_host_id"]):
        raise authz.Refused("host_not_eligible", "authorization is for another host")
    receipt = json.loads(attempt["workspace_receipt"]) if attempt["workspace_receipt"] else {}
    if record.get("session_id") and attempt["session_id"] and record["session_id"] != attempt["session_id"]:
        raise authz.Refused("workspace_not_provisioned", "authorization is bound to another session")
    if receipt.get("path") != record.get("workspace"):
        raise authz.Refused("workspace_not_provisioned", "authorization is for another directory")
    when = authz.parse_time(now) if isinstance(now, str) else now
    authz.check_current(record, now=when)
    route = authz.check_route(record, harness=worker.get("harness"), model=worker.get("model"), now=when)
    if guard.canonical_provider(route.get("provider")) != \
            guard.canonical_provider(worker.get("provider")):
        raise authz.Refused("billing_stale", "evidence is for another provider")
    return record, route


def authorize_billing(store, task_id, billing, *, now, actor, stage):
    """Fail-closed billing authorization for the active attempt; returns the decision.

    ``billing`` only *names* an authorization (``{"authorization_id": ...}``). The evidence itself - environment,
    billing status, qualification and allowance - is read from the issuer-owned registry written by
    ``ai_session_authorize.py``; nothing the caller asserts is evidence. This orchestrator runs as its caller and is
    not itself a security boundary: the server and host gates are.
    """
    attempt = store.active_attempt(task_id)
    _require(attempt is not None, "attempt_missing", "the task has no planned attempt")
    worker = json.loads(attempt["worker"])
    record = route = None
    if not isinstance(billing, dict):
        reasons = [{"code": "billing_authorization_missing",
                    "detail": "no authorization was named; unknown billing is never free"}]
    else:
        unknown = sorted(set(billing) - set(BILLING_KEYS))
        _require(not unknown, "billing_input_invalid", "caller-supplied billing evidence is not accepted",
                 fields=unknown)
        try:
            record, route = _trusted_authorization(attempt, worker, billing, now)
            reasons = []
        except authz.Refused as exc:
            reasons = [{"code": exc.code, "detail": exc.message}]
    decision = {"allowed": not reasons, "reasons": reasons,
                "authorization_id": record and record["authorization_id"],
                "billing_status": route and route["billing_status"]}
    event = {"attempt_id": attempt["attempt_id"], "stage": stage, "allowed": decision["allowed"],
             "authorization_id": decision["authorization_id"], "reasons": [r["code"] for r in reasons],
             "decision_digest": digest(decision)}
    with store.transaction():
        store.note(task_id, "billing_authorized" if decision["allowed"] else "billing_refused", now, actor=actor,
                   payload=event)
    _billing_credentials(store, task_id, attempt["attempt_id"], decision["allowed"], now, actor)
    if not decision["allowed"]:
        raise OrchestrationError("billing_refused", "billing eligibility is not verified; nothing was launched",
                                 stage=stage, reasons=reasons)
    return decision


def _billing_credentials(store, task_id, attempt_id, allowed, now, actor):
    """Hold the attempt's broker access while billing is refused and restore it once billing passes (#317).

    The broker assignment exists before billing can be checked, because the authorization is issued for the
    provisioned directory. A session whose prompt was already released is never interrupted here.
    """
    task = store.task(task_id)
    if (task.get("assignment") or {}).get("git_auth") != "github-app" \
            or _attempt_events(store, task_id, attempt_id, "prompt_released"):
        return
    seen = _attempt_events(store, task_id, attempt_id, "billing_credentials")
    held = bool(seen) and seen[-1]["state"] == "suspended"
    if allowed and (not held or task["state"] == "paused"):
        return
    op = "resume" if allowed else "suspend"
    broker = _load("omnigent_github_broker", "omnigent_github_broker.py")
    try:
        broker.call(op, {"id": attempt_id} if allowed else {"id": attempt_id, "reason": "billing_refused"})
        state = "resumed" if allowed else "suspended"
    except (broker.Refused, OSError, ValueError):
        state = op + "_failed"
    with store.transaction():
        store.note(task_id, "billing_credentials", now, actor=actor,
                   payload={"attempt_id": attempt_id, "state": state})


def prepare_dispatch(store, task_id, capabilities, *, now=None, actor="operator", permission_mode=None,
                     features=(), accept_first_turn_model_check=False, billing=None,
                     require_session_workspace=True):
    """Build and validate the Omnigent launch request; record it once per attempt.

    Idempotent for the same request. A second, different request for the same
    attempt, or any request after a session exists, is refused. Nothing is sent.
    Billing eligibility (``billing``) is required and checked first. A repository task must carry an independent
    session-workspace receipt (``require_session_workspace``); a shared or linked worktree is refused, never used as a
    silent fallback. Only deliberately legacy callers (tests) pass ``False``.
    """
    now = now or utc_now()
    require_no_maintenance_hold(store)
    authorize_billing(store, task_id, billing, now=now, actor=actor, stage="prepare_dispatch")
    with store.transaction() as db:
        require_no_maintenance_hold(store)
        task = store.task(task_id)
        _require(task["state"] == "provisioning", "invalid_transition",
                 "dispatch is prepared while provisioning", state=task["state"])
        attempt = store.active_attempt(task_id)
        _require(attempt is not None, "attempt_missing", "the task has no planned attempt")
        _require(attempt["state"] in ("planned", "dispatch_prepared"), "duplicate_dispatch",
                 "this attempt has already been dispatched or is uncertain", attempt_state=attempt["state"])
        res = db.execute("SELECT * FROM reservations WHERE task_id=? AND state='active'", (task_id,)).fetchone()
        _require(res is not None, "reservation_missing", "no active reservation for this attempt")
        worker = json.loads(attempt["worker"])
        receipt = json.loads(attempt["workspace_receipt"]) if attempt["workspace_receipt"] else None
        _require(receipt is not None, "workspace_receipt_missing",
                 "every launch needs a provisioned workspace receipt (repository worktree or scratch)")
        request = adapter.build_launch_request(
            task=task, attempt={"attempt_id": attempt["attempt_id"], "dispatch_key": attempt["dispatch_key"],
                                "number": attempt["number"]},
            worker=worker, workspace_receipt=receipt, capabilities=capabilities, permission_mode=permission_mode,
            features=tuple(features), now=now, accept_first_turn_model_check=accept_first_turn_model_check,
            require_session_workspace=require_session_workspace,
            bounded_minutes=(json.loads(res["observation"]).get("bounded_manual") or {}).get("max_minutes")
            if res["observation"] else None)
        request_digest = digest(request)
        if attempt["state"] == "dispatch_prepared":
            _require(attempt["launch_request_digest"] == request_digest, "duplicate_dispatch",
                     "a different launch request was already prepared for this attempt")
            return {"task_id": task_id, "attempt_id": attempt["attempt_id"], "launch_request": request,
                    "already_prepared": True, "dispatch": adapter.DISPATCH_DISABLED}
        db.execute("UPDATE attempts SET state='dispatch_prepared', launch_request_digest=?, prepared_at=? "
                   "WHERE attempt_id=?", (request_digest, iso(now), attempt["attempt_id"]))
        store.note(task_id, "dispatch_prepared", now, actor=actor,
                   payload={"attempt_id": attempt["attempt_id"], "launch_request_digest": request_digest,
                            "model": worker["model"], "model_assurance": request["labels"][adapter.LABEL_ASSURANCE],
                            "context_limit": worker.get("context_window"),
                            "first_turn_model_check_accepted": bool(accept_first_turn_model_check),
                            "billing_authorized": True})
    return {"task_id": task_id, "attempt_id": attempt["attempt_id"], "launch_request": request,
            "already_prepared": False, "dispatch": adapter.DISPATCH_DISABLED}


def record_session(store, task_id, session, *, now=None, actor="operator"):
    """Record an observed Omnigent session for the active attempt (synthetic in this increment)."""
    now = now or utc_now()
    observed = adapter.interpret_session(session)
    duplicate = None
    with store.transaction() as db:
        task = store.task(task_id)
        attempt = store.active_attempt(task_id)
        _require(attempt is not None, "attempt_missing", "the task has no active attempt")
        _require(observed["dispatch_key"] == attempt["dispatch_key"], "session_mismatch",
                 "the session's dispatch label does not belong to this attempt")
        if attempt["session_id"] and attempt["session_id"] != observed["session_id"]:
            db.execute("UPDATE attempts SET state='dispatch_uncertain' WHERE attempt_id=?", (attempt["attempt_id"],))
            store.note(task_id, "duplicate_session_detected", now, actor=actor,
                       payload={"attempt_id": attempt["attempt_id"], "sessions": [attempt["session_id"],
                                                                                   observed["session_id"]]})
            duplicate = [attempt["session_id"], observed["session_id"]]
        else:
            _require(attempt["state"] in ("dispatch_prepared", "dispatched", "dispatch_uncertain"),
                     "dispatch_not_prepared", "a session can only follow a prepared dispatch")
            if attempt["state"] == "dispatch_uncertain" and attempt["session_id"] is not None:
                raise OrchestrationError("duplicate_dispatch", "the attempt is under operator review for "
                                         "duplicate sessions", session_id=attempt["session_id"])
            if attempt["session_id"] is None:
                db.execute("UPDATE attempts SET state='dispatched', session_id=?, started_at=? WHERE attempt_id=?",
                           (observed["session_id"], iso(now), attempt["attempt_id"]))
            result = _apply_session_status(store, task, attempt["attempt_id"], observed, now, actor)
    if duplicate:
        # Raised after commit so the uncertain marking persists.
        raise OrchestrationError("duplicate_dispatch", "two sessions carry one dispatch key; operator review",
                                 sessions=duplicate)
    return result


def _apply_session_status(store, task, attempt_id, observed, now, actor):
    task_id = task["task_id"]
    current = store.task(task_id)["state"]
    status = observed["status"]
    payload = {"attempt_id": attempt_id, "session_id": observed["session_id"], "session_status": status}
    if status in ("running", "idle"):
        target = "running"
    elif status == "approval_pending":
        target = "approval_blocked"
    elif status == "failed":
        failure = _failure_record(task_id, attempt_id, {"code": observed.get("failure_code"),
                                                         "occurred_at": iso(now)}, now)
        return _apply_failure(store, task_id, attempt_id, failure, now, actor)
    elif status in ("closed", "completed"):
        _end_attempt(store, task_id, attempt_id, now, {"session_status": status}, actor)
        gate = _replacement_gate(store, store.task(task_id))
        target = "checkpointed" if not gate["blockers"] else "awaiting_handoff"
        if target == "awaiting_handoff":
            _set_handoff_reason(store, task_id, "session_ended", now)
    elif status == "disconnected":
        # Host offline but resumable: recoverable, so pause rather than hand off.
        target = "paused" if current == "running" else current
    elif status == "missing":
        failure = _failure_record(task_id, attempt_id, {"code": "session_not_found", "occurred_at": iso(now)}, now)
        return _apply_failure(store, task_id, attempt_id, failure, now, actor)
    else:
        store.note(task_id, "session_status_unknown", now, actor=actor, payload=payload)
        return {"task_id": task_id, "state": current, "session_status": status, "action": "none"}
    if target != current and target not in TRANSITIONS.get(current, set()):
        store.note(task_id, "session_status_unapplied", now, actor=actor, payload=dict(payload, target=target))
        return {"task_id": task_id, "state": current, "session_status": status, "action": "operator_review"}
    if target != current:
        store.transition(task_id, target, now, actor=actor, kind="session_status", payload=payload)
    else:
        store.note(task_id, "session_status", now, actor=actor, payload=payload)
    return {"task_id": task_id, "state": target, "session_status": status}


def _attempt_events(store, task_id, attempt_id, kind):
    rows = store.db.execute("SELECT payload FROM events WHERE task_id=? AND kind=? ORDER BY seq",
                            (task_id, kind)).fetchall()
    return [p for p in (json.loads(r["payload"]) for r in rows) if p.get("attempt_id") == attempt_id]


def verify_model(store, task_id, snapshot, *, now=None, actor="reconcile"):
    """Check the session's effective model against the attempt's pinned model.

    Runs after the session is recorded and again after the first task turn.
    A mismatch is a structured ``model_mismatch`` failure (the attempt ends,
    the conversation is kept, and the task awaits an explicit handoff); the
    task prompt is never sent to an unverified or substituted model.
    """
    now = now or utc_now()
    with store.transaction():
        attempt = store.active_attempt(task_id)
        _require(attempt is not None and attempt["session_id"], "session_missing",
                 "the attempt has no recorded session")
        _require(snapshot.get("id") == attempt["session_id"], "session_mismatch",
                 "the snapshot is for another session")
        worker = json.loads(attempt["worker"])
        intended = {"model_override": worker["model"],
                    "labels": {adapter.LABEL_ASSURANCE: worker.get("model_assurance"),
                               adapter.LABEL_CONTEXT: str(worker.get("context_window") or 0)}}
        result = adapter.verify_session_model(snapshot, intended)
        store.note(task_id, "model_check", now, actor=actor,
                   payload={"attempt_id": attempt["attempt_id"], **result})
    if result["status"] == "mismatch":
        record_failure(store, task_id, {"code": "model_mismatch"}, now=now, actor=actor)
    return result


def compose_prompt(task, worker, workspace_receipt):
    """The task prompt, built from the durable task record (never from a conversation)."""
    lines = [f"RootedOps task {task['task_id']}" + (f" (issue #{task['issue']})" if task.get("issue") else ""), "",
             "Objectives:"] + [f"- {o}" for o in task["objectives"]]
    if task.get("acceptance_criteria"):
        lines += ["", "Acceptance criteria:"] + [f"- {c['id']}: {c['text']}" if isinstance(c, dict) else f"- {c}"
                                                 for c in task["acceptance_criteria"]]
    if task.get("repository"):
        lines += ["", f"Repository {task['repository']}, branch {task['task_branch']}, starting at "
                      f"{workspace_receipt.get('base_rev')} in {workspace_receipt.get('path')}.",
                  "Commit and push verified checkpoints to this branch; do not merge, deploy or change "
                  "production services."]
        for extra in workspace_receipt.get("additional_workspaces") or []:
            lines.append(f"Also in this task: {extra['repository']}, branch {extra['branch']}, starting at "
                         f"{extra['head_rev']} in {extra['path']}.")
    if task.get("assignment"):
        lines += ["", *task["assignment"]["prompt_rules"]]
    lines += ["", f"Execution: {worker['host_name']} as {worker['linux_account']}, {worker['harness']} with "
                  f"{worker['model']}; effective context limit {worker.get('context_window')} tokens."]
    return "\n".join(lines)


def release_prompt(store, task_id, *, now=None, actor="operator", billing=None):
    """Release the task prompt for the active session exactly once.

    Requires a verified effective model, or for launch-flag harnesses an
    operator-accepted first-turn check (verify_model must run again after that
    turn). Sending stays disabled in this increment; the result is the exact
    message an operator or a supervised dispatcher would send. Billing
    eligibility is re-verified now (credentials, allowance and evidence can
    change after launch); a refusal releases nothing.
    """
    require_no_maintenance_hold(store)
    now = now or utc_now()
    authorize_billing(store, task_id, billing, now=now, actor=actor, stage="release_prompt")
    with store.transaction():
        require_no_maintenance_hold(store)
        task = store.task(task_id)
        attempt = store.active_attempt(task_id)
        _require(attempt is not None and attempt["session_id"] and attempt["state"] == "dispatched",
                 "session_missing", "the prompt is released only to a recorded session")
        aid = attempt["attempt_id"]
        _require(not _attempt_events(store, task_id, aid, "prompt_released"), "prompt_already_released",
                 "the task prompt was already released for this attempt; it is never sent twice")
        checks = _attempt_events(store, task_id, aid, "model_check")
        status = checks[-1]["status"] if checks else None
        prepared = _attempt_events(store, task_id, aid, "dispatch_prepared")
        _require(bool(prepared and prepared[-1].get("billing_authorized")), "billing_not_authorized",
                 "the dispatch was prepared without a billing authorization; prepare it again")
        accepted = bool(prepared and prepared[-1].get("first_turn_model_check_accepted"))
        _require(status == "verified" or (status == "first_turn" and accepted), "model_unverified",
                 "the session's effective model is not verified", model_status=status)
        if task.get("assignment"):
            seen = _attempt_events(store, task_id, aid, "assignment_preflight")
            last = seen[-1] if seen else {}
            _require(last.get("session_id") == attempt["session_id"]
                     and last.get("scope") == task["assignment"]["scope"]
                     and 0 <= (now - parse_time(last["checked_at"])).total_seconds() <= PREFLIGHT_FRESH_SECONDS,
                     "preflight_required", "issue scope, workspace and session need a current preflight "
                     "(ai_issue_lifecycle.py prompt)")
        worker = json.loads(attempt["worker"])
        receipt = json.loads(attempt["workspace_receipt"])
        message = compose_prompt(task, worker, receipt)
        store.note(task_id, "prompt_released", now, actor=actor,
                   payload={"attempt_id": aid, "session_id": attempt["session_id"], "model_status": status,
                            "message_digest": digest(message)})
    return {"task_id": task_id, "attempt_id": aid, "session_id": attempt["session_id"], "message": message,
            "model_status": status, "send": adapter.DISPATCH_DISABLED}


def _end_attempt(store, task_id, attempt_id, now, outcome, actor):
    attempt = store.attempt(attempt_id)
    if attempt["state"] == "ended":
        return
    store.db.execute("UPDATE attempts SET state='ended', ended_at=?, outcome=? WHERE attempt_id=?",
                     (iso(now), _dumps(outcome), attempt_id))
    # Use of the allowance is now reflected in the provider; stop deducting it
    # only once a newer observation is taken (reconciliation, not here).
    _close_active_reservation(store, task_id, now, "consumed", "attempt_ended", actor)
    for effect in store.db.execute("SELECT effect_id FROM effects WHERE attempt_id=? AND state='intended'",
                                   (attempt_id,)).fetchall():
        store.db.execute("UPDATE effects SET state='uncertain', updated_at=? WHERE effect_id=?",
                         (iso(now), effect["effect_id"]))
        store.append_event(task_id, "effect_uncertain", now, actor="system",
                           payload={"effect_id": effect["effect_id"], "attempt_id": attempt_id})


# ------------------------------------------------------- failures, effects

def _failure_record(task_id, attempt_id, event, now):
    code = event.get("code") if isinstance(event, dict) else None
    if code in ORCHESTRATION_FAILURES:
        category = ORCHESTRATION_FAILURES[code]
        classified = {"code": code, "category": category, "allowance_effect": "none",
                      "occurred_at": iso(parse_time(event.get("occurred_at")) or now)}
    else:
        classified = routing.classify_failure(dict(event or {}), now=now)
        classified.pop("kind", None)
        classified.pop("schema_version", None)
    effects = event.get("external_effects", "none") if isinstance(event, dict) else "none"
    _require(effects in ("none", "confirmed", "uncertain"), "invalid_failure",
             "external_effects must be none, confirmed or uncertain")
    record = {"task_id": task_id, "attempt_id": attempt_id, **classified, "external_effects": effects,
              "terminal": bool(event.get("terminal")) if isinstance(event, dict) else False}
    if isinstance(event, dict) and isinstance(event.get("tests"), list):
        record["tests"] = event["tests"]
    record["failure_id"] = "fail-" + digest(record)[:20]
    return record


def record_failure(store, task_id, event, *, now=None, actor="operator"):
    """Record a structured failure of the active (or latest) attempt and move the task."""
    now = now or utc_now()
    with store.transaction():
        attempt = store.active_attempt(task_id) or store.latest_attempt(task_id)
        attempt_id = attempt["attempt_id"] if attempt else None
        failure = _failure_record(task_id, attempt_id, event, now)
        return _apply_failure(store, task_id, attempt_id, failure, now, actor)


def _apply_failure(store, task_id, attempt_id, failure, now, actor):
    dup = store.db.execute("SELECT failure_id FROM failures WHERE failure_id=?", (failure["failure_id"],)).fetchone()
    task = store.task(task_id)
    if dup:
        return {"task_id": task_id, "state": task["state"], "failure": failure, "duplicate": True}
    store.db.execute("INSERT INTO failures VALUES (?,?,?,?,?)",
                     (failure["failure_id"], task_id, attempt_id, _dumps(failure), iso(now)))
    if failure["external_effects"] == "uncertain":
        effect_id = "eff-" + digest([failure["failure_id"], "uncertain"])[:20]
        store.db.execute("INSERT OR IGNORE INTO effects VALUES (?,?,?,?,?,?)",
                         (effect_id, task_id, attempt_id, "uncertain",
                          _dumps({"kind": "unknown", "source": failure["failure_id"],
                                  "detail": "failure reported uncertain external effects"}), iso(now)))
    category = failure["category"]
    target, handoff_reason = CATEGORY_EFFECT.get(category, (None, None))
    if failure["terminal"]:
        target, handoff_reason = "failed", None
    ends_attempt = target is not None and target != "quota_blocked" or category == "quota_exhausted" \
        or failure["terminal"]
    if attempt_id and ends_attempt:
        _end_attempt(store, task_id, attempt_id, now, {"failure_id": failure["failure_id"],
                                                       "category": category}, actor)
    if handoff_reason:
        _set_handoff_reason(store, task_id, handoff_reason, now)
    current = store.task(task_id)["state"]
    payload = {"failure_id": failure["failure_id"], "category": category, "code": failure.get("code")}
    if target and target != current and target in TRANSITIONS.get(current, set()):
        store.transition(task_id, target, now, actor=actor, kind="failure", payload=payload)
        current = target
    else:
        store.note(task_id, "failure", now, actor=actor, payload=payload)
    return {"task_id": task_id, "state": current, "failure": failure, "duplicate": False}


def _set_handoff_reason(store, task_id, reason, now):
    task = store.task(task_id)
    task["handoff_reason"] = reason
    store.update_record(task_id, task, now)


def record_effect(store, task_id, effect, *, now=None, actor="operator"):
    """Declare an intended external effect before performing it (publication, mail, payment...)."""
    now = now or utc_now()
    _require(isinstance(effect, dict) and isinstance(effect.get("kind"), str)
             and isinstance(effect.get("idempotency_key"), str), "invalid_effect",
             "an effect needs kind and idempotency_key")
    with store.transaction() as db:
        attempt = store.active_attempt(task_id)
        _require(attempt is not None, "attempt_missing", "external effects are declared by an active attempt")
        effect_id = "eff-" + digest([task_id, effect["idempotency_key"]])[:20]
        existing = db.execute("SELECT state FROM effects WHERE effect_id=?", (effect_id,)).fetchone()
        if existing:
            return {"effect_id": effect_id, "state": existing["state"], "duplicate": True}
        db.execute("INSERT INTO effects VALUES (?,?,?,?,?,?)",
                   (effect_id, task_id, attempt["attempt_id"], "intended", _dumps(effect), iso(now)))
        store.note(task_id, "effect_intended", now, actor=actor, payload={"effect_id": effect_id,
                                                                          "kind": effect["kind"]})
    return {"effect_id": effect_id, "state": "intended", "duplicate": False}


def resolve_effect(store, task_id, effect_id, outcome, *, now=None, actor="operator", evidence=None):
    """Confirm (worker) or resolve (operator) an effect. Nothing is ever replayed here."""
    now = now or utc_now()
    _require(outcome in ("confirmed", "applied", "not_applied"), "invalid_effect",
             "outcome must be confirmed, applied or not_applied")
    with store.transaction() as db:
        row = db.execute("SELECT * FROM effects WHERE effect_id=? AND task_id=?", (effect_id, task_id)).fetchone()
        _require(row is not None, "effect_not_found", "no such effect for this task")
        if outcome == "confirmed":
            _require(row["state"] == "intended", "invalid_effect", "only an intended effect can be confirmed",
                     state=row["state"])
            new = "confirmed"
        else:
            _require(row["state"] in ("intended", "uncertain"), "invalid_effect",
                     "only an intended or uncertain effect can be resolved", state=row["state"])
            new = "resolved_" + outcome
        record = json.loads(row["record"])
        record["resolution"] = {"outcome": outcome, "by": actor, "at": iso(now), "evidence": evidence}
        db.execute("UPDATE effects SET state=?, record=?, updated_at=? WHERE effect_id=?",
                   (new, _dumps(record), iso(now), effect_id))
        store.note(task_id, "effect_" + new, now, actor=actor, payload={"effect_id": effect_id})
    return {"effect_id": effect_id, "state": new}


# ---------------------------------------------------------- checkpoints

def verify_checkpoint_receipt(receipt, task):
    """Return (verified, reasons) for a #212 checkpoint receipt."""
    reasons = []
    if not isinstance(receipt, dict) or receipt.get("kind") != CHECKPOINT_RECEIPT_KIND:
        return False, [routing.reason("checkpoint_receipt_invalid", "not a rootedops.checkpoint_receipt")]
    if receipt.get("repository") != task.get("repository"):
        reasons.append(routing.reason("checkpoint_repository_mismatch", "receipt is for another repository"))
    if receipt.get("branch") != task.get("task_branch"):
        reasons.append(routing.reason("checkpoint_branch_mismatch", "receipt is for another branch"))
    sha = receipt.get("commit_sha")
    if not (isinstance(sha, str) and SHA.fullmatch(sha)):
        reasons.append(routing.reason("checkpoint_receipt_invalid", "commit_sha must be a full SHA"))
    if receipt.get("remote_verified_rev") != sha:
        reasons.append(routing.reason("publication_unverified",
                                      "the remote branch does not resolve to the checkpoint commit",
                                      remote_verified_rev=receipt.get("remote_verified_rev")))
    for key in ("dirty_count", "untracked_count", "stash_count", "unpublished_commits"):
        if receipt.get(key) != 0:
            reasons.append(routing.reason("unpublished_changes", "the workspace holds unpublished state",
                                          field=key, value=receipt.get(key)))
    if parse_time(receipt.get("verified_at")) is None:
        reasons.append(routing.reason("checkpoint_receipt_invalid", "verified_at is required"))
    return not reasons, reasons


def ls_remote(remote, branch, *, runner=subprocess.run, timeout=30):
    """Read-only remote check: the SHA the remote branch resolves to, or None."""
    _require(BRANCH.fullmatch(branch or ""), "invalid_branch", "invalid branch name")
    proc = runner(["git", "ls-remote", "--heads", "--", remote, f"refs/heads/{branch}"],
                  capture_output=True, text=True, timeout=timeout, check=False,
                  env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if ref == f"refs/heads/{branch}" and SHA.fullmatch(sha):
            return sha
    return None


def record_checkpoint(store, task_id, checkpoint, *, now=None, actor="operator", remote_check=None):
    """Record work done: tests, completed and outstanding items, satisfied criteria, and the receipt.

    ``remote_check`` (optional) is the SHA observed by an independent ``git
    ls-remote``; when supplied it must agree with the receipt.
    """
    now = now or utc_now()
    _require(isinstance(checkpoint, dict), "invalid_checkpoint", "checkpoint must be an object")
    with store.transaction() as db:
        task = store.task(task_id)
        _require(task["state"] not in TERMINAL, "task_terminal", "task is terminal")
        receipt = checkpoint.get("receipt")
        if task.get("repository"):
            verified, reasons = verify_checkpoint_receipt(receipt, task)
            if remote_check is not None or checkpoint.get("require_remote_check"):
                if remote_check != (receipt or {}).get("commit_sha"):
                    verified = False
                    reasons.append(routing.reason("publication_unverified",
                                                  "independent remote check disagrees with the receipt",
                                                  observed=remote_check))
        else:
            verified, reasons = True, []
        satisfied = checkpoint.get("satisfied_criteria", [])
        ids = {c["id"] for c in task["acceptance_criteria"]}
        _require(isinstance(satisfied, list) and set(satisfied) <= ids, "invalid_checkpoint",
                 "satisfied_criteria must name the task's acceptance criteria", known=sorted(ids))
        if verified:
            for c in task["acceptance_criteria"]:
                if c["id"] in satisfied:
                    c["status"] = "satisfied"
        attempt = store.active_attempt(task_id) or store.latest_attempt(task_id)
        seq = 1 + db.execute("SELECT COUNT(*) AS n FROM checkpoints WHERE task_id=?", (task_id,)).fetchone()["n"]
        record = {"completed": list(checkpoint.get("completed", [])), "tests": list(checkpoint.get("tests", [])),
                  "outstanding": list(checkpoint.get("outstanding", [])),
                  "known_failures": list(checkpoint.get("known_failures", [])),
                  "dependencies": list(checkpoint.get("dependencies", [])),
                  "satisfied_criteria": satisfied if verified else [],
                  "receipt": receipt, "verified": verified, "verification_reasons": reasons,
                  "remote_check": remote_check}
        checkpoint_id = f"{task_id}-c{seq}"
        sha = (receipt or {}).get("commit_sha") if isinstance(receipt, dict) else None
        db.execute("INSERT INTO checkpoints VALUES (?,?,?,?,?,?,?,?)",
                   (checkpoint_id, task_id, attempt["attempt_id"] if attempt else None, seq, sha, int(verified),
                    _dumps(record), iso(now)))
        store.update_record(task_id, task, now)
        payload = {"checkpoint_id": checkpoint_id, "commit_sha": sha, "verified": verified,
                   "reasons": [r["code"] for r in reasons]}
        if verified and task["state"] in ("running", "paused"):
            store.transition(task_id, "checkpointed", now, actor=actor, kind="checkpoint", payload=payload)
        else:
            store.note(task_id, "checkpoint", now, actor=actor, payload=payload)
    return {"checkpoint_id": checkpoint_id, "verified": verified, "reasons": reasons}


def _latest_verified_checkpoint(store, task_id):
    return store.db.execute("SELECT * FROM checkpoints WHERE task_id=? AND verified=1 ORDER BY seq DESC LIMIT 1",
                            (task_id,)).fetchone()


def complete(store, task_id, *, now=None, actor="operator"):
    now = now or utc_now()
    with store.transaction():
        task = store.task(task_id)
        if task.get("assignment"):
            _require(store.db.execute("SELECT 1 FROM events WHERE task_id=? AND kind='delivery_accepted'",
                                      (task_id,)).fetchone() is not None, "delivery_not_accepted",
                     "an issue-bound task completes through ai_issue_lifecycle.py accept")
        open_items = [c["id"] for c in task["acceptance_criteria"] if c["status"] != "satisfied"]
        _require(not open_items, "acceptance_outstanding", "acceptance criteria remain open", open=open_items)
        uncertain = _unresolved_effects(store, task_id)
        _require(not uncertain, "effects_unresolved", "external effects are unresolved", effects=uncertain)
        # Accepted review/non-code work changed nothing, so it has no checkpoint.
        evidence_only = bool(task.get("assignment")) and any(
            json.loads(r["payload"]).get("evidence_only") for r in store.db.execute(
                "SELECT payload FROM events WHERE task_id=? AND kind='delivery_accepted'", (task_id,)))
        if task.get("repository") and not evidence_only:
            cp = _latest_verified_checkpoint(store, task_id)
            _require(cp is not None, "checkpoint_unverified", "no verified published checkpoint")
            later = store.db.execute("SELECT COUNT(*) AS n FROM checkpoints WHERE task_id=? AND seq>? AND verified=0",
                                     (task_id, cp["seq"])).fetchone()["n"]
            _require(later == 0, "checkpoint_unverified",
                     "a newer checkpoint is unverified; publish and verify it before completion")
        attempt = store.active_attempt(task_id)
        if attempt:
            _end_attempt(store, task_id, attempt["attempt_id"], now, {"completed": True}, actor)
        store.transition(task_id, "completed", now, actor=actor, kind="completed")
    return {"task_id": task_id, "state": "completed"}


def cancel(store, task_id, *, now=None, actor="operator", reason="operator_request"):
    now = now or utc_now()
    with store.transaction():
        attempt = store.active_attempt(task_id)
        if attempt:
            if attempt["state"] != "planned":
                # A launched (or possibly launched) session keeps running; drain-status must keep saying so.
                store.note(task_id, "execution_unconfirmed", now, actor=actor,
                           payload={"attempt_id": attempt["attempt_id"]})
            _end_attempt(store, task_id, attempt["attempt_id"], now, {"cancelled": reason}, actor)
        _close_active_reservation(store, task_id, now, "released", "cancelled", actor)
        store.transition(task_id, "cancelled", now, actor=actor, kind="cancelled", payload={"reason": reason})
    out = {"task_id": task_id, "state": "cancelled"}
    if (store.task(task_id).get("assignment") or {}).get("git_auth") == "github-app":
        out["credentials"] = _revoke_app_credentials(store, task_id, now, actor)
    return out


def _revoke_app_credentials(store, task_id, now, actor, reason="cancelled"):
    """Cancellation and handoff revoke broker access (#317); a failure is recorded for reconciliation."""
    broker = _load("omnigent_github_broker", "omnigent_github_broker.py")
    try:
        broker.call("revoke", {"task": task_id, "reason": reason})
        outcome = "revoked"
    except (broker.Refused, OSError, ValueError):
        outcome = "revocation_pending"
    with store.transaction():
        store.note(task_id, "credentials_" + outcome, now, actor=actor)
    return outcome


def set_state(store, task_id, to_state, *, now=None, actor="operator", note=None):
    """Explicit operator transition for states without a dedicated command (pause/resume)."""
    now = now or utc_now()
    _require(to_state in ("paused", "running", "submitted"), "invalid_transition",
             "use the dedicated command for this state", state=to_state)
    with store.transaction():
        if to_state == "running":
            attempt = store.active_attempt(task_id)
            _require(attempt is not None and attempt["state"] == "dispatched", "attempt_not_running",
                     "resume requires a dispatched attempt with a session")
        store.transition(task_id, to_state, now, actor=actor, payload={"note": note} if note else None)
    return {"task_id": task_id, "state": to_state}


def _unresolved_effects(store, task_id):
    return [r["effect_id"] for r in store.db.execute(
        "SELECT effect_id FROM effects WHERE task_id=? AND state IN ('intended','uncertain') ORDER BY effect_id",
        (task_id,))]


# ---------------------------------------------------------------- handoff

def prepare_handoff(store, task_id, reason, *, now=None, actor="operator", routing_state=None):
    """Assemble the provider-independent handoff record and check preservation.

    The record transfers the task, never the conversation. ``authorizable``
    says whether a replacement may be authorized now; ``blockers`` says why not.
    """
    now = now or utc_now()
    _require(reason in HANDOFF_REASONS, "invalid_handoff_reason", "unknown handoff reason",
             allowed=list(HANDOFF_REASONS))
    with store.transaction() as db:
        task = store.task(task_id)
        _require(task["state"] not in TERMINAL, "task_terminal", "task is terminal")
        active = store.active_attempt(task_id)
        _require(active is None or active["state"] == "planned", "session_active",
                 "the attempt was dispatched or may have launched a session; record its end (record-session "
                 "with a closed or failed status, record-failure) or resolve the dispatch first",
                 attempt_state=active and active["state"])
        if active is not None:
            _end_attempt(store, task_id, active["attempt_id"], now, {"handoff": reason}, actor)
        gate = _replacement_gate(store, task, reason)
        ran = gate["ran"]
        previous = ran or store.latest_attempt(task_id)
        prev_worker = json.loads(previous["worker"]) if previous else None
        records = [json.loads(r["record"]) for r in db.execute(
            "SELECT record FROM checkpoints WHERE task_id=? ORDER BY seq", (task_id,))]
        latest_verified = gate["latest_verified"]
        failures = [json.loads(r["record"]) for r in db.execute(
            "SELECT record FROM failures WHERE task_id=? ORDER BY recorded_at, failure_id", (task_id,))]
        blockers = list(gate["blockers"])
        preservation = gate["preservation"]
        uncertain = gate["uncertain"]
        exclusions = gate["exclusions"]
        proposal = None
        if routing_state is not None:
            policy, state, failure_events = _routing_context(routing_state, now)
            trimmed = dict(policy, workers=[w for w in policy["workers"] if not _excluded_by(w, exclusions)])
            rec = routing.recommend([task["routing_request"]], trimmed, state, failures=failure_events,
                                    reservations=active_ledger(store, exclude_task=task_id), now=now)[0]
            proposal = {"decision": rec["decision"],
                        "worker_id": (rec["recommendation"] or {}).get("worker_id"),
                        "rejected": rec["rejected"]}
            if not rec["recommendation"]:
                blockers.append(routing.reason("no_replacement_worker", "no eligible replacement worker"))
        count = db.execute("SELECT COUNT(*) AS n FROM handoffs WHERE task_id=?", (task_id,)).fetchone()["n"]
        handoff_id = "hof-" + digest([task_id, reason, iso(now), count])[:20]
        record = {
            "schema_version": SCHEMA_VERSION, "kind": HANDOFF_KIND, "handoff_id": handoff_id,
            "task_id": task_id, "transfer": "task", "conversation_transfer": False,
            "conversation_note": "The replacement starts a new Omnigent session in a new workspace from the "
                                 "published checkpoint. Prior sessions are context only and carry no "
                                 "filesystem state.",
            "reason": reason, "prepared_at": iso(now),
            "objectives": task["objectives"], "acceptance_criteria": task["acceptance_criteria"],
            "outstanding_acceptance": [c["id"] for c in task["acceptance_criteria"] if c["status"] != "satisfied"],
            "repository": task.get("repository"), "issue": task.get("issue"),
            "source_revision": task.get("source_revision"), "branch": task.get("task_branch"),
            "checkpoint": None if latest_verified is None else {
                "checkpoint_id": latest_verified["checkpoint_id"], "commit_sha": latest_verified["commit_sha"],
                "recorded_at": latest_verified["recorded_at"],
                "receipt": json.loads(latest_verified["record"])["receipt"]},
            "preservation": preservation,
            "completed": [item for r in records if r["verified"] for item in r["completed"]],
            "tests": [t for r in records for t in r["tests"]],
            "outstanding_work": records[-1]["outstanding"] if records else [],
            "known_failures": ([f for r in records for f in r["known_failures"]]
                               + [{"failure_id": f["failure_id"], "category": f["category"], "code": f.get("code")}
                                  for f in failures]),
            "dependencies": records[-1]["dependencies"] if records else [],
            "workspace_requirements": {"repository": task.get("repository"),
                                       "base_sha": latest_verified["commit_sha"] if latest_verified
                                       else task.get("source_revision"),
                                       "branch": task.get("task_branch"),
                                       "previous_workspace_reusable": False},
            "previous": None if previous is None else {
                "attempt_id": previous["attempt_id"], "worker": prev_worker, "session_id": previous["session_id"],
                "workspace_id": (json.loads(previous["workspace_receipt"]) or {}).get("workspace_id")
                if previous["workspace_receipt"] else None},
            "exclusions": exclusions, "proposed_replacement": proposal,
            "uncertain_effects": uncertain, "replay": "forbidden_until_resolved" if uncertain else "none_pending",
            "blockers": blockers, "authorizable": not blockers,
        }
        db.execute("UPDATE handoffs SET state='superseded', updated_at=? WHERE task_id=? AND state='prepared'",
                   (iso(now), task_id))
        db.execute("INSERT INTO handoffs VALUES (?,?,?,?,?,?)",
                   (handoff_id, task_id, "prepared", _dumps(record), iso(now), iso(now)))
        task["handoff_reason"] = reason
        store.update_record(task_id, task, now)
        if task["state"] != "awaiting_handoff":
            store.transition(task_id, "awaiting_handoff", now, actor=actor, kind="handoff_prepared",
                             payload={"handoff_id": handoff_id, "reason": reason})
        else:
            store.note(task_id, "handoff_prepared", now, actor=actor,
                       payload={"handoff_id": handoff_id, "reason": reason})
    return record


def authorize_handoff(store, task_id, handoff_id, worker_id, routing_state, *, now=None, actor="operator"):
    """Authorize a replacement: reserve it, re-checking every blocker atomically.

    ``reserve`` enforces the replacement gate (preservation, effects,
    exclusions) and marks this handoff authorized in the same transaction, so
    a failure or effect recorded concurrently cannot slip between the check
    and the reservation.
    """
    now = now or utc_now()
    row = store.db.execute("SELECT state FROM handoffs WHERE handoff_id=? AND task_id=?",
                           (handoff_id, task_id)).fetchone()
    _require(row is not None and row["state"] == "prepared", "handoff_not_prepared",
             "no prepared handoff with this ID (it may be superseded)")
    reservation = reserve(store, task_id, worker_id, routing_state, now=now, actor=actor, handoff_id=handoff_id)
    if (store.task(task_id).get("assignment") or {}).get("git_auth") == "github-app":
        # The worker being replaced loses access now; the replacement gets its own at provisioning.
        _revoke_app_credentials(store, task_id, now, actor, "handoff")
    return {"handoff_id": handoff_id, "replacement": worker_id, "reservation": reservation,
            "state": "awaiting_approval"}


# ----------------------------------------------------------- reconcile

def reconcile(store, *, now=None, sessions=None, actor="reconcile", dispatch_grace_seconds=DISPATCH_GRACE_SECONDS):
    """Restart recovery. Never launches, relaunches or replays anything.

    ``sessions`` is an Omnigent session listing (synthetic in this increment):
    a list of session records carrying RootedOps labels. ``None`` means no
    listing was available, so dispatch state cannot be confirmed.
    """
    now = now or utc_now()
    listing = None
    if sessions is not None:
        listing = {}
        for s in sessions:
            observed = adapter.interpret_session(s)
            listing.setdefault(observed["dispatch_key"], []).append(s)
    report = {"reconciled_at": iso(now), "expired_reservations": [], "actions": [], "operator_required": []}
    with store.transaction() as db:
        report["expired_reservations"] = expire_reservations(store, now, actor=actor)
    with store.transaction() as db:
        attempts = db.execute("SELECT * FROM attempts WHERE state IN (?,?,?,?) ORDER BY attempt_id",
                              ACTIVE_ATTEMPT_STATES).fetchall()
    for attempt in attempts:
        task_id = attempt["task_id"]
        pending = None
        with store.transaction() as db:
            matches = None if listing is None else listing.get(attempt["dispatch_key"], [])
            current = store.attempt(attempt["attempt_id"])
            if current["state"] != attempt["state"] or current["session_id"] != attempt["session_id"]:
                report["actions"].append({"task_id": task_id, "attempt_id": attempt["attempt_id"],
                                          "action": "skipped_changed_concurrently"})
                continue
            state = attempt["state"]
            if state == "planned":
                continue
            if matches is not None and len(matches) > 1:
                db.execute("UPDATE attempts SET state='dispatch_uncertain' WHERE attempt_id=? AND state=?",
                           (attempt["attempt_id"], state))
                store.note(task_id, "duplicate_session_detected", now, actor=actor,
                           payload={"attempt_id": attempt["attempt_id"], "count": len(matches)})
                report["operator_required"].append({"task_id": task_id, "attempt_id": attempt["attempt_id"],
                                                    "issue": "duplicate_sessions"})
                continue
            if state in ("dispatch_prepared", "dispatch_uncertain"):
                if matches:
                    report["actions"].append({"task_id": task_id, "attempt_id": attempt["attempt_id"],
                                              "action": "session_found"})
                    pending = ("record", matches[0])
                else:
                    age = (now - parse_time(attempt["prepared_at"] or attempt["created_at"])).total_seconds()
                    if state == "dispatch_prepared" and age >= dispatch_grace_seconds:
                        db.execute("UPDATE attempts SET state='dispatch_uncertain' WHERE attempt_id=? "
                                   "AND state='dispatch_prepared'", (attempt["attempt_id"],))
                        store.note(task_id, "dispatch_uncertain", now, actor=actor,
                                   payload={"attempt_id": attempt["attempt_id"],
                                            "evidence": "not_listed" if matches is not None else "no_listing"})
                    if state == "dispatch_uncertain" or age >= dispatch_grace_seconds:
                        report["operator_required"].append({
                            "task_id": task_id, "attempt_id": attempt["attempt_id"], "issue": "dispatch_uncertain",
                            "evidence": "not_listed" if matches is not None else "no_listing",
                            "resolution": "resolve-dispatch --outcome not_dispatched|dispatched"})
                    continue
            else:  # dispatched
                if matches is None:
                    report["operator_required"].append({"task_id": task_id, "attempt_id": attempt["attempt_id"],
                                                        "issue": "session_status_unavailable"})
                    continue
                pending = ("record", matches[0] if matches else {
                    "id": attempt["session_id"], "status": "missing",
                    "labels": {adapter.LABEL_DISPATCH: attempt["dispatch_key"]}})
        if pending:
            try:
                result = record_session(store, task_id, pending[1], now=now, actor=actor)
                report["actions"].append({"task_id": task_id, "attempt_id": attempt["attempt_id"],
                                          "action": "session_status", "state": result["state"]})
            except OrchestrationError as exc:
                report["operator_required"].append({"task_id": task_id, "attempt_id": attempt["attempt_id"],
                                                    "issue": exc.code})
    with store.transaction():
        for attempt in unconfirmed_executions(store):
            # Only a listing that shows every matching session finished is evidence; idle can still take input.
            seen = None if listing is None else [adapter.interpret_session(s)["status"]
                                                 for s in listing.get(attempt["dispatch_key"], [])]
            if seen and all(s in ("missing", "closed", "failed", "completed") for s in seen):
                store.note(attempt["task_id"], "execution_stopped", now, actor=actor,
                           payload={"attempt_id": attempt["attempt_id"], "evidence": "session_listing"})
                report["actions"].append({"task_id": attempt["task_id"], "attempt_id": attempt["attempt_id"],
                                          "action": "execution_stopped"})
            else:
                report["operator_required"].append({
                    "task_id": attempt["task_id"], "attempt_id": attempt["attempt_id"],
                    "issue": "execution_may_still_run", "resolution": "stop the session, then confirm-stopped"})
    with store.transaction() as db:
        for row in db.execute("SELECT effect_id, task_id FROM effects WHERE state='uncertain' ORDER BY effect_id"):
            report["operator_required"].append({"task_id": row["task_id"], "effect_id": row["effect_id"],
                                                "issue": "effect_uncertain",
                                                "resolution": "resolve-effect --outcome applied|not_applied"})
    return report


def resolve_dispatch(store, task_id, outcome, *, session=None, now=None, actor="operator", evidence=None):
    """Operator resolution of an uncertain dispatch, from Omnigent's own session records.

    ``not_dispatched`` applies only when no session was ever recorded.
    ``dispatched`` names the one session that continues; for duplicate
    sessions the operator stops the others in Omnigent first.
    """
    now = now or utc_now()
    _require(outcome in ("not_dispatched", "dispatched"), "invalid_resolution",
             "outcome must be not_dispatched or dispatched")
    _require(isinstance(evidence, str) and evidence.strip(), "evidence_required",
             "record how the dispatch outcome was established")
    if outcome == "dispatched":
        _require(session is not None, "session_required", "a session record is required")
        observed = adapter.interpret_session(session)
        with store.transaction() as db:
            attempt = store.active_attempt(task_id)
            _require(attempt is not None and attempt["state"] == "dispatch_uncertain", "invalid_resolution",
                     "no uncertain dispatch for this task")
            _require(observed["dispatch_key"] == attempt["dispatch_key"], "session_mismatch",
                     "the session's dispatch label does not belong to this attempt")
            if attempt["session_id"] is not None:
                db.execute("UPDATE attempts SET state='dispatched', session_id=? WHERE attempt_id=? "
                           "AND state='dispatch_uncertain'", (observed["session_id"], attempt["attempt_id"]))
            store.note(task_id, "dispatch_resolved_dispatched", now, actor=actor,
                       payload={"attempt_id": attempt["attempt_id"], "session_id": observed["session_id"],
                                "evidence": evidence})
        return record_session(store, task_id, session, now=now, actor=actor)
    with store.transaction() as db:
        attempt = store.active_attempt(task_id)
        _require(attempt is not None and attempt["state"] == "dispatch_uncertain", "invalid_resolution",
                 "no uncertain dispatch for this task")
        _require(attempt["session_id"] is None, "invalid_resolution",
                 "a session was recorded for this attempt; it cannot be declared not dispatched")
        db.execute("UPDATE attempts SET state='planned', launch_request_digest=NULL, prepared_at=NULL "
                   "WHERE attempt_id=? AND state='dispatch_uncertain'", (attempt["attempt_id"],))
        store.note(task_id, "dispatch_resolved_not_dispatched", now, actor=actor,
                   payload={"attempt_id": attempt["attempt_id"], "evidence": evidence})
    return {"task_id": task_id, "attempt_id": attempt["attempt_id"], "attempt_state": "planned"}


# ------------------------------------------------------------- history

def status(store, task_id):
    task = store.task(task_id)
    db = store.db
    attempts = []
    for r in db.execute("SELECT * FROM attempts WHERE task_id=? ORDER BY number", (task_id,)):
        item = {k: r[k] for k in ("attempt_id", "number", "state", "dispatch_key", "session_id", "created_at",
                                  "prepared_at", "started_at", "ended_at")}
        item["worker"] = json.loads(r["worker"])
        item["workspace_id"] = json.loads(r["workspace_receipt"]).get("workspace_id") if r["workspace_receipt"] \
            else None
        item["outcome"] = json.loads(r["outcome"]) if r["outcome"] else None
        attempts.append(item)
    reservations = [{k: r[k] for k in ("reservation_id", "attempt_id", "worker_id", "kind", "fraction", "state",
                                       "created_at", "expires_at", "close_reason")} | {"pools": json.loads(r["pools"])}
                    for r in db.execute("SELECT * FROM reservations WHERE task_id=? ORDER BY created_at", (task_id,))]
    checkpoints = [{"checkpoint_id": r["checkpoint_id"], "commit_sha": r["commit_sha"], "verified": bool(r["verified"]),
                    "recorded_at": r["recorded_at"]}
                   for r in db.execute("SELECT * FROM checkpoints WHERE task_id=? ORDER BY seq", (task_id,))]
    effects = [{"effect_id": r["effect_id"], "state": r["state"], "attempt_id": r["attempt_id"]}
               for r in db.execute("SELECT * FROM effects WHERE task_id=? ORDER BY effect_id", (task_id,))]
    handoffs = [{"handoff_id": r["handoff_id"], "state": r["state"], "created_at": r["created_at"]}
                for r in db.execute("SELECT * FROM handoffs WHERE task_id=? ORDER BY created_at", (task_id,))]
    current = attempts[-1]["worker"] if attempts else None
    return {"task": task, "assignment": current, "attempts": attempts, "reservations": reservations,
            "checkpoints": checkpoints, "effects": effects, "handoffs": handoffs,
            "history_intact": store.verify_history(task_id) is None}


def history(store, task_id):
    store.task_row(task_id)
    return [{"seq": r["seq"], "at": r["at"], "kind": r["kind"], "from": r["from_state"], "to": r["to_state"],
             "actor": r["actor"], "payload": json.loads(r["payload"])}
            for r in store.db.execute("SELECT * FROM events WHERE task_id=? ORDER BY seq", (task_id,))]


# --------------------------------------------------------------------- CLI

def _read_json(path):
    return json.loads(Path(path).read_text())


def _routing_state_from_args(args, now):
    policy = routing.load_policy(args.policy, args.hosts_file)
    envelopes, channels = [], []
    for path in args.observation:
        items = routing.read_json_files([path])
        envelopes += items
        channels += [None] * len(items)
    for item in args.attested_observation:
        account, sep, path = item.partition("=")
        _require(sep and account and path, "invalid_argument", "--attested-observation requires ACCOUNT=FILE")
        items = routing.read_json_files([path])
        envelopes += items
        channels += [{"method": "operator_attested_transport", "linux_account": account}] * len(items)
    state = routing.ingest(envelopes, policy, now=now, transport=channels)
    state["local_health"] = _read_json(args.local_health) if args.local_health else {}
    return {"policy": policy, "state": state, "failures": routing.read_json_files(args.failures)}


def _add_routing_args(p):
    p.add_argument("--policy", default=str(routing.DEFAULT_POLICY))
    p.add_argument("--hosts-file")
    p.add_argument("--observation", action="append", default=[])
    p.add_argument("--attested-observation", action="append", default=[], metavar="ACCOUNT=FILE")
    p.add_argument("--local-health")
    p.add_argument("--failures", action="append", default=[], help="classified failure events JSON")


def _add_discovery_args(p):
    p.add_argument("--server", help="Omnigent server URL (default: runner config)")
    p.add_argument("--token-file", help="operator-issued device-grant access token file (0600)")


def _client(args):
    client_mod = _load("ai_worker_omnigent_client", "ai_worker_omnigent_client.py")
    token = client_mod.load_token(args.token_file) if args.token_file else None
    return client_mod, client_mod.ReadOnlyClient(args.server or client_mod.server_from_config(), token)


def _discovered_session(args, store, task_id):
    client_mod, client = _client(args)
    client_mod.verify_version(client)
    sessions = client_mod.rootedops_sessions(client)
    _require(sessions is not None, "session_listing_incomplete", "the session listing could not be completed")
    attempt = store.active_attempt(task_id)
    _require(attempt is not None, "attempt_missing", "the task has no active attempt")
    found = [s for s in sessions if (s.get("labels") or {}).get(adapter.LABEL_DISPATCH) == attempt["dispatch_key"]]
    _require(len(found) == 1, "session_not_found" if not found else "duplicate_dispatch",
             "expected exactly one session for the attempt's dispatch key", sessions=[s.get("id") for s in found])
    return found[0]


def _provisioner(args):
    ws = _load("ai_workspace_cleanup", "ai_workspace_cleanup.py")
    if args.transport == "sudo":
        return lambda request: ws.invoke_worker_provision(request["owner_linux_account"], request)
    import pwd
    info = pwd.getpwuid(os.geteuid())
    return lambda request: ws.provision_task_workspace(
        request, account=info.pw_name, home=info.pw_dir, expected_uid=info.pw_uid,
        policy=ws.load_policy(None, info.pw_name, info.pw_dir), registry_path=ws.default_registry_path(info.pw_dir),
        clone_url=args.clone_url)


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", default=os.environ.get("ROOTEDOPS_ORCHESTRATION_DB", str(DEFAULT_DB)),
                    help="orchestration database (private, outside Git)")
    ap.add_argument("--now", help="evaluation time (ISO-8601) for reproducible review")
    ap.add_argument("--actor", default=os.environ.get("USER", "operator"))
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("submit", help="submit a task (idempotent)")
    p.add_argument("spec", help="task submission JSON")
    p.add_argument("--classify", action="store_true", help="classify missing requirements before submitting")
    p = sub.add_parser("classify", help="deterministically classify a submission (no state change)")
    p.add_argument("spec", help="task submission JSON")
    p = sub.add_parser("queue", help="list queued tasks in priority order")
    p.add_argument("--all", action="store_true", help="include terminal tasks")
    for name in ("recommend", "reserve"):
        p = sub.add_parser(name)
        p.add_argument("task_id")
        _add_routing_args(p)
        if name == "reserve":
            p.add_argument("--worker", required=True)
            p.add_argument("--bounded-manual-approval", help="operator approval reference for unknown allowance")
            p.add_argument("--bounded-manual-minutes", type=int)
    p = sub.add_parser("release", help="release the task's active reservation")
    p.add_argument("task_id")
    p.add_argument("--reason", default="released")
    p = sub.add_parser("approve", help="operator approval of the reserved worker")
    p.add_argument("task_id")
    p.add_argument("--approval", required=True, help="approval reference (comment URL, ticket)")
    p = sub.add_parser("workspace-request", help="emit the #212 workspace request")
    p.add_argument("task_id")
    p = sub.add_parser("record-workspace", help="record a #212 workspace receipt")
    p.add_argument("task_id")
    p.add_argument("receipt")
    p = sub.add_parser("provision", help="provision the attempt's workspace as the worker and record it")
    p.add_argument("task_id")
    p.add_argument("--transport", choices=("local", "sudo"), default="sudo",
                   help="local: this account is the worker; sudo: operator-authorized rule (not created here)")
    p.add_argument("--clone-url", help="explicit clone URL (local transport only)")
    p = sub.add_parser("prepare-dispatch", help="build and validate the Omnigent launch request (not sent)")
    p.add_argument("task_id")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--capabilities", help="discovered harness capability JSON")
    src.add_argument("--discover", action="store_true", help="discover capabilities from the Omnigent server")
    _add_discovery_args(p)
    p.add_argument("--prerequisite", action="append", default=[], metavar="NAME=qualified")
    p.add_argument("--accept-first-turn-model-check", action="store_true",
                   help="operator accepts that this harness's model is verified on the first task turn")
    p.add_argument("--permission-mode")
    p.add_argument("--billing", required=True, metavar="FILE",
                   help='JSON {"authorization_id": "auth-..."} naming an issuer-written authorization')
    p.add_argument("--feature", action="append", default=[], help="harness feature, for example auto-mode")
    p = sub.add_parser("record-session", help="record an observed Omnigent session")
    p.add_argument("task_id")
    p.add_argument("session")
    p = sub.add_parser("record-checkpoint", help="record work done and a #212 checkpoint receipt")
    p.add_argument("task_id")
    p.add_argument("checkpoint")
    p.add_argument("--verify-remote", metavar="REMOTE", help="also run a read-only git ls-remote against REMOTE")
    p = sub.add_parser("record-failure", help="record a structured failure")
    p.add_argument("task_id")
    p.add_argument("event")
    p = sub.add_parser("record-effect", help="declare an intended external effect")
    p.add_argument("task_id")
    p.add_argument("effect")
    p = sub.add_parser("resolve-effect", help="confirm or resolve an external effect")
    p.add_argument("task_id")
    p.add_argument("effect_id")
    p.add_argument("--outcome", required=True, choices=("confirmed", "applied", "not_applied"))
    p.add_argument("--evidence")
    p = sub.add_parser("prepare-handoff", help="prepare a replacement-worker handoff")
    p.add_argument("task_id")
    p.add_argument("--reason", required=True, choices=HANDOFF_REASONS)
    _add_routing_args(p)
    p.add_argument("--no-proposal", action="store_true", help="skip proposing a replacement")
    p = sub.add_parser("authorize-handoff", help="authorize and reserve the replacement worker")
    p.add_argument("task_id")
    p.add_argument("handoff_id")
    p.add_argument("--worker", required=True)
    _add_routing_args(p)
    p = sub.add_parser("set-state", help="pause, resume or return a task to submitted")
    p.add_argument("task_id")
    p.add_argument("state", choices=("paused", "running", "submitted"))
    p.add_argument("--note")
    p = sub.add_parser("complete")
    p.add_argument("task_id")
    p = sub.add_parser("cancel")
    p.add_argument("task_id")
    p.add_argument("--reason", default="operator_request")
    p = sub.add_parser("status", help="task status, assignment, attempts and reservations")
    p.add_argument("task_id")
    p = sub.add_parser("history", help="append-only task history")
    p.add_argument("task_id")
    p = sub.add_parser("hold", help="stop new work starting, before maintenance")
    p.add_argument("--reason", required=True)
    sub.add_parser("resume-work", help="lift the maintenance hold")
    p = sub.add_parser("confirm-stopped", help="attest that a cancelled task's session no longer runs")
    p.add_argument("task_id")
    p.add_argument("--evidence", required=True)
    sub.add_parser("drain-status", help="active attempts and whether each has a verified checkpoint")
    p = sub.add_parser("reconcile", help="recover after restart (never relaunches)")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--sessions", help="Omnigent session listing JSON (labels carry dispatch keys)")
    src.add_argument("--discover", action="store_true", help="read the complete listing from Omnigent")
    _add_discovery_args(p)
    for name, text in (("verify-model", "verify the session's effective model against the pinned model"),
                       ("observe", "record the session for the active attempt from Omnigent")):
        p = sub.add_parser(name, help=text)
        p.add_argument("task_id")
        src = p.add_mutually_exclusive_group(required=True)
        src.add_argument("--session", help="session snapshot JSON")
        src.add_argument("--discover", action="store_true", help="read the labelled session from Omnigent")
        _add_discovery_args(p)
    p = sub.add_parser("release-prompt", help="release the task prompt once the model is verified (not sent)")
    p.add_argument("task_id")
    p.add_argument("--billing", required=True, metavar="FILE",
                   help='JSON {"authorization_id": "auth-..."} naming an issuer-written authorization')
    p = sub.add_parser("resolve-dispatch", help="operator resolution of an uncertain dispatch")
    p.add_argument("task_id")
    p.add_argument("--outcome", required=True, choices=("not_dispatched", "dispatched"))
    p.add_argument("--session")
    p.add_argument("--evidence", required=True)
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    now = parse_time(args.now) if args.now else utc_now()
    if args.now and now is None:
        print(json.dumps({"error": "invalid_argument", "detail": "--now must be ISO-8601 with a zone"}),
              file=sys.stderr)
        return 2
    try:
        store = Store(args.db, create=args.command == "submit" or Path(args.db).exists())
        c, a = args.command, args.actor
        if c == "submit":
            spec = _read_json(args.spec)
            if args.classify:
                spec = classify(spec, now=now)["submission"]
            out = submit(store, spec, now=now, actor=a)
        elif c == "classify":
            out = classify(_read_json(args.spec), now=now)
        elif c == "provision":
            out = provision(store, args.task_id, _provisioner(args), now=now, actor=a)
        elif c == "hold":
            out = set_maintenance_hold(store, args.reason, now=now, actor=a)
            told = hold_launch_page("hold-launches", args.db, "--reason", out["reason"])
            out = out if told is None else dict(out, launch_page=told)
        elif c == "resume-work":
            out = clear_maintenance_hold(store)
            told = hold_launch_page("resume-launches", args.db)
            out = out if told is None else dict(out, launch_page=told)
        elif c == "confirm-stopped":
            out = confirm_stopped(store, args.task_id, args.evidence, now=now, actor=a)
        elif c == "drain-status":
            out = drain_status(store)
        elif c == "queue":
            out = queue(store, include_terminal=args.all)
        elif c == "recommend":
            out = recommend(store, args.task_id, _routing_state_from_args(args, now), now=now, actor=a)
        elif c == "reserve":
            bounded = None
            if args.bounded_manual_approval or args.bounded_manual_minutes:
                bounded = {"approval": args.bounded_manual_approval, "max_minutes": args.bounded_manual_minutes}
            out = reserve(store, args.task_id, args.worker, _routing_state_from_args(args, now), now=now,
                          actor=a, bounded_manual=bounded)
        elif c == "release":
            out = release_reservation(store, args.task_id, now=now, actor=a, reason=args.reason)
        elif c == "approve":
            out = approve(store, args.task_id, args.approval, now=now, actor=a)
        elif c == "workspace-request":
            out = workspace_request(store, args.task_id)
        elif c == "record-workspace":
            out = record_workspace(store, args.task_id, _read_json(args.receipt), now=now, actor=a)
        elif c == "prepare-dispatch":
            if args.discover:
                client_mod, client = _client(args)
                attempt = store.active_attempt(args.task_id)
                _require(attempt is not None, "attempt_missing", "the task has no planned attempt")
                host_id = json.loads(attempt["worker"])["omnigent_host_id"]
                caps = client_mod.host_capabilities(client_mod.discover(client, host_ids={host_id}, now=now),
                                                    host_id, prerequisites=dict(
                                                        x.split("=", 1) for x in args.prerequisite))
            else:
                caps = _read_json(args.capabilities)
            out = prepare_dispatch(store, args.task_id, caps, now=now, actor=a,
                                   permission_mode=args.permission_mode, features=args.feature,
                                   accept_first_turn_model_check=args.accept_first_turn_model_check,
                                   billing=_read_json(args.billing))
        elif c in ("verify-model", "observe"):
            snap = _discovered_session(args, store, args.task_id) if args.discover else _read_json(args.session)
            out = (verify_model if c == "verify-model" else record_session)(store, args.task_id, snap, now=now,
                                                                            actor=a)
        elif c == "release-prompt":
            out = release_prompt(store, args.task_id, now=now, actor=a, billing=_read_json(args.billing))
        elif c == "record-session":
            out = record_session(store, args.task_id, _read_json(args.session), now=now, actor=a)
        elif c == "record-checkpoint":
            cp = _read_json(args.checkpoint)
            remote = None
            if args.verify_remote:
                remote = ls_remote(args.verify_remote, store.task(args.task_id)["task_branch"])
                cp["require_remote_check"] = True
            out = record_checkpoint(store, args.task_id, cp, now=now, actor=a, remote_check=remote)
        elif c == "record-failure":
            out = record_failure(store, args.task_id, _read_json(args.event), now=now, actor=a)
        elif c == "record-effect":
            out = record_effect(store, args.task_id, _read_json(args.effect), now=now, actor=a)
        elif c == "resolve-effect":
            out = resolve_effect(store, args.task_id, args.effect_id, args.outcome, now=now, actor=a,
                                 evidence=args.evidence)
        elif c == "prepare-handoff":
            rs = None if args.no_proposal else _routing_state_from_args(args, now)
            out = prepare_handoff(store, args.task_id, args.reason, now=now, actor=a, routing_state=rs)
        elif c == "authorize-handoff":
            out = authorize_handoff(store, args.task_id, args.handoff_id, args.worker,
                                    _routing_state_from_args(args, now), now=now, actor=a)
        elif c == "set-state":
            out = set_state(store, args.task_id, args.state, now=now, actor=a, note=args.note)
        elif c == "complete":
            out = complete(store, args.task_id, now=now, actor=a)
        elif c == "cancel":
            out = cancel(store, args.task_id, now=now, actor=a, reason=args.reason)
        elif c == "status":
            out = status(store, args.task_id)
        elif c == "history":
            out = history(store, args.task_id)
        elif c == "reconcile":
            sessions = None
            if args.sessions:
                sessions = routing.read_json_files([args.sessions])
            elif args.discover:
                client_mod, client = _client(args)
                client_mod.verify_version(client)
                sessions = client_mod.rootedops_sessions(client)  # None when incomplete: never guess
            out = reconcile(store, now=now, sessions=sessions, actor=a)
        elif c == "resolve-dispatch":
            out = resolve_dispatch(store, args.task_id, args.outcome, now=now, actor=a, evidence=args.evidence,
                                   session=_read_json(args.session) if args.session else None)
        print(json.dumps(out, indent=2, sort_keys=True))
        return 0
    except OrchestrationError as exc:
        print(json.dumps(exc.as_dict(), sort_keys=True), file=sys.stderr)
        return 3
    except adapter.AdapterError as exc:
        print(json.dumps(exc.as_dict(), sort_keys=True), file=sys.stderr)
        return 3
    except RuntimeError as exc:  # ClientError / ProvisionError from the loaded helpers
        if hasattr(exc, "as_dict"):
            print(json.dumps(exc.as_dict(), sort_keys=True), file=sys.stderr)
            return 3
        raise
    except (routing.RoutingError, OSError, ValueError, TypeError, sqlite3.Error) as exc:
        print(json.dumps({"error": type(exc).__name__, "detail": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
