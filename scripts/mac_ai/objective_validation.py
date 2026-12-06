"""Parent-controlled, bounded validation loops for development objectives.

Workers only edit their already-scoped assignment checkout. Validation commands
are selected by stable IDs in the objective and resolved from an operator-owned
allowlist; they are launched as argv (never through a shell) by the coordinator.
"""
from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path, PurePosixPath
import hashlib
import stat
import re
import signal
import subprocess
import time
import threading
from typing import Any, Callable, Mapping, Sequence

from .objectives import Assignment, DevelopmentObjective, ObjectiveError, execute_ready_assignments, record_progress

MAX_ITERATIONS = 5
MAX_COMMAND_SECONDS = 600
MAX_RESULT_BYTES = 128 * 1024
_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$")
_SECRET = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+|((?:token|password|secret|api[_-]?key)\s*[:=]\s*)[^\s,;]+")
MAX_CHECKPOINT_BYTES = 64 * 1024 * 1024
MAX_CHECKPOINT_FILES = 2000


def build_provider_runners(objective: DevelopmentObjective, registry: Any, *, context_budget: int = 16384,
                           timeout_seconds: int = 900) -> dict[str, Callable[..., Mapping[str, Any]]]:
    """Bind only explicitly declared, implemented provider/model pairs to the objective.

    This adapter path uses the established provider registry and existing
    parent-held credential handling. Provider/model selection is exact; it does
    not perform automatic fallback or dispatch text-only resources as editors.
    """
    from .eligibility import evaluate_profile_eligibility
    from .schema import ModelSpec, OperationalAuthorization, TaskSpec
    import uuid

    if not 1024 <= context_budget <= 2_000_000 or not 1 <= timeout_seconds <= MAX_COMMAND_SECONDS:
        raise ObjectiveError("Invalid provider runner context or timeout bound")
    runners = {}
    for resource in objective.resources:
        if not resource.qualified:
            continue
        try:
            adapter = registry.get(resource.inference_provider)
        except Exception:
            continue
        capability = adapter.capability
        if (capability.implementation_status != "implemented"
                or capability.provider_id != resource.inference_provider):
            continue

        def invoke(_resource, assignment: Assignment, workspace: Path, _evidence: Path, cancelled, deadline,
                   *, _adapter=adapter, _cap=capability, _resource_spec=resource):
            if cancelled.is_set() or time.monotonic() >= deadline:
                return {"status": "deadline", "receipt_ref": "objective-deadline"}
            if assignment.resource_id != _resource_spec.resource_id or not _resource_spec.model:
                raise ObjectiveError("Assignment/resource binding or explicit model is missing")
            if not set(assignment.capabilities).issubset(set(_resource_spec.capabilities)):
                return {"status": "failed", "receipt_ref": "resource-capability-mismatch"}
            eligibility = evaluate_profile_eligibility(
                _resource_spec.auth_profile, assignment.beneficiary,
                organization_restricted=_cap.organization_restricted,
                policy_scope=_cap.policy_scope, repository_name=workspace.name)
            if not eligibility.eligible:
                return {"status": "failed", "receipt_ref": "beneficiary-ineligible"}
            needs_tools = bool(set(assignment.capabilities) & {"shell", "scoped-edit"})
            if needs_tools and not (set(_resource_spec.capabilities) & {"shell", "scoped-edit"}):
                return {"status": "failed", "receipt_ref": "resource-not-qualified-for-tools"}
            if _cap.provider_id == "google-antigravity" and needs_tools:
                return {"status": "failed", "receipt_ref": "supervised-acp-required-use-interactive-provider-run"}
            mode = "workspace-write" if "scoped-edit" in assignment.capabilities else "read-only"
            authorization = OperationalAuthorization(mode=mode, allow_network=False,
                                                       allow_tools=needs_tools, allow_production=False)
            scopes = tuple(dict.fromkeys((*assignment.read_scopes, *assignment.write_scopes)))
            budget = assignment.token_budget
            if budget < 1024:
                raise ObjectiveError("Assignment token_budget must be at least 1024 for provider dispatch")
            task = TaskSpec(
                task_id=str(uuid.uuid4()), provider_id=_cap.provider_id,
                model=ModelSpec(name=_resource_spec.model, context_budget=context_budget),
                beneficiary=assignment.beneficiary, repository=str(workspace),
                prompt=assignment.prompt, execution_location=_resource_spec.execution_location,
                timeout_seconds=min(timeout_seconds, max(1, int(deadline - time.monotonic()) - 10)),
                authorization=authorization, scopes=scopes,
                approve_disclosure=objective.disclosure_authorized,
                allow_unknown_allowance=assignment.allow_unknown_allowance,
                auth_profile=_resource_spec.auth_profile, max_requests=assignment.request_budget,
                max_tokens=min(2_000_000, budget))
            outcome = _adapter.execute(task, authorization, eligibility)
            receipt = outcome.receipt
            tool_status = receipt.tool_status or {}
            if (outcome.exit_code != 0 or receipt.lifecycle_state in ("failed", "denied", "cancelled")
                    or tool_status.get("denied_actions", 0)):
                return {"status": "failed", "receipt_ref": f"{receipt.run_id}:{receipt.error_code or receipt.lifecycle_state}"}
            return {"status": "completed", "receipt_ref": receipt.run_id}

        runners[resource.resource_id] = invoke
    return runners


def _capture_workspace_snapshot(workspace: Path, destination: Path) -> Path:
    """Copy a bounded no-Git assignment workspace into parent-only evidence."""
    workspace = workspace.resolve(strict=True)
    destination = destination.absolute()
    if destination.exists() or destination.is_symlink() or not workspace.is_dir():
        raise ObjectiveError("Iteration checkpoint destination must be new")
    destination.mkdir(mode=0o700)
    records = []
    total = 0
    for path in sorted(workspace.rglob("*")):
        if path.is_symlink():
            raise ObjectiveError("Iteration checkpoint refuses symlinks")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ObjectiveError("Iteration checkpoint refuses special files")
        relative = path.relative_to(workspace).as_posix()
        if relative.startswith("../") or relative.startswith("/"):
            raise ObjectiveError("Iteration checkpoint path escaped workspace")
        info = path.stat()
        total += info.st_size
        if len(records) >= MAX_CHECKPOINT_FILES or total > MAX_CHECKPOINT_BYTES:
            raise ObjectiveError("Iteration checkpoint exceeds bounded workspace limits")
        data = path.read_bytes()
        target = destination.joinpath(*PurePosixPath(relative).parts)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o700 if info.st_mode & stat.S_IXUSR else 0o600)
        records.append({"path": relative, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    manifest = {"schema_version": 1, "files": records, "total_bytes": total}
    path = destination / "snapshot.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    path.chmod(0o600)
    return path


def validate_command_registry(registry: Mapping[str, Sequence[str]]) -> None:
    if not isinstance(registry, Mapping) or not registry:
        raise ObjectiveError("Validation command allowlist must be a non-empty object")
    for command_id, argv in registry.items():
        if not isinstance(command_id, str) or not _ID.fullmatch(command_id):
            raise ObjectiveError("Invalid validation command ID")
        if (not isinstance(argv, (list, tuple)) or not argv or len(argv) > 64
                or any(not isinstance(arg, str) or not arg or "\x00" in arg or len(arg) > 2048 for arg in argv)):
            raise ObjectiveError(f"Invalid argv for approved validation command {command_id}")
        if any(arg not in ("{workspace}", "{evidence}") and ("{" in arg or "}" in arg) for arg in argv):
            raise ObjectiveError(f"Unsupported placeholder in approved validation command {command_id}")


def run_approved_command(command_id: str, registry: Mapping[str, Sequence[str]], *, workspace: Path,
                         evidence: Path, deadline: float, timeout_seconds: int = MAX_COMMAND_SECONDS) -> dict[str, Any]:
    """Execute exactly one preapproved argv in the assignment checkout."""
    validate_command_registry(registry)
    if command_id not in registry:
        raise ObjectiveError(f"Validation command is not approved: {command_id}")
    if not 1 <= timeout_seconds <= MAX_COMMAND_SECONDS:
        raise ObjectiveError("Validation command timeout exceeds the bounded policy")
    workspace = workspace.resolve(strict=True)
    evidence = evidence.resolve(strict=True)
    if not workspace.is_dir() or not evidence.is_dir() or workspace == evidence:
        raise ObjectiveError("Validation requires separate existing workspace and evidence directories")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {"command_id": command_id, "status": "timeout", "returncode": None, "output": "objective deadline expired"}
    argv = [arg.replace("{workspace}", str(workspace)).replace("{evidence}", str(evidence))
            for arg in registry[command_id]]
    # A fixed, minimal environment prevents credentials and ambient shell state
    # from crossing the validation boundary.
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(evidence), "LANG": "C.UTF-8"}
    started = time.monotonic()
    try:
        process = subprocess.Popen(argv, cwd=workspace, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        captured = bytearray()
        output_limit = threading.Event()

        def drain_output():
            assert process.stdout is not None
            try:
                while True:
                    chunk = process.stdout.read(8192)
                    if not chunk:
                        return
                    room = MAX_RESULT_BYTES + 1 - len(captured)
                    if room > 0:
                        captured.extend(chunk[:room])
                    if len(chunk) > room and not output_limit.is_set():
                        output_limit.set()
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except (ProcessLookupError, PermissionError):
                            pass
            finally:
                process.stdout.close()

        drain = threading.Thread(target=drain_output, name="objective-validation-output", daemon=True)
        drain.start()
        try:
            process.wait(timeout=min(timeout_seconds, remaining))
            drain.join(timeout=2)
            raw = bytes(captured[:MAX_RESULT_BYTES])
            status = ("output-limit" if output_limit.is_set() else
                      "passed" if process.returncode == 0 else "failed")
            returncode = process.returncode
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                process.kill()
            process.wait(timeout=2)
            drain.join(timeout=2)
            raw = bytes(captured[:MAX_RESULT_BYTES])
            status, returncode = "timeout", None
    except OSError as exc:
        raw, status, returncode = str(exc).encode("utf-8", "replace"), "launch-failed", None
    output = _SECRET.sub(r"\1[redacted]\2[redacted]", raw.decode("utf-8", "replace"))
    if len(raw) >= MAX_RESULT_BYTES:
        output = output[:MAX_RESULT_BYTES] + "\n[output truncated]"
    return {"command_id": command_id, "status": status, "returncode": returncode,
            "duration_seconds": round(time.monotonic() - started, 3), "output": output}


def run_iterative_objective(objective: DevelopmentObjective, manifest_path: Path,
                            workers: Mapping[str, Callable[..., Mapping[str, Any]]],
                            command_registry: Mapping[str, Sequence[str]], *,
                            max_iterations: int = 3, command_timeout_seconds: int = MAX_COMMAND_SECONDS) -> dict[str, Any]:
    """Run one scheduled wave; iterate failed validation with retained evidence.

    `workers` is the already-qualified native adapter mapping used by the
    deterministic objective scheduler. Each call is one bounded worker attempt.
    Validation is always executed by this parent process after the worker exits.
    """
    validate_command_registry(command_registry)
    if not 1 <= max_iterations <= MAX_ITERATIONS:
        raise ObjectiveError(f"max_iterations must be 1..{MAX_ITERATIONS}")
    root = Path(manifest_path).absolute().parent
    evidence_root = root / "evidence"
    evidence_root.mkdir(mode=0o700, exist_ok=True)
    parent_validation_root = root / ".parent-validation"
    parent_validation_root.mkdir(mode=0o700, exist_ok=True)
    deadline = time.monotonic() + objective.deadline_seconds
    reports: dict[str, list[dict[str, Any]]] = {}
    validations: dict[str, list[dict[str, Any]]] = {}
    assignments = {item.assignment_id: item for item in objective.assignments}

    def loop(resource, item: Assignment, workspace: Path, evidence: Path, cancelled, scheduler_deadline):
        if not item.validation:
            raise ObjectiveError(f"Assignment {item.assignment_id} has no independent validation commands")
        reports[item.assignment_id] = []
        validations[item.assignment_id] = []
        validation_evidence = parent_validation_root / item.assignment_id
        validation_evidence.mkdir(mode=0o700, exist_ok=True)
        info = validation_evidence.stat()
        if validation_evidence.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ObjectiveError("Parent validation evidence must be owner-only and inaccessible to workers")
        prior = ""
        for iteration in range(1, max_iterations + 1):
            if cancelled.is_set() or time.monotonic() >= min(deadline, scheduler_deadline):
                return {"status": "deadline", "receipt_ref": f"iteration:{iteration-1}"}
            augmented = item
            if prior:
                augmented = replace(item, prompt=(item.prompt + "\n\nParent validation findings from the preceding bounded iteration:\n" + prior)[:20000])
            outcome = workers[resource.resource_id](resource, augmented, workspace, evidence, cancelled,
                                                    min(deadline, scheduler_deadline))
            if not isinstance(outcome, Mapping) or outcome.get("status") != "completed":
                return {"status": "failed", "receipt_ref": str(outcome.get("receipt_ref", "worker-incomplete"))[:200]}
            checkpoint_parent = validation_evidence / "checkpoints"
            checkpoint_parent.mkdir(mode=0o700, exist_ok=True)
            _capture_workspace_snapshot(workspace, checkpoint_parent / f"iteration-{iteration:02d}")
            results = [run_approved_command(command_id, command_registry, workspace=workspace,
                                             evidence=validation_evidence, deadline=min(deadline, scheduler_deadline),
                                             timeout_seconds=command_timeout_seconds)
                       for command_id in item.validation]
            validations[item.assignment_id].append({"iteration": iteration, "commands": results})
            report_path = validation_evidence / f"validation-iteration-{iteration:02d}.json"
            report_path.write_text(json.dumps(validations[item.assignment_id][-1], indent=2) + "\n")
            os.chmod(report_path, 0o600)
            if all(result["status"] == "passed" for result in results):
                return {"status": "completed", "receipt_ref": str(outcome.get("receipt_ref", f"iteration:{iteration}"))[:200],
                        "validation_iterations": iteration}
            prior = "\n".join(f"{v['command_id']} {v['status']}: {v['output']}" for v in results)
        return {"status": "validation-failed", "receipt_ref": f"validation-exhausted:{max_iterations}"}

    runners = {resource_id: (lambda resource, item, workspace, evidence, cancelled, end, _id=resource_id:
                             loop(resource, item, workspace, evidence, cancelled, end))
               for resource_id in workers}
    scheduled = execute_ready_assignments(objective, manifest_path, runners)
    completed = []
    for assignment_id, result in scheduled["results"].items():
        if result.get("state") == "recovered" and validations.get(assignment_id) and all(
                item["status"] == "passed" for item in validations[assignment_id][-1]["commands"]):
            record_progress(manifest_path, assignment_id, "validated", evidence="parent-validation-pass")
            completed.append(assignment_id)
    return {**scheduled, "validated": completed, "validation": validations}
