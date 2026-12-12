"""Versioned common task, capability, and execution receipt schemas."""

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import re
from typing import Any, Optional


TASK_SCHEMA_VERSION = 1
RECEIPT_SCHEMA_VERSION = 1
CONTINUATION_SCHEMA_VERSION = 1

EXECUTION_LOCATIONS = ("local-mac", "remote-test3", "remote-linode", "cloud-hosted")
AUTHORIZATION_MODES = ("read-only", "workspace-write", "operator-approved", "denied")
ALLOWANCE_STATUSES = ("unlimited-local", "available", "exhausted", "unknown", "restricted")
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

FORBIDDEN_RECEIPT_KEYS = frozenset({
    "prompt",
    "raw_prompt",
    "output",
    "messages",
    "source_content",
    "raw_diagnostics",
    "api_key",
    "token",
    "secret",
    "password",
    "credential",
    "credentials",
})


class ContractError(ValueError):
    """Raised when a schema, eligibility, or lifecycle contract is violated."""


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class ModelSpec:
    """Model selection metadata decoupled from provider and agent."""

    name: str
    digest: Optional[str] = None
    context_budget: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ModelSpec":
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ContractError("ModelSpec.name must be a nonempty string")
        digest = data.get("digest")
        if digest is not None and (not isinstance(digest, str) or not digest.strip()):
            raise ContractError("ModelSpec.digest must be a nonempty string when set")
        context_budget = data.get("context_budget")
        if context_budget is not None and (not isinstance(context_budget, int) or context_budget < 4):
            raise ContractError("ModelSpec.context_budget must be an integer >= 4")
        return cls(name=name, digest=digest, context_budget=context_budget)


@dataclass(frozen=True)
class AuthProfile:
    """Non-secret authentication profile reference."""

    profile_id: str
    mechanism: str
    account_scope: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AuthProfile":
        profile_id = data.get("profile_id")
        mechanism = data.get("mechanism")
        if not isinstance(profile_id, str) or not profile_id.strip():
            raise ContractError("AuthProfile.profile_id must be a nonempty string")
        if not isinstance(mechanism, str) or not mechanism.strip():
            raise ContractError("AuthProfile.mechanism must be a nonempty string")
        for forbidden in ("token", "secret", "key", "password"):
            if forbidden in data:
                raise ContractError(f"AuthProfile must not contain credential field '{forbidden}'")
        return cls(
            profile_id=profile_id,
            mechanism=mechanism,
            account_scope=data.get("account_scope"),
        )


@dataclass(frozen=True)
class AllowanceState:
    """Available allowance or quota posture for a provider run."""

    status: str
    source: str
    remaining_hint: Optional[str] = None
    reset_at: Optional[str] = None
    buckets: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AllowanceState":
        status = data.get("status")
        source = data.get("source")
        if status not in ALLOWANCE_STATUSES:
            raise ContractError(f"AllowanceState.status must be one of {ALLOWANCE_STATUSES}")
        if not isinstance(source, str) or not source.strip():
            raise ContractError("AllowanceState.source must be a nonempty string")
        return cls(
            status=status,
            source=source,
            remaining_hint=data.get("remaining_hint"),
            reset_at=data.get("reset_at"),
            buckets=tuple(data.get("buckets", ())),
        )


@dataclass(frozen=True)
class OperationalAuthorization:
    """Explicit operational authorization boundaries for a task."""

    mode: str = "read-only"
    allow_network: bool = False
    allow_tools: bool = False
    allow_production: bool = False
    requires_operator_approval: bool = False

    def __post_init__(self) -> None:
        if self.mode not in AUTHORIZATION_MODES:
            raise ContractError(f"OperationalAuthorization.mode must be one of {AUTHORIZATION_MODES}")
        if self.allow_production:
            raise ContractError("Unrestricted production execution is not authorized")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OperationalAuthorization":
        return cls(
            mode=data.get("mode", "read-only"),
            allow_network=bool(data.get("allow_network", False)),
            allow_tools=bool(data.get("allow_tools", False)),
            allow_production=bool(data.get("allow_production", False)),
            requires_operator_approval=bool(data.get("requires_operator_approval", False)),
        )


@dataclass(frozen=True)
class TaskSpec:
    """Versioned provider-neutral task specification."""

    task_id: str
    provider_id: str
    model: ModelSpec
    beneficiary: str
    repository: str
    prompt: str
    execution_location: str = "local-mac"
    timeout_seconds: int = 300
    effort: Optional[str] = None
    authorization: OperationalAuthorization = field(default_factory=OperationalAuthorization)
    continuation_id: Optional[str] = None
    validation_commands: tuple[str, ...] = ()
    scopes: tuple[str, ...] = ()
    approve_disclosure: bool = False
    allow_unknown_allowance: bool = False
    auth_profile: str = "default"
    max_requests: int = 12
    max_tokens: int = 200000
    schema_version: int = TASK_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != TASK_SCHEMA_VERSION:
            raise ContractError(f"Unsupported TaskSpec schema_version: {self.schema_version}")
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ContractError("TaskSpec.task_id must be nonempty")
        if not isinstance(self.provider_id, str) or not self.provider_id.strip():
            raise ContractError("TaskSpec.provider_id must be nonempty")
        if self.execution_location not in EXECUTION_LOCATIONS:
            raise ContractError(f"TaskSpec.execution_location must be one of {EXECUTION_LOCATIONS}")
        if not isinstance(self.timeout_seconds, int) or self.timeout_seconds < 1:
            raise ContractError("TaskSpec.timeout_seconds must be positive")
        if self.validation_commands and not self.authorization.allow_tools:
            raise ContractError("Independent command validation requires --allow-tools")
        if not 1 <= self.max_requests <= 100 or not 1024 <= self.max_tokens <= 2000000:
            raise ContractError("Request/token budgets exceed permitted bounds")
        if self.effort is not None and self.effort not in EFFORT_LEVELS:
            raise ContractError(f"TaskSpec.effort must be one of {EFFORT_LEVELS}")
        if not isinstance(self.prompt, str) or not self.prompt.strip():
            raise ContractError("TaskSpec.prompt must be nonempty")

    def to_metadata_dict(self) -> dict[str, Any]:
        """Return task metadata without the prompt body."""
        return {
            "schema_version": self.schema_version,
            "task_id": self.task_id,
            "provider_id": self.provider_id,
            "model": self.model.to_dict(),
            "beneficiary": self.beneficiary,
            "repository": self.repository,
            "execution_location": self.execution_location,
            "timeout_seconds": self.timeout_seconds,
            "effort": self.effort,
            "authorization": self.authorization.to_dict(),
            "continuation_id": self.continuation_id,
            "scopes": list(self.scopes),
            "approve_disclosure": self.approve_disclosure,
            "allow_unknown_allowance": self.allow_unknown_allowance,
            "auth_profile": self.auth_profile,
            "max_requests": self.max_requests,
            "max_tokens": self.max_tokens,
        }


@dataclass
class ExecutionReceipt:
    """Versioned metadata-only execution receipt."""

    run_id: str
    task_id: str
    execution_agent: str
    inference_provider: str
    model: ModelSpec
    auth_profile: AuthProfile
    eligibility: dict[str, Any]
    execution_location: str
    allowance: AllowanceState
    authorization: OperationalAuthorization
    lifecycle_state: str
    started_at: str
    repository: Optional[str] = None
    backend_session_id: Optional[str] = None
    continuation_id: Optional[str] = None
    child_exit_code: Optional[int] = None
    exit_code: Optional[int] = None
    duration_ms: Optional[int] = None
    timeout_seconds: Optional[int] = None
    error_code: Optional[str] = None
    tool_status: Optional[dict[str, Any]] = None
    token_usage: Optional[dict[str, Any]] = None
    continuation_record: Optional[dict[str, Any]] = None
    workspace_evidence: Optional[dict[str, Any]] = None
    git_before: Optional[dict[str, Any]] = None
    git_after: Optional[dict[str, Any]] = None
    schema_version: int = RECEIPT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "execution_agent": self.execution_agent,
            "inference_provider": self.inference_provider,
            "model": self.model.to_dict(),
            "auth_profile": self.auth_profile.to_dict(),
            "eligibility": dict(self.eligibility),
            "execution_location": self.execution_location,
            "allowance": self.allowance.to_dict(),
            "authorization": self.authorization.to_dict(),
            "lifecycle_state": self.lifecycle_state,
            "started_at": self.started_at,
            "repository": self.repository,
            "backend_session_id": self.backend_session_id,
            "continuation_id": self.continuation_id,
            "child_exit_code": self.child_exit_code,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "timeout_seconds": self.timeout_seconds,
            "error_code": self.error_code,
            "tool_status": self.tool_status,
            "token_usage": self.token_usage,
            "workspace_evidence": self.workspace_evidence,
            "continuation_record": self.continuation_record,
            "git_before": self.git_before,
            "git_after": self.git_after,
        }
        validate_receipt_dict(payload)
        return payload


def validate_receipt_dict(data: dict[str, Any]) -> None:
    """Validate a receipt dictionary and reject secret or prompt leakage."""
    if data.get("schema_version") != RECEIPT_SCHEMA_VERSION:
        raise ContractError(f"Unsupported receipt schema_version: {data.get('schema_version')}")
    required = (
        "run_id",
        "task_id",
        "execution_agent",
        "inference_provider",
        "model",
        "auth_profile",
        "eligibility",
        "execution_location",
        "allowance",
        "authorization",
        "lifecycle_state",
        "started_at",
    )
    for field_name in required:
        if field_name not in data or data[field_name] in (None, ""):
            raise ContractError(f"Receipt missing required field: {field_name}")
    if data["execution_location"] not in EXECUTION_LOCATIONS:
        raise ContractError(f"Invalid execution_location: {data['execution_location']}")
    _reject_forbidden_keys(data)


def _reject_forbidden_keys(obj: Any, path: str = "") -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            lowered = str(key).lower()
            if lowered in FORBIDDEN_RECEIPT_KEYS or re.search(r"(api_key|secret|password|bearer)", lowered):
                raise ContractError(f"Forbidden field in receipt: {path}{key}")
            _reject_forbidden_keys(value, f"{path}{key}.")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _reject_forbidden_keys(item, f"{path}[{idx}].")
