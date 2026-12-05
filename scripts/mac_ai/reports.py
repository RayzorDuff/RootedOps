"""Accessible Markdown execution reports for mac-ai-handoff."""

from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Optional

from .providers import ExecutionOutcome
from .schema import TaskSpec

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
    return DEFAULT_REPORT_DIR


def ensure_safe_report_dir(report_dir: Path) -> Path:
    """Ensure report_dir exists, is owned by the current user, is not a symlink, and has 0700 permissions."""
    if report_dir.is_symlink():
        raise ReportError(f"Refusing symlinked report directory: {report_dir}")
    if report_dir.exists():
        if not report_dir.is_dir():
            raise ReportError(f"Expected report directory, found non-directory: {report_dir}")
        st = os.lstat(report_dir)
        if st.st_uid != os.getuid():
            raise ReportError(f"Report directory not owned by current user: {report_dir}")
    else:
        report_dir.mkdir(parents=True, mode=0o700)
        st = os.lstat(report_dir)
        if st.st_uid != os.getuid():
            raise ReportError(f"Created report directory not owned by current user: {report_dir}")
    os.chmod(report_dir, 0o700)
    return report_dir


def _safe_slug(value: str, fallback: str = "run") -> str:
    cleaned = SAFE_ID_RE.sub("-", value).strip("-._")
    return cleaned[:48] if cleaned else fallback


def _atomic_write_private(dest: Path, content: str) -> None:
    if dest.is_symlink():
        raise ReportError(f"Refusing to write through symlinked report file: {dest}")
    tmp_path = dest.parent / f".{dest.name}.tmp.{os.getpid()}"
    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_path, dest)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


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
        f"- **Recorded Git Revision**: {c.get('git_revision') or 'unknown'}",
        f"- **Branch**: {c.get('git_branch') or 'unknown'}",
        f"- **Worktree Dirty**: {c.get('worktree_dirty', 'unknown')}",
        "- Base/final revision comparison and changed files: not independently captured.",
        "",
        "## Observed Tool & Validation Results",
    ]

    for key in ("attempted", "succeeded", "failed", "denied"):
        lines.append(f"- Tools {key}: {tools.get(key, 'unknown')}")

    for key, value in (r.get("token_usage") or {}).items():
        if isinstance(value, (int, float)):
            lines.append(f"- {key}: {value}")

    for item in c.get("validation_results", []):
        lines.append(
            f"- {item.get('check', 'unknown')}: "
            f"{item.get('status', 'unknown')}"
        )

    lines.extend([
        "",
        "## Agent-Reported Findings",
        "- Raw agent output omitted from shareable report.",
        "- Review private execution evidence for detailed findings.",
        "",
        "## Blockers & Remaining Work",
        f"- Error code: {r.get('error_code') or 'none'}",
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
    run_slug = _safe_slug(outcome.receipt.run_id, "run")[:16]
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
