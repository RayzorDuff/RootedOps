"""Accessible Markdown execution reports for mac-ai-handoff."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid
from typing import Any, Optional

from .providers import ExecutionOutcome
from .schema import TaskSpec, ContractError
from .safety import safe_directory, atomic_private

DEFAULT_REPORT_DIR = Path.home() / "Documents" / "MacAI" / "Reports"
SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


class ReportError(RuntimeError):
    """Raised when report directory or file safety checks fail."""


def resolve_report_dir(report_dir: Optional[Path] = None) -> Path:
    """Resolve the configured report directory."""
    if report_dir is not None:
        return report_dir
    env_dir = os.environ.get("MAC_AI_REPORT_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    return Path.home() / "Documents" / "MacAI" / "Reports"


def ensure_safe_report_dir(report_dir: Path) -> Path:
    """Ensure report_dir exists, is owned by the current user, is not a symlink, and has 0700 permissions."""
    try:
        return safe_directory(report_dir)
    except ContractError as exc:
        raise ReportError(str(exc)) from exc


def _safe_slug(value: str, fallback: str = "run") -> str:
    cleaned = SAFE_ID_RE.sub("-", value).strip("-._")
    return cleaned[:48] if cleaned else fallback


def _atomic_write_private(dest: Path, content: str) -> None:
    try:
        atomic_private(dest, content, replace=dest.name == 'latest.md')
    except ContractError as exc:
        raise ReportError(str(exc)) from exc


def json_safe(value):
    return json.dumps(value, ensure_ascii=True).replace("`", "\\u0060")


def render_execution_report(
    task: TaskSpec,
    outcome: ExecutionOutcome,
    *,
    timestamp: Optional[str] = None,
    issue_ref: Optional[str] = None,
) -> str:
    """Render a report using the existing receipt contract."""
    ts = timestamp or datetime.now(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    r = outcome.receipt.to_dict()
    c = (
        outcome.continuation.to_dict()
        if outcome.continuation else {}
    )
    before = r.get("git_before") or {}
    after = r.get("git_after") or {}
    evidence = r.get("workspace_evidence") or {}
    state = r.get("lifecycle_state", "unknown")
    model = r.get("model") or {}
    tools = r.get("tool_status") or {}
    duration = (r.get("duration_ms") or 0) / 1000

    lines = [
        f"# Mac AI Execution Report — {state}",
        "",
        "## Run Metadata",
        f"- **Timestamp (UTC)**: {ts}",
        f"- **Task ID**: {r.get('task_id', 'unknown')}",
        f"- **Run ID**: {r.get('run_id', 'unknown')}",
        f"- **Repository**: {r.get('repository', 'unknown')}",
        f"- **Issue Reference**: {issue_ref or 'not supplied'}",
        f"- **Provider**: {r.get('inference_provider', 'unknown')}",
        f"- **Model**: {model.get('name', 'unknown')}",
        f"- **Effort**: {task.effort or 'default'}",
        f"- **Allowance Status**: {(r.get('allowance') or {}).get('status', 'unknown')}",
        f"- **Allowance Remaining**: {(r.get('allowance') or {}).get('remaining_hint') or 'unknown'}",
        f"- **Allowance Reset**: {(r.get('allowance') or {}).get('reset_at') or 'unknown'}",
        f"- **Duration**: {duration:.2f}s",
        f"- **Lifecycle Result**: {state}",
        f"- **Exit Code**: {outcome.exit_code}",
        "",
        "## Git & Workspace State",
        f"- **Base Git Revision**: {before.get('revision') or 'unknown'}",
        f"- **Final Git Revision**: {after.get('revision') or 'unknown'}",
        f"- **Branch**: {c.get('git_branch') or 'unknown'}",
        f"- **Worktree Dirty**: {c.get('worktree_dirty', 'unknown')}",
        f"- **Source dirty before/after**: {before.get('dirty', 'unknown')} / {after.get('dirty', 'unknown')}",
        f"- **Retained isolated workspace**: {evidence.get('retained_workspace') or 'none'}",
        f"- **Changed files in isolated workspace**: {json_safe(evidence.get('changed_files', []))}",
        f"- **Source worktree changes after run**: {json_safe(after.get('changed_files', []))}",
        "",
        "## Observed Tool & Validation Results",
    ]

    for key in ("attempted", "succeeded", "failed", "denied"):
        lines.append(f"- Tools {key}: {tools.get(key, 'unknown')}")

    for key, value in (r.get("token_usage") or {}).items():
        if isinstance(value, (int, float)):
            lines.append(f"- {key}: {value}")

    for item in evidence.get("validations", []):
        lines.append(f"- Observed validation {item['argv']}: exit {item['exit_code']}")
    if not evidence.get("validations"):
        lines.append("- Independent validation: not run; agent statements are not test evidence.")
    for item in c.get("validation_results", []):
        lines.append(
            f"- {item.get('check', 'unknown')}: "
            f"{item.get('status', 'unknown')}"
        )

    lines.extend([
        "",
        "## Agent-Reported Findings",
        "- Raw agent output omitted from shareable report.",
        "- Detailed findings remain in the retained workspace parent as findings.txt (private, unreviewed).",
        "- Changed files and observed validations above are independently collected by the wrapper.",
        "",
        "## Blockers & Remaining Work",
        f"- Error code: {r.get('error_code') or 'none'}",
        f"- Wrapper diagnostic: {json_safe(outcome.diagnostic) if outcome.diagnostic else 'none'}",
        "",
        "## Continuation Reference",
        f"- Continuation ID: {c.get('continuation_id') or 'none'}",
        f"- Provider session: {r.get('backend_session_id') or 'none'}",
        "",
        "## Recommended Next Steps",
        "- Review execution evidence and repository validation.",
        "- Do not automatically replay incomplete assignments.",
        "",
    ])

    return "\n".join(lines)


def write_execution_report(
    task: TaskSpec,
    outcome: ExecutionOutcome,
    *,
    report_dir: Optional[Path] = None,
    issue_ref: Optional[str] = None,
) -> Path:
    """Write a unique historical Markdown report and atomically update latest.md."""
    target_dir = ensure_safe_report_dir(resolve_report_dir(report_dir))
    now = datetime.now(timezone.utc)
    ts_slug = now.strftime("%Y%m%dT%H%M%SZ")
    ts_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    provider_slug = _safe_slug(task.provider_id, "provider")
    run_slug = _safe_slug(outcome.receipt.run_id, "run") + "-" + uuid.uuid4().hex[:12]
    filename = f"{ts_slug}-{provider_slug}-{run_slug}.md"
    report_path = target_dir / filename
    latest_path = target_dir / "latest.md"

    content = render_execution_report(task, outcome, timestamp=ts_iso, issue_ref=issue_ref)
    _atomic_write_private(report_path, content)
    _atomic_write_private(latest_path, content)
    return report_path


def open_report_dir(report_dir: Optional[Path] = None) -> Path:
    """Open the report directory in macOS Finder."""
    target_dir = ensure_safe_report_dir(resolve_report_dir(report_dir))
    subprocess.run(["open", str(target_dir)], check=True)
    return target_dir


def read_latest_report(report_dir: Optional[Path] = None, *, copy_to_clipboard: bool = False) -> str:
    """Read latest.md from the report directory and optionally copy it to the macOS clipboard."""
    target_dir = ensure_safe_report_dir(resolve_report_dir(report_dir))
    latest_path = target_dir / "latest.md"
    if latest_path.is_symlink():
        raise ReportError(f"Refusing symlinked latest.md: {latest_path}")
    if not latest_path.is_file():
        raise ReportError(f"No latest.md report found in {target_dir}")
    content = latest_path.read_text(encoding="utf-8")
    if copy_to_clipboard:
        if shutil.which("pbcopy") is None:
            raise ReportError("pbcopy is not available on this system")
        subprocess.run(["pbcopy"], input=content, text=True, check=True)
    return content
