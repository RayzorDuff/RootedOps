"""Deterministic development-objective contracts and isolated plan scheduling.

This module deliberately plans work without invoking a model. Worker execution
is injected by a separately qualified adapter layer; planning, quota admission,
workspace export and scope checks remain deterministic.
"""
from __future__ import annotations

from dataclasses import dataclass
import difflib
from concurrent.futures import ThreadPoolExecutor, wait
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

from .schema import ContractError

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
MAX_WORKSPACE_BYTES = 25_000_000
MAX_FILE_BYTES = 2_000_000
MAX_TIMEOUT_SECONDS = 86_400
MAX_OBJECTIVE_REQUESTS = 100
MAX_OBJECTIVE_TOKENS = 2_000_000
SENSITIVE_PARTS = {".git", ".ssh", ".aws", ".codex", ".opencode", "node_modules"}


class ObjectiveError(ContractError):
    """The objective or assignment plan violates a deterministic contract."""


def _text(value: Any, label: str, *, limit: int = 4000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ObjectiveError(f"{label} must be a nonempty string of at most {limit} characters")
    return value.strip()


def _strings(value: Any, label: str, *, required: bool = False) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise ObjectiveError(f"{label} must be a list of nonempty strings")
    result = tuple(dict.fromkeys(item.strip() for item in value))
    if required and not result:
        raise ObjectiveError(f"{label} must not be empty")
    return result


def validate_scope(scope: str) -> str:
    if (not isinstance(scope, str) or not scope or scope.startswith(("/", "\\", "-", ":"))
            or "\\" in scope or "*" in scope or any(ord(char) < 32 or ord(char) == 127 for char in scope)):
        raise ObjectiveError("Scopes must be literal relative POSIX paths")
    parts = PurePosixPath(scope).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ObjectiveError("Scopes cannot contain empty, dot, or parent path components")
    if any(part in SENSITIVE_PARTS or (part.startswith(".env") and part != ".env.example")
           or part.endswith((".pem", ".key", ".p12")) for part in parts):
        raise ObjectiveError("Sensitive or private paths cannot be included in an assignment scope")
    return PurePosixPath(*parts).as_posix()


def scopes_overlap(left: str, right: str) -> bool:
    left, right = left.rstrip("/"), right.rstrip("/")
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


@dataclass(frozen=True)
class QuotaDomain:
    domain_id: str
    allowance_state: str
    request_limit: int | None
    token_limit: int | None
    observed_at: str | None = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "QuotaDomain":
        domain_id = _text(raw.get("id"), "quota domain id", limit=120)
        state = raw.get("allowance_state")
        if state not in ("verified", "unknown", "not-applicable"):
            raise ObjectiveError(f"Quota domain {domain_id}: invalid allowance_state")
        request_limit, token_limit = raw.get("request_limit"), raw.get("token_limit")
        for label, value in (("request_limit", request_limit), ("token_limit", token_limit)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise ObjectiveError(f"Quota domain {domain_id}: {label} must be a nonnegative integer or null")
        if state == "verified" and request_limit is None and token_limit is None:
            raise ObjectiveError(f"Quota domain {domain_id}: verified quota needs a numeric limit")
        if state == "not-applicable" and (request_limit is not None or token_limit is not None):
            raise ObjectiveError(f"Quota domain {domain_id}: not-applicable quota cannot have limits")
        observed_at = raw.get("observed_at")
        if observed_at is not None:
            observed_at = _text(observed_at, "quota observation time", limit=80)
        return cls(domain_id, state, request_limit, token_limit, observed_at)


@dataclass(frozen=True)
class Resource:
    resource_id: str
    execution_agent: str
    inference_provider: str
    model: str
    execution_location: str
    auth_profile: str
    quota_domain: str
    max_concurrency: int
    billing: str
    eligible_beneficiaries: tuple[str, ...]
    capabilities: tuple[str, ...]
    qualified: bool
    qualification_revision: str | None = None
    concurrency_evidence: str | None = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Resource":
        rid = _text(raw.get("id"), "resource id", limit=120)
        concurrency = raw.get("max_concurrency", 1)
        if isinstance(concurrency, bool) or not isinstance(concurrency, int) or not 1 <= concurrency <= 32:
            raise ObjectiveError(f"Resource {rid}: max_concurrency must be 1..32")
        evidence = raw.get("concurrency_evidence")
        if evidence is not None:
            evidence = _text(evidence, f"Resource {rid} concurrency evidence", limit=300)
        if raw.get("execution_location") == "dell-windows" and concurrency > 1 and evidence is None:
            raise ObjectiveError("Dell resource concurrency above one requires measured capacity evidence")
        billing = raw.get("billing")
        if billing not in ("local", "included-subscription", "verified-free", "paid"):
            raise ObjectiveError(f"Resource {rid}: billing must be explicit")
        if billing == "paid":
            raise ObjectiveError("Paid resources are outside this zero-spending objective scheduler")
        qualified = raw.get("qualified")
        if not isinstance(qualified, bool):
            raise ObjectiveError(f"Resource {rid}: qualified must be boolean")
        revision = raw.get("qualification_revision")
        if revision is not None and not SHA_RE.fullmatch(str(revision)):
            raise ObjectiveError(f"Resource {rid}: qualification_revision must be a full commit SHA")
        return cls(
            rid,
            _text(raw.get("execution_agent"), f"Resource {rid} execution_agent", limit=100),
            _text(raw.get("inference_provider"), f"Resource {rid} inference_provider", limit=100),
            _text(raw.get("model"), f"Resource {rid} model", limit=200),
            _text(raw.get("execution_location"), f"Resource {rid} execution_location", limit=100),
            _text(raw.get("auth_profile", "default"), f"Resource {rid} auth_profile", limit=100),
            _text(raw.get("quota_domain"), f"Resource {rid} quota_domain", limit=120),
            concurrency,
            billing,
            _strings(raw.get("eligible_beneficiaries"), f"Resource {rid} eligible_beneficiaries", required=True),
            _strings(raw.get("capabilities"), f"Resource {rid} capabilities", required=True),
            qualified,
            revision,
            evidence,
        )


@dataclass(frozen=True)
class Assignment:
    assignment_id: str
    prompt: str
    resource_id: str
    beneficiary: str
    dependencies: tuple[str, ...]
    read_scopes: tuple[str, ...]
    write_scopes: tuple[str, ...]
    acceptance_criteria: tuple[str, ...]
    deliverables: tuple[str, ...]
    validation: tuple[str, ...]
    interface_contracts: tuple[str, ...]
    capabilities: tuple[str, ...]
    request_budget: int
    token_budget: int
    allow_unknown_allowance: bool = False

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Assignment":
        aid = _text(raw.get("id"), "assignment id", limit=80)
        if not ID_RE.fullmatch(aid):
            raise ObjectiveError(f"Invalid assignment id: {aid}")
        request_budget, token_budget = raw.get("request_budget"), raw.get("token_budget")
        if isinstance(request_budget, bool) or not isinstance(request_budget, int) or not 1 <= request_budget <= MAX_OBJECTIVE_REQUESTS:
            raise ObjectiveError(f"Assignment {aid}: request_budget must be 1..{MAX_OBJECTIVE_REQUESTS}")
        if isinstance(token_budget, bool) or not isinstance(token_budget, int) or not 1 <= token_budget <= MAX_OBJECTIVE_TOKENS:
            raise ObjectiveError(f"Assignment {aid}: token_budget must be 1..{MAX_OBJECTIVE_TOKENS}")
        allow_unknown = raw.get("allow_unknown_allowance", False)
        if not isinstance(allow_unknown, bool):
            raise ObjectiveError(f"Assignment {aid}: allow_unknown_allowance must be boolean")
        read_scopes = tuple(validate_scope(scope) for scope in _strings(raw.get("read_scopes"), f"Assignment {aid} read_scopes"))
        write_scopes = tuple(validate_scope(scope) for scope in _strings(raw.get("write_scopes"), f"Assignment {aid} write_scopes", required=True))
        return cls(
            aid,
            _text(raw.get("prompt"), f"Assignment {aid} prompt", limit=20_000),
            _text(raw.get("resource_id"), f"Assignment {aid} resource_id", limit=120),
            _text(raw.get("beneficiary"), f"Assignment {aid} beneficiary", limit=120),
            _strings(raw.get("depends_on", []), f"Assignment {aid} depends_on"),
            read_scopes,
            write_scopes,
            _strings(raw.get("acceptance_criteria"), f"Assignment {aid} acceptance_criteria", required=True),
            _strings(raw.get("deliverables"), f"Assignment {aid} deliverables", required=True),
            _strings(raw.get("validation", []), f"Assignment {aid} validation"),
            _strings(raw.get("interface_contracts", []), f"Assignment {aid} interface_contracts"),
            _strings(raw.get("capabilities"), f"Assignment {aid} capabilities", required=True),
            request_budget,
            token_budget,
            allow_unknown,
        )


@dataclass(frozen=True)
class DevelopmentObjective:
    objective_id: str
    repository: Path
    baseline_revision: str
    handoff: str
    beneficiary: str
    disclosure_authorized: bool
    acceptance_criteria: tuple[str, ...]
    deadline_seconds: int
    request_budget: int
    token_budget: int
    max_concurrency: int
    resources: tuple[Resource, ...]
    quota_domains: tuple[QuotaDomain, ...]
    assignments: tuple[Assignment, ...]
    integration_order: tuple[str, ...]

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "DevelopmentObjective":
        if not isinstance(raw, Mapping):
            raise ObjectiveError("Objective plan must be a JSON object")
        oid = _text(raw.get("objective_id"), "objective_id", limit=80)
        if not ID_RE.fullmatch(oid):
            raise ObjectiveError("Invalid objective_id")
        baseline = raw.get("baseline_revision")
        if not isinstance(baseline, str) or not SHA_RE.fullmatch(baseline):
            raise ObjectiveError("baseline_revision must be a full immutable commit SHA")
        disclosure = raw.get("disclosure_authorized")
        if not isinstance(disclosure, bool):
            raise ObjectiveError("disclosure_authorized must be explicit")
        deadline = raw.get("deadline_seconds")
        if isinstance(deadline, bool) or not isinstance(deadline, int) or not 1 <= deadline <= MAX_TIMEOUT_SECONDS:
            raise ObjectiveError(f"deadline_seconds must be 1..{MAX_TIMEOUT_SECONDS}")
        request_budget = raw.get("request_budget")
        token_budget = raw.get("token_budget")
        max_concurrency = raw.get("max_concurrency", 1)
        for label, value, upper in (("request_budget", request_budget, MAX_OBJECTIVE_REQUESTS),
                                    ("token_budget", token_budget, MAX_OBJECTIVE_TOKENS),
                                    ("max_concurrency", max_concurrency, 32)):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= upper:
                raise ObjectiveError(f"{label} must be 1..{upper}")
        repository = Path(_text(raw.get("repository"), "repository", limit=1000)).expanduser().absolute()
        resources_raw, quotas_raw, assignments_raw = raw.get("resources"), raw.get("quota_domains"), raw.get("assignments")
        if not isinstance(resources_raw, list) or not isinstance(quotas_raw, list) or not isinstance(assignments_raw, list) or not assignments_raw:
            raise ObjectiveError("resources, quota_domains, and nonempty assignments lists are required")
        resources = tuple(Resource.from_dict(item) for item in resources_raw)
        quotas = tuple(QuotaDomain.from_dict(item) for item in quotas_raw)
        assignments = tuple(Assignment.from_dict(item) for item in assignments_raw)
        order_raw = raw.get("integration_order", [item.assignment_id for item in assignments])
        order = _strings(order_raw, "integration_order", required=True)
        objective = cls(
            oid, repository, baseline, _text(raw.get("handoff"), "original handoff", limit=30_000),
            _text(raw.get("beneficiary"), "beneficiary", limit=120), disclosure,
            _strings(raw.get("acceptance_criteria"), "objective acceptance_criteria", required=True),
            deadline, request_budget, token_budget, max_concurrency, resources, quotas, assignments, order,
        )
        validate_objective(objective)
        return objective


def _transitive_dependencies(assignments: Mapping[str, Assignment], assignment_id: str) -> set[str]:
    seen: set[str] = set()
    pending = list(assignments[assignment_id].dependencies)
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        pending.extend(assignments[current].dependencies)
    return seen


def validate_objective(objective: DevelopmentObjective, *, verify_git: bool = False) -> None:
    assignments = {item.assignment_id: item for item in objective.assignments}
    resources = {item.resource_id: item for item in objective.resources}
    quotas = {item.domain_id: item for item in objective.quota_domains}
    if len(assignments) != len(objective.assignments) or len(resources) != len(objective.resources) or len(quotas) != len(objective.quota_domains):
        raise ObjectiveError("Objective, resource, quota-domain, and assignment identifiers must be unique")
    if set(objective.integration_order) != set(assignments) or len(objective.integration_order) != len(assignments):
        raise ObjectiveError("integration_order must name every assignment exactly once")
    if sum(a.request_budget for a in assignments.values()) > objective.request_budget:
        raise ObjectiveError("Sum of assignment request budgets exceeds objective request_budget")
    if sum(a.token_budget for a in assignments.values()) > objective.token_budget:
        raise ObjectiveError("Sum of assignment token budgets exceeds objective token_budget")
    for assignment in assignments.values():
        if assignment.beneficiary != objective.beneficiary:
            raise ObjectiveError(f"Assignment {assignment.assignment_id} changes the objective beneficiary")
        if not objective.disclosure_authorized:
            raise ObjectiveError("Disclosure must be explicitly authorized before assigning source to a worker")
        if assignment.resource_id not in resources:
            raise ObjectiveError(f"Assignment {assignment.assignment_id} selects an unknown resource")
        resource = resources[assignment.resource_id]
        if not resource.qualified:
            raise ObjectiveError(f"Resource {resource.resource_id} is not qualified")
        if assignment.beneficiary not in resource.eligible_beneficiaries:
            raise ObjectiveError(f"Resource {resource.resource_id} is not eligible for beneficiary {assignment.beneficiary}")
        if not set(assignment.capabilities).issubset(resource.capabilities):
            raise ObjectiveError(f"Resource {resource.resource_id} lacks a requested worker capability")
        if resource.quota_domain not in quotas:
            raise ObjectiveError(f"Resource {resource.resource_id} references an undeclared quota domain")
        if assignment.dependencies and not set(assignment.dependencies).issubset(assignments):
            raise ObjectiveError(f"Assignment {assignment.assignment_id} has an unknown dependency")
        if assignment.assignment_id in assignment.dependencies:
            raise ObjectiveError(f"Assignment {assignment.assignment_id} cannot depend on itself")
        quota = quotas[resource.quota_domain]
        if quota.allowance_state == "unknown" and not assignment.allow_unknown_allowance:
            # Kept schedulable only after an explicit per-assignment exception.
            pass
    # A dependency must precede its dependent in integration order.
    position = {assignment_id: index for index, assignment_id in enumerate(objective.integration_order)}
    for assignment in assignments.values():
        deps = _transitive_dependencies(assignments, assignment.assignment_id)
        if any(position[dep] >= position[assignment.assignment_id] for dep in deps):
            raise ObjectiveError("integration_order must place dependencies before dependents")
    # Intersecting write scopes require an explicit transitive dependency path.
    ids = list(assignments)
    for i, left_id in enumerate(ids):
        for right_id in ids[i + 1:]:
            left, right = assignments[left_id], assignments[right_id]
            overlap = any(scopes_overlap(a, b) for a in left.write_scopes for b in right.write_scopes)
            ordered = left_id in _transitive_dependencies(assignments, right_id) or right_id in _transitive_dependencies(assignments, left_id)
            if overlap and not ordered:
                raise ObjectiveError(f"Assignments {left_id} and {right_id} have overlapping write scopes without dependency ordering")
    if verify_git:
        if not objective.repository.is_dir():
            raise ObjectiveError("Objective repository does not exist")
        result = _git(objective.repository, "rev-parse", "--verify", f"{objective.baseline_revision}^{{commit}}")
        if result.stdout.strip() != objective.baseline_revision:
            raise ObjectiveError("Objective baseline does not resolve to the exact immutable revision")


def _git(repo: Path, *args: str, timeout: float = 15) -> subprocess.CompletedProcess[bytes]:
    try:
        result = subprocess.run(["git", "-C", str(repo), *args], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ObjectiveError("Git source inspection failed or timed out") from exc
    if result.returncode != 0:
        raise ObjectiveError("Git source inspection failed")
    return result


def plan_ready_batch(objective: DevelopmentObjective, states: Mapping[str, str] | None = None,
                     *, active: Mapping[str, int] | None = None,
    reserved_requests: int = 0, reserved_tokens: int = 0,
    quota_reserved: Mapping[str, Mapping[str, int]] | None = None) -> dict[str, Any]:
    """Choose a deterministic batch without inference or resource fallback."""
    states = dict(states or {})
    active = dict(active or {})
    assignment_map = {item.assignment_id: item for item in objective.assignments}
    resources = {item.resource_id: item for item in objective.resources}
    quotas = {item.domain_id: item for item in objective.quota_domains}
    ready: list[str] = []
    waiting: dict[str, str] = {}
    spent_requests, spent_tokens = reserved_requests, reserved_tokens
    quota_reserved = quota_reserved or {}
    reserved_by_domain: dict[str, tuple[int, int]] = {
        domain: (int(values.get("requests", 0)), int(values.get("tokens", 0)))
        for domain, values in quota_reserved.items()
    }
    for aid in objective.integration_order:
        item = assignment_map[aid]
        if states.get(aid, "pending") != "pending":
            continue
        deps = [states.get(dep, "pending") for dep in item.dependencies]
        if any(status in ("failed", "blocked", "cancelled") for status in deps):
            waiting[aid] = "dependency-failed"
            continue
        if any(status != "succeeded" for status in deps):
            waiting[aid] = "dependency-pending"
            continue
        resource = resources[item.resource_id]
        if not resource.qualified:
            waiting[aid] = "resource-unqualified"
            continue
        if active.get(resource.resource_id, 0) >= resource.max_concurrency:
            waiting[aid] = "resource-concurrency-limit"
            continue
        quota = quotas[resource.quota_domain]
        if quota.allowance_state == "unknown" and not item.allow_unknown_allowance:
            waiting[aid] = "allowance-unknown-needs-explicit-approval"
            continue
        if spent_requests + item.request_budget > objective.request_budget or spent_tokens + item.token_budget > objective.token_budget:
            waiting[aid] = "objective-budget-exhausted"
            continue
        prior_requests, prior_tokens = reserved_by_domain.get(quota.domain_id, (0, 0))
        domain_requests = prior_requests + item.request_budget
        domain_tokens = prior_tokens + item.token_budget
        if quota.request_limit is not None and domain_requests > quota.request_limit:
            waiting[aid] = "shared-quota-request-limit"
            continue
        if quota.token_limit is not None and domain_tokens > quota.token_limit:
            waiting[aid] = "shared-quota-token-limit"
            continue
        if len(ready) >= objective.max_concurrency:
            waiting[aid] = "objective-concurrency-limit"
            continue
        ready.append(aid)
        spent_requests += item.request_budget
        spent_tokens += item.token_budget
        reserved_by_domain[quota.domain_id] = (domain_requests, domain_tokens)
        active[resource.resource_id] = active.get(resource.resource_id, 0) + 1
    return {"ready": ready, "waiting": waiting,
            "reserved_requests": spent_requests, "reserved_tokens": spent_tokens,
            "quota_reservations": {key: {"requests":value[0],"tokens":value[1]}
                                   for key, value in reserved_by_domain.items()}}


@dataclass(frozen=True)
class ScopedWorkspace:
    path: Path
    baseline_revision: str
    files: Mapping[str, bytes]
    modes: Mapping[str, int]
    digest: str


def _scope_matches(path: str, scopes: Iterable[str]) -> bool:
    return any(path == scope.rstrip("/") or path.startswith(scope.rstrip("/") + "/") for scope in scopes)


def create_scoped_workspace(repository: Path, baseline_revision: str, read_scopes: Iterable[str],
                            write_scopes: Iterable[str], destination: Path) -> ScopedWorkspace:
    """Export exact baseline regular files into a private workspace without Git metadata."""
    repository = Path(repository).expanduser().resolve()
    read_scopes = tuple(validate_scope(item) for item in read_scopes)
    write_scopes = tuple(validate_scope(item) for item in write_scopes)
    if not write_scopes:
        raise ObjectiveError("Assignment requires at least one literal write scope")
    destination = Path(destination).expanduser().absolute()
    if destination.exists() or destination.is_symlink():
        raise ObjectiveError("Assignment workspace destination must be new")
    parent = destination.parent
    if parent.is_symlink() or not parent.is_dir():
        raise ObjectiveError("Assignment workspace parent must be an existing private directory")
    parent_info = parent.stat()
    if parent_info.st_uid != os.getuid() or stat.S_IMODE(parent_info.st_mode) & 0o077:
        raise ObjectiveError("Assignment workspace parent must be owned and private; it is never chmodded")
    if not SHA_RE.fullmatch(str(baseline_revision)):
        raise ObjectiveError("Assignment baseline must be a full commit SHA")
    resolved = _git(repository, "rev-parse", "--verify", f"{baseline_revision}^{{commit}}")
    if resolved.stdout.decode().strip() != baseline_revision:
        raise ObjectiveError("Assignment baseline does not resolve exactly")
    listing = _git(repository, "ls-tree", "-r", "-z", "--full-tree", baseline_revision).stdout
    destination.mkdir(mode=0o700, parents=True)
    files: dict[str, bytes] = {}
    modes: dict[str, int] = {}
    total = 0
    try:
        for record in listing.split(b"\0"):
            if not record:
                continue
            metadata, raw_name = record.split(b"\t", 1)
            name = raw_name.decode("utf-8", errors="strict")
            if not (_scope_matches(name, read_scopes) or _scope_matches(name, write_scopes)):
                continue
            name = validate_scope(name)
            mode_text, kind, object_id = metadata.decode("ascii").split()
            if mode_text not in ("100644", "100755") or kind != "blob":
                raise ObjectiveError(f"Refusing non-regular source path in assignment scope: {name}")
            blob = _git(repository, "cat-file", "blob", object_id).stdout
            if len(blob) > MAX_FILE_BYTES:
                raise ObjectiveError(f"Source file exceeds assignment file limit: {name}")
            total += len(blob)
            if total > MAX_WORKSPACE_BYTES:
                raise ObjectiveError("Scoped assignment source exceeds workspace size limit")
            target = destination.joinpath(*PurePosixPath(name).parts)
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            target.write_bytes(blob)
            target.chmod(0o700 if mode_text == "100755" else 0o600)
            files[name], modes[name] = blob, 0o100755 if mode_text == "100755" else 0o100644
        if not files:
            raise ObjectiveError("No committed files match assignment read/write scopes")
    except Exception:
        # Preserve partial workspace evidence; caller receives its location on failure.
        raise
    manifest = "\n".join(f"{name}\0{hashlib.sha256(data).hexdigest()}\0{modes[name]}" for name, data in sorted(files.items()))
    digest = hashlib.sha256(manifest.encode()).hexdigest()
    return ScopedWorkspace(destination, baseline_revision, files, modes, digest)


def changed_files(workspace: ScopedWorkspace, write_scopes: Iterable[str]) -> dict[str, bytes | None]:
    """Return edits, deletions, and newly created files; reject any out-of-scope change."""
    write_scopes = tuple(validate_scope(item) for item in write_scopes)
    current: dict[str, bytes] = {}
    total = 0
    for root, directories, filenames in os.walk(workspace.path, followlinks=False):
        for name in list(directories):
            directory = Path(root) / name
            if directory == workspace.path / ".git":
                if directory.is_symlink() or not directory.is_dir():
                    raise ObjectiveError("Assignment Git metadata is unsafe")
                directories.remove(name)
                continue
            if directory.is_symlink():
                raise ObjectiveError("Assignment result contains a symlink directory")
        for name in filenames:
            path = Path(root) / name
            if path.is_symlink() or not path.is_file():
                raise ObjectiveError("Assignment result contains a symlink or special file")
            relative = path.relative_to(workspace.path).as_posix()
            validate_scope(relative)
            file_mode = stat.S_IMODE(path.stat().st_mode)
            expected_executable = bool(workspace.modes.get(relative, 0) & 0o111)
            if bool(file_mode & 0o111) != expected_executable:
                raise ObjectiveError(f"Assignment result changed an unsupported executable mode: {relative}")
            data = path.read_bytes()
            total += len(data)
            if len(data) > MAX_FILE_BYTES or total > MAX_WORKSPACE_BYTES:
                raise ObjectiveError("Assignment result exceeds workspace size limit")
            current[relative] = data
    result: dict[str, bytes | None] = {}
    for path in sorted(set(workspace.files) | set(current)):
        before, after = workspace.files.get(path), current.get(path)
        if before == after:
            continue
        if not _scope_matches(path, write_scopes):
            raise ObjectiveError(f"Assignment changed outside approved write scopes: {path}")
        result[path] = after
    return result


def create_text_patch(workspace: ScopedWorkspace, changes: Mapping[str, bytes | None]) -> str:
    """Produce a reviewable unified text patch; binary changes fail closed."""
    output: list[str] = []
    for path, after in sorted(changes.items()):
        before = workspace.files.get(path, b"")
        if after is None:
            new = b""
        else:
            new = after
        try:
            old_lines = before.decode("utf-8").splitlines(keepends=True)
            new_lines = new.decode("utf-8").splitlines(keepends=True)
        except UnicodeDecodeError as exc:
            raise ObjectiveError(f"Binary patch transport is not enabled for {path}") from exc
        old_name = "/dev/null" if path not in workspace.files else f"a/{path}"
        new_name = "/dev/null" if after is None else f"b/{path}"
        output.extend(difflib.unified_diff(old_lines, new_lines, fromfile=old_name, tofile=new_name))
    return "".join(output)


OBJECTIVE_STATES = {"pending", "prepared", "dispatched", "running", "failed", "cancelled",
                    "recovered", "validated", "integrated"}
STATE_TRANSITIONS = {
    "pending": {"prepared", "failed", "cancelled"},
    "prepared": {"dispatched", "failed", "cancelled", "recovered"},
    "dispatched": {"running", "failed", "cancelled"},
    "running": {"failed", "cancelled", "recovered"},
    "failed": {"dispatched", "recovered"},
    "cancelled": {"dispatched", "recovered"},
    "recovered": {"dispatched", "failed", "validated"},
    "validated": {"integrated", "failed"},
    "integrated": set(),
}


def _atomic_private_json(path: Path, payload: Mapping[str, Any], *, replace: bool) -> None:
    path = Path(path).absolute()
    parent = path.parent
    if parent.is_symlink() or not parent.is_dir():
        raise ObjectiveError("Objective manifest parent must be an existing private directory")
    info = parent.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ObjectiveError("Objective manifest parent must be owned and private; it is never chmodded")
    if path.is_symlink():
        raise ObjectiveError("Objective manifest cannot be a symlink")
    if path.exists():
        old = path.stat()
        if not replace or not path.is_file() or old.st_uid != os.getuid() or stat.S_IMODE(old.st_mode) & 0o077:
            raise ObjectiveError("Objective manifest exists or is not a private owned file")
    temporary = parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    data = (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        path.chmod(0o600)
        directory_fd = os.open(parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def read_objective_manifest(path: Path) -> dict[str, Any]:
    path = Path(path).expanduser()
    if path.is_symlink() or not path.is_file():
        raise ObjectiveError("Objective manifest must be a regular non-symlink file")
    info = path.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ObjectiveError("Objective manifest must be owned and private")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ObjectiveError("Objective manifest is not valid JSON") from exc
    if (not isinstance(payload, dict) or payload.get("schema_version") != 1
            or not isinstance(payload.get("assignments"), dict)):
        raise ObjectiveError("Unsupported objective manifest")
    return payload


def prepare_objective(objective: DevelopmentObjective, workspace_root: Path) -> Path:
    """Create private, no-remote Git repositories at an immutable scoped baseline."""
    root = Path(workspace_root).expanduser().absolute()
    if root.is_symlink() or not root.is_dir():
        raise ObjectiveError("Workspace root must be a pre-created private directory")
    info = root.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ObjectiveError("Workspace root must be owned and private; it is never chmodded")
    manifest_path = root / "objective-manifest.json"
    records = {}
    for item in objective.assignments:
        records[item.assignment_id] = {
            "state": "pending", "resource_id": item.resource_id,
            "dependencies": list(item.dependencies), "read_scopes": list(item.read_scopes),
            "write_scopes": list(item.write_scopes), "workspace": str(root / item.assignment_id),
            "request_budget": item.request_budget, "token_budget": item.token_budget,
            "allow_unknown_allowance": item.allow_unknown_allowance,
            "workspace_baseline": None, "source_digest": None, "result": None, "history": [],
        }
    manifest = {"schema_version": 1, "objective_id": objective.objective_id,
                "repository": str(objective.repository), "baseline_revision": objective.baseline_revision,
                "beneficiary": objective.beneficiary, "disclosure_authorized": objective.disclosure_authorized,
                "deadline_seconds": objective.deadline_seconds, "request_budget": objective.request_budget,
                "token_budget": objective.token_budget, "max_concurrency": objective.max_concurrency,
                "resources": [{"id": item.resource_id, "quota_domain": item.quota_domain,
                               "max_concurrency": item.max_concurrency, "qualified": item.qualified}
                              for item in objective.resources],
                "quota_domains": [{"id": item.domain_id, "allowance_state": item.allowance_state,
                                   "request_limit": item.request_limit, "token_limit": item.token_limit}
                                  for item in objective.quota_domains],
                "integration_order": list(objective.integration_order), "assignments": records}
    _atomic_private_json(manifest_path, manifest, replace=False)
    for item in objective.assignments:
        record = manifest["assignments"][item.assignment_id]
        try:
            scoped = create_scoped_workspace(objective.repository, objective.baseline_revision,
                item.read_scopes, item.write_scopes, Path(record["workspace"]))
            _git(scoped.path, "init", "-q")
            _git(scoped.path, "add", "-A")
            _git(scoped.path, "-c", "user.name=RootedOps Mac AI", "-c",
                 "user.email=mac-ai-handoff@localhost", "commit", "-qm",
                 f"Scoped objective {objective.objective_id} assignment {item.assignment_id}")
            if _git(scoped.path, "remote").stdout.strip():
                raise ObjectiveError("Prepared assignment repository unexpectedly has a remote")
            record.update(state="prepared", workspace_baseline=_git(scoped.path, "rev-parse", "HEAD").stdout.decode().strip(),
                          source_digest=scoped.digest)
        except Exception as exc:
            record.update(state="failed", error_code=type(exc).__name__)
            record["history"].append({"state": "failed", "at": datetime.now(timezone.utc).isoformat(),
                                      "evidence": "preparation-failed"})
            _atomic_private_json(manifest_path, manifest, replace=True)
            raise
        record["history"].append({"state": "prepared", "at": datetime.now(timezone.utc).isoformat(),
                                  "evidence": scoped.digest})
        _atomic_private_json(manifest_path, manifest, replace=True)
    return manifest_path


def progress_report(manifest_path: Path) -> dict[str, Any]:
    manifest = read_objective_manifest(manifest_path)
    statuses = {aid: record.get("state", "unknown") for aid, record in manifest["assignments"].items()}
    scheduler = manifest.get("resources") and manifest.get("quota_domains")
    batch = {"ready": [], "waiting": {}}
    if statuses and scheduler:
        states = {aid: ("succeeded" if state in ("validated", "integrated") else "pending")
                  for aid, state in statuses.items()}
        resources = {entry["id"]: entry for entry in manifest["resources"]}
        reserved_requests = reserved_tokens = 0
        quota_reserved: dict[str, dict[str, int]] = {}
        active: dict[str, int] = {}
        for aid, record in manifest["assignments"].items():
            if not any(event.get("state") == "dispatched" for event in record.get("history", [])):
                continue
            reserved_requests += record["request_budget"]
            reserved_tokens += record["token_budget"]
            domain = resources[record["resource_id"]]["quota_domain"]
            cost = quota_reserved.setdefault(domain, {"requests": 0, "tokens": 0})
            cost["requests"] += record["request_budget"]
            cost["tokens"] += record["token_budget"]
            if record.get("state") in ("running", "dispatched"):
                resource_id = record["resource_id"]
                active[resource_id] = active.get(resource_id, 0) + 1
        ready: list[str] = []
        waiting: dict[str, str] = {}
        spent_requests, spent_tokens = reserved_requests, reserved_tokens
        for aid in manifest["integration_order"]:
            record = manifest["assignments"][aid]
            if record.get("state") not in ("prepared", "recovered", "failed", "cancelled"):
                continue
            dependencies = record["dependencies"]
            if any(states.get(dep) != "succeeded" for dep in dependencies):
                waiting[aid] = "dependency-pending"
                continue
            resource = resources[record["resource_id"]]
            if not resource["qualified"]:
                waiting[aid] = "resource-unqualified"
                continue
            if active.get(resource["id"], 0) >= resource["max_concurrency"]:
                waiting[aid] = "resource-concurrency-limit"
                continue
            quota = next(item for item in manifest["quota_domains"] if item["id"] == resource["quota_domain"])
            if quota["allowance_state"] == "unknown" and not record["allow_unknown_allowance"]:
                waiting[aid] = "allowance-unknown-needs-explicit-approval"
                continue
            if (spent_requests + record["request_budget"] > manifest["request_budget"]
                    or spent_tokens + record["token_budget"] > manifest["token_budget"]):
                waiting[aid] = "objective-budget-exhausted"
                continue
            domain_cost = quota_reserved.get(quota["id"], {"requests": 0, "tokens": 0})
            if quota["request_limit"] is not None and domain_cost["requests"] + record["request_budget"] > quota["request_limit"]:
                waiting[aid] = "shared-quota-request-limit"
                continue
            if quota["token_limit"] is not None and domain_cost["tokens"] + record["token_budget"] > quota["token_limit"]:
                waiting[aid] = "shared-quota-token-limit"
                continue
            if len(ready) >= manifest["max_concurrency"]:
                waiting[aid] = "objective-concurrency-limit"
                continue
            ready.append(aid)
            spent_requests += record["request_budget"]
            spent_tokens += record["token_budget"]
            domain_cost["requests"] += record["request_budget"]
            domain_cost["tokens"] += record["token_budget"]
            quota_reserved[quota["id"]] = domain_cost
            active[resource["id"]] = active.get(resource["id"], 0) + 1
        batch = {"ready": ready, "waiting": waiting}
    state_values = set(statuses.values())
    if state_values and state_values == {"integrated"}:
        objective_state = "integrated"
    elif state_values and state_values.issubset({"validated", "integrated"}):
        objective_state = "validated"
    elif "failed" in state_values or "cancelled" in state_values:
        objective_state = "partial-failure"
    elif state_values & {"dispatched", "running"}:
        objective_state = "running"
    elif state_values & {"prepared", "recovered"}:
        objective_state = "ready-or-review"
    else:
        objective_state = "preparing"
    return {"objective_id": manifest["objective_id"], "objective_state": objective_state,
            "assignments": statuses,
            "ready_for_dispatch": batch["ready"], "waiting": batch["waiting"]}


def record_progress(manifest_path: Path, assignment_id: str, new_state: str, *, evidence: str = "operator-update") -> dict[str, Any]:
    manifest = read_objective_manifest(manifest_path)
    if new_state not in OBJECTIVE_STATES:
        raise ObjectiveError("Unsupported objective assignment state")
    record = manifest["assignments"].get(assignment_id)
    if not isinstance(record, dict):
        raise ObjectiveError("Unknown assignment ID in objective manifest")
    current = record.get("state")
    if new_state != current and new_state not in STATE_TRANSITIONS.get(current, set()):
        raise ObjectiveError(f"Invalid assignment state transition: {current} to {new_state}")
    record["state"] = new_state
    if new_state == "dispatched":
        record["execution_id"] = str(uuid.uuid4())
    record["history"].append({"state": new_state, "at": datetime.now(timezone.utc).isoformat(),
                              "evidence": _text(evidence, "progress evidence", limit=300),
                              **({"execution_id": record["execution_id"]} if new_state == "dispatched" else {})})
    _atomic_private_json(Path(manifest_path), manifest, replace=True)
    return progress_report(manifest_path)


def execute_ready_assignments(objective: DevelopmentObjective, manifest_path: Path,
                              runners: Mapping[str, Any]) -> dict[str, Any]:
    """Serialize objective dispatch and execute a deterministic eligible mock/native wave."""
    root = Path(manifest_path).absolute().parent
    lock_path = root / ".objective-dispatch.lock"
    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ObjectiveError("Objective dispatch lock must be owner-only")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ObjectiveError("Another objective dispatcher holds the workspace lease") from exc
        return _execute_ready_assignments_locked(objective, manifest_path, runners)
    finally:
        os.close(descriptor)


def _execute_ready_assignments_locked(objective: DevelopmentObjective, manifest_path: Path,
                                      runners: Mapping[str, Any]) -> dict[str, Any]:
    """Run one admitted wave through injected, already-qualified worker adapters.

    This is deliberately an adapter boundary, not a process sandbox. The runner
    must enforce its own native deadline/cancellation and pass only the supplied
    assignment workspace to its worker. A result is recovered immediately, but
    remains unvalidated until an independent validator records that decision.
    """
    manifest = read_objective_manifest(manifest_path)
    if (manifest.get("objective_id") != objective.objective_id
            or manifest.get("baseline_revision") != objective.baseline_revision):
        raise ObjectiveError("Objective manifest does not match the exact plan identity and baseline")
    for assignment in objective.assignments:
        record = manifest["assignments"].get(assignment.assignment_id, {})
        if record.get("resource_id") not in runners:
            continue
        workspace = Path(record.get("workspace", ""))
        root = Path(manifest_path).absolute().parent
        if (workspace.is_symlink() or not workspace.is_dir() or workspace.parent != root
                or _git(workspace, "remote").stdout.strip()):
            raise ObjectiveError(f"Assignment {assignment.assignment_id} workspace is not an isolated no-remote checkout")
    statuses = {aid: record.get("state", "pending") for aid, record in manifest["assignments"].items()}
    states = {aid: ("succeeded" if value in ("validated", "integrated") else "pending")
              for aid, value in statuses.items()}
    by_id = {item.assignment_id: item for item in objective.assignments}
    resources = {item.resource_id: item for item in objective.resources}
    quotas = {item.domain_id: item for item in objective.quota_domains}
    reserved_requests = reserved_tokens = 0
    quota_reserved: dict[str, dict[str, int]] = {}
    active: dict[str, int] = {}
    for aid, record in manifest["assignments"].items():
        item = by_id.get(aid)
        if item is None or not any(event.get("state") == "dispatched" for event in record.get("history", [])):
            continue
        reserved_requests += item.request_budget
        reserved_tokens += item.token_budget
        domain = resources[item.resource_id].quota_domain
        domain_cost = quota_reserved.setdefault(domain, {"requests": 0, "tokens": 0})
        domain_cost["requests"] += item.request_budget
        domain_cost["tokens"] += item.token_budget
        if record.get("state") in ("running", "dispatched"):
            active[item.resource_id] = active.get(item.resource_id, 0) + 1
    batch = plan_ready_batch(objective, states, active=active,
                             reserved_requests=reserved_requests, reserved_tokens=reserved_tokens,
                             quota_reserved=quota_reserved)
    ready = [aid for aid in batch["ready"] if statuses.get(aid) in ("prepared", "recovered", "failed", "cancelled", "dispatched", "running")
             and assignments_have_runner(objective, aid, runners)]
    for aid in batch["ready"]:
        if aid not in ready:
            batch["waiting"][aid] = "no-qualified-runner-adapter"
    if not ready:
        return {"dispatched": [], "waiting": batch["waiting"], "results": {}}

    assignments = {item.assignment_id: item for item in objective.assignments}
    resources = {item.resource_id: item for item in objective.resources}
    root = Path(manifest_path).absolute().parent
    cancelled = threading.Event()
    deadline = time.monotonic() + objective.deadline_seconds

    def invoke(assignment_id: str) -> tuple[str, Any, Path]:
        item = assignments[assignment_id]
        resource = resources[item.resource_id]
        workspace = Path(manifest["assignments"][assignment_id]["workspace"])
        evidence_dir = root / "evidence" / assignment_id
        evidence_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = evidence_dir.stat()
        if evidence_dir.is_symlink() or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ObjectiveError("Assignment evidence directory must be owned and private")
        runner = runners[resource.resource_id]
        return assignment_id, runner(resource, item, workspace, evidence_dir, cancelled, deadline), workspace

    for aid in ready:
        prior = statuses[aid]
        if prior in ("prepared", "recovered", "failed", "cancelled"):
            record_progress(manifest_path, aid, "dispatched", evidence="explicit-objective-dispatch")
        if prior != "running":
            record_progress(manifest_path, aid, "running", evidence="objective-scheduler")
    results: dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=min(objective.max_concurrency, len(ready)),
                            thread_name_prefix="rootedops-objective") as pool:
        future_map = {pool.submit(invoke, aid): aid for aid in ready}
        done, pending = wait(future_map, timeout=max(0, deadline - time.monotonic()))
        if pending:
            cancelled.set()
            for future in pending:
                future.cancel()
            # Adapters own hard process deadlines. Wait for their cancellation
            # receipts before returning so workspaces are not orphaned mid-write.
            done_after_cancel, still_running = wait(pending, timeout=MAX_TIMEOUT_SECONDS)
            done |= done_after_cancel
            pending = still_running
        for future in done:
            aid = future_map[future]
            try:
                _, outcome, _workspace = future.result()
                if not isinstance(outcome, Mapping) or outcome.get("status") != "completed":
                    raise ObjectiveError("Worker returned no completed result")
                receipt_ref = outcome.get("receipt_ref", "worker-completed")
                receipt_ref = _text(receipt_ref, "worker receipt reference", limit=200)
                recovered = recover_assignment(objective, manifest_path, aid)
                results[aid] = {"state": "recovered", "receipt_ref": receipt_ref,
                                "patch_sha256": recovered["patch_sha256"],
                                "changed_files": recovered["changed_files"]}
            except Exception as exc:
                latest = read_objective_manifest(manifest_path)["assignments"][aid].get("state")
                if latest == "running":
                    record_progress(manifest_path, aid, "failed", evidence=f"worker-failed:{type(exc).__name__}")
                results[aid] = {"state": "failed", "reason": type(exc).__name__}
        if pending:
            for future in pending:
                aid = future_map[future]
                if read_objective_manifest(manifest_path)["assignments"][aid].get("state") == "running":
                    record_progress(manifest_path, aid, "cancelled", evidence="objective-deadline")
                results[aid] = {"state": "cancelled", "reason": "objective-deadline"}
    return {"dispatched": ready, "waiting": batch["waiting"], "results": results}


def assignments_have_runner(objective: DevelopmentObjective, assignment_id: str,
                            runners: Mapping[str, Any]) -> bool:
    item = next(value for value in objective.assignments if value.assignment_id == assignment_id)
    return callable(runners.get(item.resource_id))


def _baseline_workspace(objective: DevelopmentObjective, item: Assignment, destination: Path) -> ScopedWorkspace:
    return create_scoped_workspace(objective.repository, objective.baseline_revision,
                                   item.read_scopes, item.write_scopes, destination)


def recover_assignment(objective: DevelopmentObjective, manifest_path: Path, assignment_id: str) -> dict[str, Any]:
    manifest = read_objective_manifest(manifest_path)
    if manifest.get("objective_id") != objective.objective_id or manifest.get("baseline_revision") != objective.baseline_revision:
        raise ObjectiveError("Objective manifest does not match the exact plan identity and baseline")
    item = next((value for value in objective.assignments if value.assignment_id == assignment_id), None)
    record = manifest["assignments"].get(assignment_id)
    if item is None or not isinstance(record, dict) or record.get("state") not in ("prepared", "running", "failed", "cancelled", "recovered"):
        raise ObjectiveError("Assignment is not recoverable from its current manifest state")
    workspace_path = Path(record.get("workspace", ""))
    root = Path(manifest_path).absolute().parent
    if workspace_path.is_symlink() or not workspace_path.is_dir() or workspace_path.parent != root:
        raise ObjectiveError("Assignment workspace is missing, redirected, or outside its private objective root")
    if _git(workspace_path, "remote").stdout.strip():
        raise ObjectiveError("Assignment workspace has a remote; refusing result recovery")
    if _git(workspace_path, "rev-parse", "HEAD").stdout.decode().strip() != record.get("workspace_baseline"):
        raise ObjectiveError("Assignment baseline commit changed; preserve evidence and review the repository manually")
    with tempfile.TemporaryDirectory(prefix=".objective-baseline-", dir=root) as temp:
        baseline = _baseline_workspace(objective, item, Path(temp) / "source")
        inspection = ScopedWorkspace(workspace_path, objective.baseline_revision,
                                     baseline.files, baseline.modes, baseline.digest)
        changes = changed_files(inspection, item.write_scopes)
        if not changes:
            raise ObjectiveError("Assignment workspace contains no changed files to recover")
        patch = create_text_patch(inspection, changes)
    if not patch:
        raise ObjectiveError("Assignment changes produced no reviewable text patch")
    recovered_dir = root / "recovered"
    recovered_dir.mkdir(mode=0o700, exist_ok=True)
    patch_path = recovered_dir / f"{assignment_id}-{uuid.uuid4().hex[:12]}.patch"
    patch_data = patch.encode("utf-8")
    _write_private_bytes(patch_path, patch_data)
    result = {"patch_path": str(patch_path), "patch_sha256": hashlib.sha256(patch_data).hexdigest(),
              "changed_files": [{"path": path, "change": "deleted" if content is None else
                                 "added" if path not in baseline.files else "modified",
                                 "sha256": hashlib.sha256(content).hexdigest() if content is not None else None,
                                 "size": len(content) if content is not None else 0}
                                for path, content in sorted(changes.items())]}
    record.setdefault("result_history", []).append(result)
    record.update(state="recovered", result=result)
    record["history"].append({"state": "recovered", "at": datetime.now(timezone.utc).isoformat(),
                              "evidence": result["patch_sha256"]})
    _atomic_private_json(Path(manifest_path), manifest, replace=True)
    return result


def _write_private_bytes(path: Path, data: bytes) -> None:
    parent = path.parent
    if parent.is_symlink() or not parent.is_dir():
        raise ObjectiveError("Private artifact directory must already exist")
    info = parent.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ObjectiveError("Private artifact directory must be owned and private")
    if path.is_symlink() or path.exists():
        raise ObjectiveError("Private artifact path already exists or is a symlink")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def integrate_reviewed_patch(objective: DevelopmentObjective, manifest_path: Path, assignment_id: str,
                             target_repository: Path, reviewed_sha256: str, *, authorize: bool = False) -> dict[str, Any]:
    if not authorize:
        raise ObjectiveError("Integration requires the explicit --authorize-integration operation")
    manifest = read_objective_manifest(manifest_path)
    if manifest.get("objective_id") != objective.objective_id or manifest.get("baseline_revision") != objective.baseline_revision:
        raise ObjectiveError("Objective manifest does not match the exact plan identity and baseline")
    item = next((value for value in objective.assignments if value.assignment_id == assignment_id), None)
    record = manifest["assignments"].get(assignment_id)
    if item is None or not isinstance(record, dict) or record.get("state") != "validated":
        raise ObjectiveError("Only independently validated assignment results may be integrated")
    result = record.get("result") or {}
    patch_path = Path(result.get("patch_path", ""))
    if patch_path.is_symlink() or not patch_path.is_file():
        raise ObjectiveError("Reviewed patch is missing or unsafe")
    patch_data = patch_path.read_bytes()
    patch_sha = hashlib.sha256(patch_data).hexdigest()
    if not SHA256_RE.fullmatch(reviewed_sha256) or patch_sha != reviewed_sha256 or result.get("patch_sha256") != patch_sha:
        raise ObjectiveError("Reviewed patch SHA-256 does not match the recovered artifact")
    patch_text = patch_data.decode("utf-8", errors="strict")
    paths = []
    for line in patch_text.splitlines():
        if line.startswith("+++ b/"):
            paths.append(line[6:].split("\t", 1)[0])
        elif line.startswith("--- a/") and not any(candidate == line[6:].split("\t", 1)[0] for candidate in paths):
            old = line[6:].split("\t", 1)[0]
            if f"+++ /dev/null" in patch_text:
                paths.append(old)
    if not paths or any(not _scope_matches(validate_scope(path), item.write_scopes) for path in paths):
        raise ObjectiveError("Reviewed patch contains a path outside the assignment write scopes")
    target = Path(target_repository).expanduser().resolve()
    if target == objective.repository.resolve() or not target.is_dir():
        raise ObjectiveError("Integration target must be a separate development Git checkout")
    if _git(target, "rev-parse", "--show-toplevel").stdout.decode().strip() != str(target):
        raise ObjectiveError("Integration target must be the root of its Git checkout")
    branch = _git(target, "branch", "--show-current").stdout.decode().strip()
    if branch in ("main", "master"):
        raise ObjectiveError("Integration into a primary branch is prohibited")
    if _git(target, "rev-parse", "HEAD").stdout.decode().strip() != objective.baseline_revision:
        raise ObjectiveError("Integration target must be at the exact immutable objective baseline")
    if _git(target, "remote").stdout.strip():
        raise ObjectiveError("Integration target must have no Git remotes")
    integration = manifest.get("integration")
    if integration is None:
        if _git(target, "status", "--porcelain=v1", "--untracked-files=all").stdout.strip():
            raise ObjectiveError("Integration target must be clean before the first reviewed patch")
        integration = {"target_repository": str(target), "target_branch": branch,
                       "baseline_revision": objective.baseline_revision, "applied": []}
    elif (integration.get("target_repository") != str(target) or integration.get("target_branch") != branch
          or integration.get("baseline_revision") != objective.baseline_revision):
        raise ObjectiveError("Objective integration is pinned to a different target or baseline")
    if _git(target, "diff", "--binary").stdout.strip() or _git(target, "ls-files", "--others", "--exclude-standard").stdout.strip():
        raise ObjectiveError("Integration target has unstaged or untracked changes")
    # Rebuild the expected staged integration from the immutable baseline and
    # all previously recorded reviewed patches before accepting a new patch.
    with tempfile.TemporaryDirectory(prefix=".objective-integration-", dir=Path(manifest_path).absolute().parent) as temp:
        expected_repo = Path(temp) / "integration"
        clone = subprocess.run(["git", "clone", "--quiet", "--no-hardlinks", str(objective.repository), str(expected_repo)],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)
        if clone.returncode:
            raise ObjectiveError("Could not reconstruct integration verification checkout")
        _git(expected_repo, "remote", "remove", "origin")
        _git(expected_repo, "checkout", "--quiet", "--detach", objective.baseline_revision)
        for previous in integration["applied"]:
            previous_path = Path(previous["patch_path"])
            previous_data = previous_path.read_bytes()
            if hashlib.sha256(previous_data).hexdigest() != previous["patch_sha256"]:
                raise ObjectiveError("Previously integrated patch evidence changed")
            applied = subprocess.run(["git", "-C", str(expected_repo), "apply", "--index", "--whitespace=error", str(previous_path)],
                                     stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)
            if applied.returncode:
                raise ObjectiveError("Previously integrated patches no longer replay cleanly")
        expected = _git(expected_repo, "diff", "--cached", "--binary", "HEAD").stdout
        actual = _git(target, "diff", "--cached", "--binary", "HEAD").stdout
        if expected != actual:
            raise ObjectiveError("Integration index differs from the recorded reviewed patch set")
    check = subprocess.run(["git", "-C", str(target), "apply", "--index", "--check", "--whitespace=error", str(patch_path)],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)
    if check.returncode:
        raise ObjectiveError("Reviewed patch does not apply cleanly to the exact baseline")
    apply = subprocess.run(["git", "-C", str(target), "apply", "--index", "--whitespace=error", str(patch_path)],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)
    if apply.returncode:
        raise ObjectiveError("Reviewed patch application failed")
    integration["applied"].append({"assignment_id": assignment_id, "patch_path": str(patch_path),
                                  "patch_sha256": patch_sha})
    manifest["integration"] = integration
    record.update(state="integrated", result={**result, "target_repository": str(target), "target_branch": branch})
    record["history"].append({"state": "integrated", "at": datetime.now(timezone.utc).isoformat(),
                              "evidence": patch_sha})
    _atomic_private_json(Path(manifest_path), manifest, replace=True)
    return {"integrated": True, "target_repository": str(target), "target_branch": branch,
            "patch_sha256": patch_sha, "changed_files": paths}


def plan_from_file(path: Path, *, verify_git: bool = True) -> DevelopmentObjective:
    path = Path(path).expanduser()
    if path.is_symlink() or not path.is_file():
        raise ObjectiveError("Objective plan must be a regular non-symlink file")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ObjectiveError("Could not read objective plan JSON") from exc
    objective = DevelopmentObjective.from_dict(raw)
    validate_objective(objective, verify_git=verify_git)
    return objective


def schedule_preview(objective: DevelopmentObjective) -> list[list[str]]:
    """Return deterministic scheduling waves; does not invoke workers or reserve live quota."""
    states = {item.assignment_id: "pending" for item in objective.assignments}
    waves: list[list[str]] = []
    while any(value == "pending" for value in states.values()):
        batch = plan_ready_batch(objective, states)
        ready = batch["ready"]
        if not ready:
            raise ObjectiveError("No schedulable assignments remain; check dependencies, eligibility, allowance, and resource limits")
        waves.append(ready)
        for assignment_id in ready:
            states[assignment_id] = "succeeded"  # Preview assumes success; execution must validate actual results.
    return waves

