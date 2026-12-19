#!/usr/bin/env python3
"""Omnigent v0.24.0 session adapter: build, validate and interpret; never send.

Constructs ``POST /v1/sessions`` bodies for one orchestration attempt, checks
them against capabilities discovered from the deployed Omnigent (rather than
assuming every harness behaves alike), and interprets session snapshots and
continuation. Dispatch is disabled in this increment: ``dispatch`` always
refuses, and tests use synthetic fixtures.

Facts below were read from the installed upstream package (version 0.24.0,
commit 0814a5599d516862ab6e1bfd5e5c09a31f76c559):

* ``SessionCreateRequest`` requires a durable ``agent_id``. A native harness is
  selected by binding its wrapper agent; ``harness_override`` is refused for
  agents whose executor is not ``omnigent`` (server/routes/_sessions/helpers.py
  ``_validated_harness_override``), so it is never sent for native harnesses.
* ``workspace`` must be an absolute host path when ``host_id`` is set; ``git``
  requires ``host_id``; ``base_branch`` excludes ``existing_branch``.
* ``labels`` are stored as key String(128) / value String(256); the
  ``cost_control.*`` namespace and sandbox-profile labels are server-owned.
* ``permission_mode`` values per harness come from
  native/permission_modes.py; approval-skipping modes are refused at create.
* There is no idempotency key on session create and no label filter on
  ``GET /v1/sessions``; duplicate launch is prevented by RootedOps' dispatch
  key label, found by listing sessions and reading their labels.
* Status is ``idle|launching|running|waiting|failed``; a pending approval is a
  non-empty ``pending_elicitations`` list; failures carry
  ``last_task_error.code``; ``host_online``/``runner_online`` report
  reachability. antigravity-native has elicitation ``NONE``, so its approval
  requests are not observable through Omnigent.
"""

import datetime as dt
import re

OMNIGENT_VERSION = "0.24.0"
OMNIGENT_REVISION = "0814a5599d516862ab6e1bfd5e5c09a31f76c559"
CAPABILITIES_KIND = "rootedops.omnigent_capabilities"

LABEL_PREFIX = "rootedops."
LABEL_TASK = "rootedops.task_id"
LABEL_ATTEMPT = "rootedops.attempt_id"
LABEL_DISPATCH = "rootedops.dispatch_key"
LABEL_WORKER = "rootedops.worker_id"
LABEL_WORKSPACE = "rootedops.workspace_id"
LABEL_BOUNDED = "rootedops.bounded_minutes"
LABEL_KEY_MAX, LABEL_VALUE_MAX = 128, 256
SERVER_OWNED_LABEL_PREFIXES = ("cost_control.", "omnigent.", "sandbox_profile.")

# native/permission_modes.py PERMISSION_LAUNCH_ARGS keys, by harness.
PERMISSION_MODES = {
    "claude-native": ("default", "auto", "acceptEdits", "plan", "dontAsk", "bypassPermissions"),
    "codex-native": ("default", "ask-for-approval", "approve-for-me", "full-access", "read-only", "bypass"),
    "cursor-native": ("default", "auto-review", "plan", "ask", "yolo"),
    "antigravity-native": ("default", "skip"),
    "devin-native": ("normal", "accept-edits", "smart", "dangerous"),
}
# APPROVAL_SKIPPING_PERMISSION_MODES: refused by Omnigent at create, and by RootedOps everywhere.
APPROVAL_SKIPPING = frozenset({"bypassPermissions", "dontAsk", "full-access", "bypass", "yolo", "skip",
                               "dangerous"})
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,255}")
HOST_ID = re.compile(r"[0-9a-f]{32}")
AGENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
SESSION_STATUSES = ("idle", "launching", "running", "waiting", "failed")
# Host prerequisites for execution features a harness offers outside Omnigent's
# permission modes. Antigravity Auto mode needs unprivileged user namespaces,
# which Ubuntu's AppArmor restriction denies unless an application-specific
# profile grants them (see docs/operations/omnigent.md).
FEATURE_PREREQUISITES = {
    ("antigravity-native", "auto-mode"): ("apparmor-userns-antigravity",),
}

CAPABILITIES_MAX_AGE_SECONDS = 900   # discovery older than this must be refreshed
CAPABILITIES_MAX_SKEW_SECONDS = 120

DISPATCH_DISABLED = {"authorized": False, "sent": False, "reason": "dispatch_disabled_in_this_increment"}


class AdapterError(ValueError):
    def __init__(self, code, detail, **facts):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.facts = code, detail, facts

    def as_dict(self):
        out = {"error": self.code, "detail": self.detail}
        if self.facts:
            out["facts"] = self.facts
        return out


def _problem(code, detail, **facts):
    item = {"code": code, "detail": detail}
    if facts:
        item["facts"] = facts
    return item


# ------------------------------------------------------------- discovery

def capabilities_from_discovery(*, version, host, harnesses, model_options, agents, discovered_at,
                                prerequisites=None):
    """Normalize read-only discovery responses into the adapter's capability view.

    ``host`` is ``GET /v1/hosts/{id}``; ``harnesses`` is ``GET /v1/harnesses``
    ``data``; ``model_options`` maps harness to ``GET .../model-options``;
    ``agents`` maps harness to the durable ID of its native wrapper agent;
    ``prerequisites`` maps a host prerequisite to ``qualified`` or not
    (operator-recorded, never inferred).
    """
    by_id = {h.get("id"): h for h in harnesses if isinstance(h, dict)}
    configured = host.get("configured_harnesses") or {}
    out = {"kind": CAPABILITIES_KIND, "omnigent_version": version, "discovered_at": discovered_at,
           "host_id": host.get("host_id"),
           "host_name": host.get("name"), "host_online": host.get("status") == "online",
           "prerequisites": dict(prerequisites or {}), "harnesses": {}}
    for harness, readiness in configured.items():
        caps = (by_id.get(harness) or {}).get("capabilities") or {}
        options = model_options.get(harness) or {}
        models = options.get("models")
        out["harnesses"][harness] = {
            "readiness": readiness,
            "agent_id": agents.get(harness),
            "permission_modes": list(PERMISSION_MODES.get(harness, ())),
            "elicitation": caps.get("elicitation"),
            "resume": caps.get("resume"),
            "fork_history": caps.get("fork_history"),
            "model_catalog": None if options.get("error") or not isinstance(models, list)
            else sorted(m.get("id") if isinstance(m, dict) else m for m in models),
        }
    return out


def _harness_caps(capabilities, harness):
    if not isinstance(capabilities, dict) or capabilities.get("kind") != CAPABILITIES_KIND:
        raise AdapterError("capabilities_invalid", "discovered capabilities are required")
    if capabilities.get("omnigent_version") != OMNIGENT_VERSION:
        raise AdapterError("omnigent_version_unsupported", "the adapter is verified against Omnigent "
                           + OMNIGENT_VERSION, found=capabilities.get("omnigent_version"))
    caps = (capabilities.get("harnesses") or {}).get(harness)
    if caps is None:
        raise AdapterError("harness_not_configured", "the host does not report this harness", harness=harness)
    return caps


def describe_support(capabilities, harness):
    """What this harness supports on this host, as discovered (never assumed)."""
    caps = _harness_caps(capabilities, harness)
    return {"harness": harness,
            "ready": caps.get("readiness") is True,
            "model_override": caps.get("model_catalog") is not None,
            "permission_modes": [m for m in caps.get("permission_modes", []) if m not in APPROVAL_SKIPPING],
            "approval_observable": caps.get("elicitation") not in (None, "none", "NONE"),
            "warm_reattach": str(caps.get("resume", "")).lower() == "warm_reattach",
            "conversation_history_on_fork": caps.get("fork_history") not in (None, "none", "NONE")}


# ---------------------------------------------------------------- launch

def _label(value):
    return str(value)[:LABEL_VALUE_MAX]


def build_launch_request(*, task, attempt, worker, workspace_receipt, capabilities, permission_mode=None,
                         features=(), bounded_minutes=None, initial_text=None, now=None):
    """Return a validated ``POST /v1/sessions`` body for one attempt. Never sent."""
    problems = validate_launch_inputs(task=task, attempt=attempt, worker=worker,
                                      workspace_receipt=workspace_receipt, capabilities=capabilities,
                                      permission_mode=permission_mode, features=features, now=now)
    if problems:
        raise AdapterError("launch_request_invalid", "the launch request cannot be built", reasons=problems)
    caps = _harness_caps(capabilities, worker["harness"])
    labels = {LABEL_TASK: _label(task["task_id"]), LABEL_ATTEMPT: _label(attempt["attempt_id"]),
              LABEL_DISPATCH: attempt["dispatch_key"], LABEL_WORKER: _label(worker["worker_id"])}
    body = {"agent_id": caps["agent_id"], "host_type": "external", "host_id": worker["omnigent_host_id"],
            "labels": labels,
            "title": _label(f"{task['task_id']} attempt {attempt['number']}")[:120]}
    body["model_override"] = worker["model"]
    if permission_mode is not None:
        body["permission_mode"] = permission_mode
    if bounded_minutes is not None:
        labels[LABEL_BOUNDED] = str(int(bounded_minutes))
    if workspace_receipt is not None:
        labels[LABEL_WORKSPACE] = workspace_receipt["workspace_id"]
        body["workspace"] = workspace_receipt["path"]
        if workspace_receipt.get("workspace_type", "repository") == "repository":
            # #212 provisioned the worktree at the exact base; Omnigent reuses it.
            body["git"] = {"branch_name": workspace_receipt["branch"], "existing_worktree": True,
                           "existing_branch": False}
    if initial_text:
        body["initial_items"] = [{"type": "message", "data": {"role": "user", "content": [
            {"type": "input_text", "text": initial_text}]}}]
    validate_launch_request(body, capabilities, worker["harness"])
    return body


def _parse_time(value):
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return parsed.astimezone(dt.timezone.utc) if parsed.tzinfo else None


def validate_launch_inputs(*, task, attempt, worker, workspace_receipt, capabilities, permission_mode=None,
                           features=(), now=None):
    problems = []
    now = now or dt.datetime.now(dt.timezone.utc)
    discovered = _parse_time((capabilities or {}).get("discovered_at")) if isinstance(capabilities, dict) else None
    if discovered is None:
        problems.append(_problem("capabilities_unfresh", "discovered capabilities carry no discovered_at time"))
    elif (now - discovered).total_seconds() > CAPABILITIES_MAX_AGE_SECONDS \
            or (discovered - now).total_seconds() > CAPABILITIES_MAX_SKEW_SECONDS:
        problems.append(_problem("capabilities_unfresh", "discovered capabilities are stale or in the future",
                                 discovered_at=capabilities.get("discovered_at")))
    try:
        caps = _harness_caps(capabilities, worker.get("harness"))
    except AdapterError as exc:
        return problems + [_problem(exc.code, exc.detail, **exc.facts)]
    support = describe_support(capabilities, worker["harness"])
    if not capabilities.get("host_online"):
        problems.append(_problem("host_offline", "the Omnigent host is not online"))
    if not (isinstance(worker.get("omnigent_host_id"), str) and HOST_ID.fullmatch(worker["omnigent_host_id"])):
        problems.append(_problem("host_id_missing", "a pinned 32-hex Omnigent host ID is required"))
    elif capabilities.get("host_id") != worker["omnigent_host_id"]:
        problems.append(_problem("host_mismatch", "discovered capabilities are for another host"))
    if capabilities.get("host_name") != worker.get("host_name"):
        problems.append(_problem("host_mismatch", "discovered host name differs from the worker's host"))
    if not worker.get("linux_account"):
        problems.append(_problem("execution_account_missing", "the worker's Linux execution account is unknown"))
    if not support["ready"]:
        problems.append(_problem("harness_not_ready", "the harness is not ready on this host",
                                 readiness=caps.get("readiness")))
    if not (isinstance(caps.get("agent_id"), str) and AGENT_ID.fullmatch(caps["agent_id"])):
        problems.append(_problem("agent_binding_missing",
                                 "no durable native wrapper agent ID is recorded for this harness"))
    model = worker.get("model")
    if model is None:
        problems.append(_problem("model_unspecified", "an exact model identifier is required; pin the worker's "
                                 "model in the routing policy instead of relying on the harness default"))
    else:
        if not (isinstance(model, str) and MODEL_ID.fullmatch(model)):
            problems.append(_problem("model_invalid", "model must be an exact Omnigent model identifier"))
        elif not support["model_override"]:
            problems.append(_problem("model_catalog_unavailable",
                                     "the host reports no model catalog, so the exact model cannot be verified"))
        elif model not in caps["model_catalog"]:
            problems.append(_problem("model_not_offered", "the exact model is not in the host catalog",
                                     model=model))
    if permission_mode is not None:
        if permission_mode in APPROVAL_SKIPPING:
            problems.append(_problem("permission_mode_refused", "approval-skipping modes are never requested",
                                     mode=permission_mode))
        elif permission_mode not in support["permission_modes"]:
            problems.append(_problem("permission_mode_unsupported", "the harness does not offer this mode",
                                     mode=permission_mode, supported=support["permission_modes"]))
    for feature in features:
        needs = FEATURE_PREREQUISITES.get((worker["harness"], feature))
        if needs is None:
            problems.append(_problem("feature_unknown", "the harness feature is not recognized", feature=feature))
            continue
        missing = [p for p in needs if (capabilities.get("prerequisites") or {}).get(p) != "qualified"]
        if missing:
            problems.append(_problem("host_prerequisite_unqualified",
                                     "a host prerequisite for this feature is not qualified",
                                     feature=feature, prerequisites=missing))
    if workspace_receipt is None:
        problems.append(_problem("workspace_receipt_missing",
                                 "every external-host launch needs a provisioned workspace receipt"))
    else:
        wtype = "repository" if task.get("repository") else "scratch"
        if workspace_receipt.get("workspace_type", "repository") != wtype:
            problems.append(_problem("workspace_receipt_mismatch", f"a {wtype} task needs a {wtype} workspace",
                                     field="workspace_type"))
        checks = [("linux_account", worker.get("linux_account")), ("omnigent_host_name", worker.get("host_name"))]
        if wtype == "repository":
            checks += [("repository", task.get("repository")), ("branch", task.get("task_branch"))]
        for key, expected in checks:
            if workspace_receipt.get(key) != expected:
                problems.append(_problem("workspace_receipt_mismatch",
                                         f"workspace receipt {key} does not match the attempt", field=key))
        path = workspace_receipt.get("path")
        if not (isinstance(path, str) and path.startswith("/") and "~" not in path):
            problems.append(_problem("workspace_path_invalid", "workspace must be an absolute host path"))
    for key in ("attempt_id", "dispatch_key"):
        if not isinstance(attempt.get(key), str) or not attempt[key]:
            problems.append(_problem("attempt_identity_missing", f"attempt {key} is required"))
    return problems


def validate_launch_request(body, capabilities, harness):
    """Check a body against the Omnigent v0.24.0 request contract."""
    problems = []
    if "harness_override" in body:
        problems.append(_problem("harness_override_refused",
                                 "native harnesses are selected by agent binding; Omnigent refuses "
                                 "harness_override for native wrapper agents"))
    if body.get("host_type") != "external":
        problems.append(_problem("host_type_invalid", "only external hosts are used"))
    if body.get("git") is not None and not body.get("host_id"):
        problems.append(_problem("git_requires_host", "git options require host_id"))
    if body.get("host_id") and not body.get("workspace"):
        problems.append(_problem("workspace_required", "an external host session needs a workspace path"))
    git = body.get("git") or {}
    if git.get("base_branch") and (git.get("existing_branch") or git.get("existing_worktree")):
        problems.append(_problem("git_options_conflict", "base_branch excludes existing branch/worktree"))
    if git.get("existing_branch") and git.get("existing_worktree"):
        problems.append(_problem("git_options_conflict", "existing_branch and existing_worktree are exclusive"))
    for key, value in (body.get("labels") or {}).items():
        if not isinstance(key, str) or not isinstance(value, str) or len(key) > LABEL_KEY_MAX \
                or len(value) > LABEL_VALUE_MAX:
            problems.append(_problem("label_invalid", "labels are strings within Omnigent column limits", key=key))
        if key.startswith(SERVER_OWNED_LABEL_PREFIXES):
            problems.append(_problem("label_reserved", "server-owned label namespace", key=key))
    for key in (LABEL_TASK, LABEL_ATTEMPT, LABEL_DISPATCH):
        if key not in (body.get("labels") or {}):
            problems.append(_problem("label_missing", "task, attempt and dispatch labels are required", key=key))
    mode = body.get("permission_mode")
    if mode is not None and (mode in APPROVAL_SKIPPING or mode not in PERMISSION_MODES.get(harness, ())):
        problems.append(_problem("permission_mode_unsupported", "mode is refused or not offered", mode=mode))
    if problems:
        raise AdapterError("launch_request_invalid", "the launch request violates the Omnigent contract",
                           reasons=problems)
    return True


def dispatch(body):
    """Session dispatch is disabled in this increment."""
    raise AdapterError("dispatch_disabled", "session dispatch is disabled; nothing was sent")


# ---------------------------------------------------------------- status

def interpret_session(snapshot):
    """Map a ``GET /v1/sessions/{id}`` snapshot (plus labels) to an orchestration status.

    Returns ``status`` in: running, idle, approval_pending, failed, missing,
    disconnected, unknown. Approval-pending takes precedence over running
    because a blocked session makes no progress.
    """
    if not isinstance(snapshot, dict):
        raise AdapterError("session_invalid", "session snapshot must be an object")
    labels = snapshot.get("labels") or {}
    session_id = snapshot.get("id") or snapshot.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        raise AdapterError("session_invalid", "session snapshot has no id")
    dispatch_key = labels.get(LABEL_DISPATCH)
    if not isinstance(dispatch_key, str) or not dispatch_key:
        raise AdapterError("session_unlabelled", "session lacks the RootedOps dispatch label",
                           session_id=session_id)
    raw = snapshot.get("status")
    out = {"session_id": session_id, "dispatch_key": dispatch_key, "raw_status": raw,
           "task_id": labels.get(LABEL_TASK), "attempt_id": labels.get(LABEL_ATTEMPT)}
    if raw == "missing" or snapshot.get("archived") is True:
        out["status"] = "missing" if raw == "missing" else "closed"
    elif snapshot.get("host_online") is False:
        out["status"] = "missing" if not snapshot.get("host_resumable") else "disconnected"
    elif snapshot.get("pending_elicitations"):
        out["status"] = "approval_pending"
        out["pending_approvals"] = len(snapshot["pending_elicitations"])
    elif raw == "failed":
        error = snapshot.get("last_task_error") or {}
        out["status"] = "failed"
        out["failure_code"] = error.get("code") if isinstance(error, dict) else None
    elif raw in ("running", "waiting", "launching"):
        out["status"] = "running"
    elif raw == "idle":
        out["status"] = "idle"
    else:
        out["status"] = "unknown"
    return out


def find_sessions_by_dispatch_key(listing, dispatch_key):
    """Sessions carrying a dispatch key. Omnigent has no label filter, so callers
    page ``GET /v1/sessions`` and read each session's labels into ``listing``."""
    return [s for s in listing if isinstance(s, dict) and (s.get("labels") or {}).get(LABEL_DISPATCH) == dispatch_key]


def build_continuation(session_id, text, *, same_attempt=True):
    """``POST /v1/sessions/{id}/events`` body for a follow-up within the same attempt.

    Continuation stays within one worker, host and harness. Moving a task to
    another worker is a handoff (a new session from a published checkpoint),
    never a fork or continuation of the previous conversation.
    """
    if not same_attempt:
        raise AdapterError("continuation_cross_worker",
                           "cross-worker transfer is a task handoff, not a conversation continuation")
    if not isinstance(text, str) or not text.strip():
        raise AdapterError("continuation_invalid", "continuation text is required")
    return {"path": f"/v1/sessions/{session_id}/events",
            "body": {"type": "message", "data": {"role": "user", "content": [{"type": "input_text",
                                                                              "text": text}]}},
            "dispatch": DISPATCH_DISABLED}
