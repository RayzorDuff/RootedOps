"""Task lifecycle states and transition rules."""

from enum import Enum

from .schema import ContractError


class TaskLifecycleState(str, Enum):
    """Canonical lifecycle states for mac-ai-handoff assignments."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    QUOTA_EXHAUSTED = "quota-exhausted"
    AWAITING_APPROVAL = "awaiting-approval"
    RESUMABLE = "resumable"


ALLOWED_TRANSITIONS: dict[TaskLifecycleState, frozenset[TaskLifecycleState]] = {
    TaskLifecycleState.PENDING: frozenset({
        TaskLifecycleState.RUNNING,
        TaskLifecycleState.AWAITING_APPROVAL,
        TaskLifecycleState.FAILED,
        TaskLifecycleState.QUOTA_EXHAUSTED,
    }),
    TaskLifecycleState.AWAITING_APPROVAL: frozenset({
        TaskLifecycleState.RUNNING,
        TaskLifecycleState.FAILED,
        TaskLifecycleState.INTERRUPTED,
    }),
    TaskLifecycleState.RUNNING: frozenset({
        TaskLifecycleState.COMPLETED,
        TaskLifecycleState.FAILED,
        TaskLifecycleState.INTERRUPTED,
        TaskLifecycleState.QUOTA_EXHAUSTED,
        TaskLifecycleState.AWAITING_APPROVAL,
        TaskLifecycleState.RESUMABLE,
    }),
    TaskLifecycleState.INTERRUPTED: frozenset({
        TaskLifecycleState.RESUMABLE,
        TaskLifecycleState.FAILED,
    }),
    TaskLifecycleState.QUOTA_EXHAUSTED: frozenset({
        TaskLifecycleState.RESUMABLE,
        TaskLifecycleState.FAILED,
    }),
    TaskLifecycleState.RESUMABLE: frozenset({
        TaskLifecycleState.RUNNING,
        TaskLifecycleState.COMPLETED,
        TaskLifecycleState.FAILED,
        TaskLifecycleState.INTERRUPTED,
        TaskLifecycleState.QUOTA_EXHAUSTED,
    }),
    TaskLifecycleState.COMPLETED: frozenset(),
    TaskLifecycleState.FAILED: frozenset(),
}


def parse_lifecycle_state(value: str) -> TaskLifecycleState:
    """Parse a lifecycle state string or raise ContractError."""
    try:
        return TaskLifecycleState(value)
    except ValueError as exc:
        raise ContractError(f"Unknown lifecycle state: {value}") from exc


def transition_state(
    current: TaskLifecycleState | str,
    target: TaskLifecycleState | str,
) -> TaskLifecycleState:
    """Validate and perform a lifecycle state transition."""
    cur = current if isinstance(current, TaskLifecycleState) else parse_lifecycle_state(current)
    nxt = target if isinstance(target, TaskLifecycleState) else parse_lifecycle_state(target)
    if nxt not in ALLOWED_TRANSITIONS[cur]:
        raise ContractError(f"Invalid lifecycle transition: {cur.value} -> {nxt.value}")
    return nxt
