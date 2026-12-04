"""Continuation records preserving work, Git revisions, worktree, and validations."""

from dataclasses import asdict, dataclass, field
from pathlib import Path
import subprocess
from typing import Any, Optional

from .lifecycle import TaskLifecycleState, parse_lifecycle_state
from .schema import CONTINUATION_SCHEMA_VERSION, ContractError, utc_now_iso


@dataclass(frozen=True)
class ValidationOutcome:
    """Summary of a validation check recorded in a continuation record."""

    check: str
    status: str
    summary: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.check, str) or not self.check.strip():
            raise ContractError("ValidationOutcome.check must be nonempty")
        if self.status not in ("passed", "failed", "skipped"):
            raise ContractError("ValidationOutcome.status must be passed, failed, or skipped")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ValidationOutcome":
        return cls(
            check=data.get("check", ""),
            status=data.get("status", ""),
            summary=data.get("summary"),
        )


@dataclass
class ContinuationRecord:
    """Versioned continuation record for interrupted or resumable tasks."""

    continuation_id: str
    task_id: str
    source_run_id: str
    lifecycle_state: str
    provider_id: str
    execution_agent: str
    model: str
    beneficiary: str
    git_revision: Optional[str] = None
    git_branch: Optional[str] = None
    worktree_path: Optional[str] = None
    worktree_dirty: Optional[bool] = None
    completed_work: list[str] = field(default_factory=list)
    validation_results: list[ValidationOutcome] = field(default_factory=list)
    outstanding_requirements: list[str] = field(default_factory=list)
    backend_session_id: Optional[str] = None
    notes: Optional[str] = None
    created_at: str = field(default_factory=utc_now_iso)
    schema_version: int = CONTINUATION_SCHEMA_VERSION

    def __post_init__(self) -> None:
        validate_continuation_record(self)

    def to_dict(self) -> dict[str, Any]:
        validate_continuation_record(self)
        return {
            "schema_version": self.schema_version,
            "continuation_id": self.continuation_id,
            "task_id": self.task_id,
            "source_run_id": self.source_run_id,
            "created_at": self.created_at,
            "lifecycle_state": self.lifecycle_state,
            "provider_id": self.provider_id,
            "execution_agent": self.execution_agent,
            "model": self.model,
            "beneficiary": self.beneficiary,
            "git_revision": self.git_revision,
            "git_branch": self.git_branch,
            "worktree_path": self.worktree_path,
            "worktree_dirty": self.worktree_dirty,
            "completed_work": list(self.completed_work),
            "validation_results": [v.to_dict() for v in self.validation_results],
            "outstanding_requirements": list(self.outstanding_requirements),
            "backend_session_id": self.backend_session_id,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ContinuationRecord":
        if data.get("schema_version") != CONTINUATION_SCHEMA_VERSION:
            raise ContractError(f"Unsupported continuation schema_version: {data.get('schema_version')}")
        validations = [
            ValidationOutcome.from_dict(item)
            for item in data.get("validation_results", [])
        ]
        return cls(
            schema_version=data["schema_version"],
            continuation_id=data.get("continuation_id", ""),
            task_id=data.get("task_id", ""),
            source_run_id=data.get("source_run_id", ""),
            created_at=data.get("created_at", ""),
            lifecycle_state=data.get("lifecycle_state", ""),
            provider_id=data.get("provider_id", ""),
            execution_agent=data.get("execution_agent", ""),
            model=data.get("model", ""),
            beneficiary=data.get("beneficiary", ""),
            git_revision=data.get("git_revision"),
            git_branch=data.get("git_branch"),
            worktree_path=data.get("worktree_path"),
            worktree_dirty=data.get("worktree_dirty"),
            completed_work=list(data.get("completed_work", [])),
            validation_results=validations,
            outstanding_requirements=list(data.get("outstanding_requirements", [])),
            backend_session_id=data.get("backend_session_id"),
            notes=data.get("notes"),
        )


def validate_continuation_record(record: ContinuationRecord) -> None:
    """Validate required fields and lifecycle state on a ContinuationRecord."""
    if record.schema_version != CONTINUATION_SCHEMA_VERSION:
        raise ContractError(f"Unsupported continuation schema_version: {record.schema_version}")
    for field_name in (
        "continuation_id",
        "task_id",
        "source_run_id",
        "created_at",
        "provider_id",
        "execution_agent",
        "model",
        "beneficiary",
    ):
        value = getattr(record, field_name)
        if not isinstance(value, str) or not value.strip():
            raise ContractError(f"ContinuationRecord.{field_name} must be nonempty")
    parse_lifecycle_state(record.lifecycle_state)
    if record.lifecycle_state == TaskLifecycleState.PENDING.value:
        raise ContractError("ContinuationRecord cannot be in pending state")


def collect_git_worktree_identity(repo_path: Path) -> dict[str, Any]:
    """Read-only inspection of Git revision, branch, and worktree dirty state."""
    identity: dict[str, Any] = {
        "git_revision": None,
        "git_branch": None,
        "worktree_path": str(repo_path),
        "worktree_dirty": None,
    }
    if not (repo_path / ".git").exists():
        return identity

    def _git(*args: str) -> Optional[str]:
        try:
            proc = subprocess.run(
                ["git", "-C", str(repo_path), *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                return proc.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return None
        return None

    identity["git_revision"] = _git("rev-parse", "HEAD")
    identity["git_branch"] = _git("rev-parse", "--abbrev-ref", "HEAD")
    status_out = _git("status", "--porcelain")
    if status_out is not None:
        identity["worktree_dirty"] = bool(status_out)
    return identity
