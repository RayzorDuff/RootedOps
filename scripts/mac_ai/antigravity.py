"""Native Google Antigravity CLI (agy) execution adapter."""

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any, Optional
import uuid

import ollama_handoff

from .continuation import ContinuationRecord, ValidationOutcome, collect_git_worktree_identity
from .eligibility import EligibilityDecision
from .lifecycle import TaskLifecycleState
from .providers import (
    DoctorReport,
    DoctorRequest,
    ExecutionOutcome,
    ProviderAdapter,
    ProviderCapability,
)
from .schema import (
    AllowanceState,
    AuthProfile,
    ContractError,
    ExecutionReceipt,
    ModelSpec,
    OperationalAuthorization,
    TaskSpec,
    utc_now_iso,
)

AGY_EXECUTABLE = "agy"
GLOG_LINE_RE = re.compile(r"^[IWEF]\d{4}\s+\d{2}:\d{2}:\d{2}")
QUOTA_ERROR_CODES = frozenset({"quota_exhausted", "resource_exhausted", "rate_limit_exceeded"})
RESET_TIME_KEYS = ("reset_at", "resetAt", "reset_time", "resetTime", "resets_at", "resetsAt", "nextReset")


@dataclass
class AgyStreamResult:
    """Structured summary of an agy --output-format stream-json run."""

    conversation_id: Optional[str] = None
    messages: list[str] = field(default_factory=list)
    tools_attempted: int = 0
    tools_succeeded: int = 0
    tools_failed: int = 0
    tools_denied: int = 0
    tool_names: list[str] = field(default_factory=list)
    token_usage: Optional[dict[str, int]] = None
    has_final_result: bool = False
    error_detected: bool = False
    error_code: Optional[str] = None
    quota_exhausted: bool = False
    reset_at: Optional[str] = None
    malformed_events: int = 0

    def tool_status_dict(self) -> dict[str, Any]:
        return {
            "attempted": self.tools_attempted,
            "succeeded": self.tools_succeeded,
            "failed": self.tools_failed,
            "denied": self.tools_denied,
            "tools": list(self.tool_names),
        }


def find_agy_binary() -> Optional[str]:
    """Locate the agy CLI binary on PATH without searching private directories."""
    return shutil.which(AGY_EXECUTABLE)


def run_agy_subprocess(
    cmd: list[str],
    *,
    cwd: Optional[str] = None,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    """Execute an agy subprocess with stdin closed and shell disabled."""
    if "--dangerously-skip-permissions" in cmd:
        raise ContractError("--dangerously-skip-permissions is forbidden")
    return subprocess.run(
        cmd,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _extract_reset_at(obj: dict[str, Any]) -> Optional[str]:
    for key in RESET_TIME_KEYS:
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_quota_entries(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("quotas", "quotaBuckets", "buckets", "models"):
        val = payload.get(key)
        if isinstance(val, list):
            return [item for item in val if isinstance(item, dict)]
    if isinstance(payload.get("quota"), dict):
        return [payload["quota"]]
    return [payload]


def _entry_remaining_ratio(entry: dict[str, Any]) -> Optional[float]:
    for key in ("remainingFraction", "remaining_fraction"):
        val = entry.get(key)
        if isinstance(val, (int, float)):
            return float(val)
    for key in ("remainingPercentage", "remaining_percent", "remainingPercent"):
        val = entry.get(key)
        if isinstance(val, (int, float)):
            return float(val) / 100.0
    remaining = entry.get("remaining")
    limit = entry.get("limit")
    if isinstance(remaining, (int, float)):
        if isinstance(limit, (int, float)) and limit > 0:
            return float(remaining) / float(limit)
        return 0.0 if remaining <= 0 else 1.0
    return None


def parse_agy_usage(raw_output: str) -> AllowanceState:
    """Parse agy usage --json output into a non-secret AllowanceState."""
    text = raw_output.strip()
    if not text:
        return AllowanceState(status="unknown", source="agy-usage", remaining_hint="empty-usage-output")

    parsed: Any = None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("{"):
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                continue

    if parsed is None:
        return AllowanceState(status="unknown", source="agy-usage", remaining_hint="unparseable-usage-output")

    entries = _extract_quota_entries(parsed)
    reset_at = _extract_reset_at(parsed) if isinstance(parsed, dict) else None
    exhausted_count = 0
    available_count = 0
    min_pct: Optional[int] = None

    for entry in entries:
        if reset_at is None:
            reset_at = _extract_reset_at(entry)
        if entry.get("exhausted") is True or entry.get("isExhausted") is True or entry.get("status") == "exhausted":
            exhausted_count += 1
            min_pct = 0
            continue
        ratio = _entry_remaining_ratio(entry)
        if ratio is not None:
            pct = max(0, min(100, round(ratio * 100)))
            min_pct = pct if min_pct is None else min(min_pct, pct)
            if ratio <= 0:
                exhausted_count += 1
            else:
                available_count += 1
        elif entry.get("status") == "available":
            available_count += 1

    if exhausted_count > 0 and available_count == 0:
        hint = "0% remaining" if min_pct == 0 else "quota exhausted"
        return AllowanceState(status="exhausted", source="agy-usage", remaining_hint=hint, reset_at=reset_at)
    if available_count > 0:
        hint = f"{min_pct}% min remaining" if min_pct is not None else "quota available"
        return AllowanceState(status="available", source="agy-usage", remaining_hint=hint, reset_at=reset_at)
    return AllowanceState(status="unknown", source="agy-usage", remaining_hint="quota-fields-missing", reset_at=reset_at)


def parse_agy_models(raw_output: str) -> list[dict[str, Any]]:
    """Parse agy models output (JSON or text) into model metadata entries."""
    text = raw_output.strip()
    if not text:
        return []

    if text[0] in ("{", "["):
        try:
            data = json.loads(text)
            items = data.get("models", []) if isinstance(data, dict) else data
            if isinstance(items, list):
                models: list[dict[str, Any]] = []
                for item in items:
                    if isinstance(item, str) and item.strip():
                        models.append({"name": item.strip()})
                    elif isinstance(item, dict):
                        name = item.get("name") or item.get("id") or item.get("model")
                        if isinstance(name, str) and name.strip():
                            entry: dict[str, Any] = {"name": name.strip()}
                            display = item.get("displayName") or item.get("display_name")
                            if isinstance(display, str) and display.strip():
                                entry["display_name"] = display.strip()
                            models.append(entry)
                return models
        except json.JSONDecodeError:
            pass

    models = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or GLOG_LINE_RE.match(stripped):
            continue
        lowered = stripped.lower()
        if lowered.startswith(("available models", "model", "name ", "---", "===")):
            continue
        token = stripped.lstrip("-* ").split()[0]
        if token:
            models.append({"name": token})
    return models


def _normalize_token_usage(raw_usage: Any) -> Optional[dict[str, int]]:
    if not isinstance(raw_usage, dict):
        return None
    mapping = {
        "input_tokens": ("input_tokens", "inputTokens", "prompt_tokens", "promptTokens"),
        "output_tokens": ("output_tokens", "outputTokens", "completion_tokens", "completionTokens"),
        "total_tokens": ("total_tokens", "totalTokens"),
        "cached_tokens": ("cached_tokens", "cachedTokens", "cache_read_input_tokens"),
    }
    normalized: dict[str, int] = {}
    for target_key, source_keys in mapping.items():
        for src in source_keys:
            val = raw_usage.get(src)
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                normalized[target_key] = val
                break
    return normalized or None


def _extract_text_blocks(event: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    part = event.get("part")
    if isinstance(part, dict) and isinstance(part.get("text"), str):
        texts.append(part["text"])
    if isinstance(event.get("text"), str):
        texts.append(event["text"])
    content = event.get("content")
    if isinstance(content, str):
        texts.append(content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                texts.append(block["text"])
    msg = event.get("message")
    if isinstance(msg, dict):
        texts.extend(_extract_text_blocks(msg))
    return texts


def _is_quota_error(event: dict[str, Any]) -> bool:
    code = str(event.get("code") or event.get("error_code") or "").lower()
    if code in QUOTA_ERROR_CODES:
        return True
    status = str(event.get("status") or "").lower()
    if status == "quota_exhausted":
        return True
    err_obj = event.get("error")
    err_text = ""
    if isinstance(err_obj, str):
        err_text = err_obj.lower()
    elif isinstance(err_obj, dict):
        err_code = str(err_obj.get("code") or "").lower()
        if err_code in QUOTA_ERROR_CODES:
            return True
        err_text = str(err_obj.get("message") or "").lower()
    msg_text = str(event.get("message") or event.get("result") or "").lower()
    combined = f"{err_text} {msg_text}"
    return any(phrase in combined for phrase in ("quota exhausted", "quota exceeded", "insufficient quota", "rate limit"))


def parse_agy_stream_json(stdout_text: str) -> AgyStreamResult:
    """Parse NDJSON output from agy --output-format stream-json."""
    result = AgyStreamResult()
    for raw_line in stdout_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if GLOG_LINE_RE.match(line):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            result.malformed_events += 1
            continue
        if not isinstance(event, dict):
            result.malformed_events += 1
            continue

        if result.conversation_id is None:
            for cid_key in ("conversation_id", "conversationId", "session_id", "sessionId", "sessionID"):
                cid = event.get(cid_key)
                if isinstance(cid, str) and cid.strip():
                    result.conversation_id = cid.strip()
                    break

        event_type = str(event.get("type") or "").lower()
        subtype = str(event.get("subtype") or "").lower()

        if event_type in ("tool_use", "tool_call", "tool_start"):
            result.tools_attempted += 1
            tool_name = event.get("name") or event.get("tool_name") or event.get("tool")
            if isinstance(tool_name, str) and tool_name.strip() and tool_name.strip() not in result.tool_names:
                result.tool_names.append(tool_name.strip())
        elif event_type in ("tool_result", "tool_output", "tool_end", "tool_error"):
            if result.tools_attempted == 0:
                result.tools_attempted += 1
            status = str(event.get("status") or "").lower()
            if event.get("denied") is True or status == "denied" or event.get("permission_denied") is True:
                result.tools_denied += 1
            elif event.get("is_error") is True or event.get("error") or status in ("error", "failed") or event_type == "tool_error":
                result.tools_failed += 1
            else:
                result.tools_succeeded += 1

        usage = _normalize_token_usage(event.get("usage"))
        if usage is not None:
            result.token_usage = usage

        if event_type in ("text", "assistant", "message"):
            result.messages.extend(_extract_text_blocks(event))
        elif event_type == "result":
            result.has_final_result = True
            if not result.messages and isinstance(event.get("result"), str) and event["result"]:
                result.messages.append(event["result"])
            if event.get("is_error") is True or subtype == "error":
                result.error_detected = True
                if _is_quota_error(event):
                    result.quota_exhausted = True
                    result.reset_at = result.reset_at or _extract_reset_at(event)
                    result.error_code = "quota_exhausted"
                else:
                    result.error_code = str(event.get("error_code") or event.get("code") or "agy_result_error")
        elif event_type in ("done", "step_finish") and (event.get("reason") == "stop" or subtype == "success" or not event_type == "step_finish"):
            result.has_final_result = True

        if event_type == "error" or subtype == "error" or (event.get("is_error") is True and event_type not in ("tool_result", "tool_output", "tool_error")):
            result.error_detected = True
            if _is_quota_error(event):
                result.quota_exhausted = True
                result.reset_at = result.reset_at or _extract_reset_at(event)
                result.error_code = "quota_exhausted"
            elif result.error_code is None:
                result.error_code = str(event.get("error_code") or event.get("code") or "agy_stream_error")

    return result


def build_agy_command(
    binary: str,
    task: TaskSpec,
    authorization: OperationalAuthorization,
) -> list[str]:
    """Construct the sandboxed agy CLI command without skipping permission review."""
    cmd = [binary, "--sandbox"]
    if authorization.mode == "read-only":
        cmd.extend(["--mode", "plan"])
    elif authorization.mode == "workspace-write":
        cmd.extend(["--mode", "accept-edits"])
    if task.effort:
        cmd.extend(["--effort", task.effort])
    if task.model.name and task.model.name != "default":
        cmd.extend(["--model", task.model.name])
    cmd.extend([
        "--output-format", "stream-json",
        "--print-timeout", f"{task.timeout_seconds}s",
        "-p", task.prompt,
    ])
    return cmd


class AntigravityAdapter(ProviderAdapter):
    """Provider adapter for the native Google Antigravity CLI (agy)."""

    def __init__(self, cap: ProviderCapability) -> None:
        self._capability = cap

    @property
    def capability(self) -> ProviderCapability:
        return self._capability

    def doctor(self, request: DoctorRequest) -> DoctorReport:
        checks: list[str] = []
        binary = find_agy_binary()
        if binary is None:
            return DoctorReport(
                provider_id=self._capability.provider_id,
                healthy=False,
                status="unhealthy",
                summary="Antigravity CLI (agy) is required on PATH",
                checks=(),
                capability=self._capability.to_dict(),
            )
        checks.append("agy-binary-found")

        allowance = AllowanceState(status="unknown", source="agy-usage")
        try:
            usage_proc = run_agy_subprocess([binary, "usage", "--json"], timeout=15)
            if usage_proc.returncode == 0:
                allowance = parse_agy_usage(usage_proc.stdout)
                checks.append("agy-usage-checked")
            else:
                allowance = AllowanceState(status="unknown", source="agy-usage", remaining_hint=f"exit-{usage_proc.returncode}")
        except (OSError, subprocess.TimeoutExpired):
            allowance = AllowanceState(status="unknown", source="agy-usage", remaining_hint="usage-check-failed")

        models: list[dict[str, Any]] = []
        try:
            models_proc = run_agy_subprocess([binary, "models"], timeout=15)
            if models_proc.returncode == 0:
                models = parse_agy_models(models_proc.stdout)
                checks.append("agy-models-checked")
        except (OSError, subprocess.TimeoutExpired):
            pass

        try:
            with tempfile.NamedTemporaryFile(dir=ollama_handoff.private_log_dir()):
                pass
            checks.append("private-receipt-directory-verified")
        except (ollama_handoff.HandoffError, OSError):
            return DoctorReport(
                provider_id=self._capability.provider_id,
                healthy=False,
                status="unhealthy",
                summary="Could not verify the private receipt directory",
                checks=tuple(checks),
                capability=self._capability.to_dict(),
                allowance=allowance.to_dict(),
                available_models=models,
            )

        if allowance.status == "exhausted":
            return DoctorReport(
                provider_id=self._capability.provider_id,
                healthy=False,
                status="unhealthy",
                summary="Antigravity quota is exhausted",
                checks=tuple(checks),
                capability=self._capability.to_dict(),
                allowance=allowance.to_dict(),
                available_models=models,
            )

        if request.model and request.model != "default" and models:
            known = {m["name"] for m in models}
            if request.model not in known:
                return DoctorReport(
                    provider_id=self._capability.provider_id,
                    healthy=False,
                    status="unhealthy",
                    summary=f"Requested model '{request.model}' was not found in agy models",
                    checks=tuple(checks),
                    capability=self._capability.to_dict(),
                    allowance=allowance.to_dict(),
                    available_models=models,
                )

        return DoctorReport(
            provider_id=self._capability.provider_id,
            healthy=True,
            status="ready",
            summary="Antigravity CLI, quota check, and private receipt directory passed",
            checks=tuple(checks),
            capability=self._capability.to_dict(),
            allowance=allowance.to_dict(),
            available_models=models,
        )

    def execute(
        self,
        task: TaskSpec,
        authorization: OperationalAuthorization,
        eligibility: EligibilityDecision,
    ) -> ExecutionOutcome:
        if not eligibility.eligible:
            raise ContractError(eligibility.reason)
        if authorization.allow_production or authorization.mode not in ("read-only", "workspace-write"):
            raise ContractError(
                "Antigravity adapter only supports read-only or workspace-write authorization without production access"
            )

        run_id = str(uuid.uuid4())
        started_monotonic = time.monotonic()
        started_at = utc_now_iso()
        auth_profile = AuthProfile(
            profile_id="rooted-psyche-antigravity",
            mechanism=self._capability.auth_mechanism,
            account_scope="rooted-psyche",
        )
        allowance = AllowanceState(status="unknown", source="agy-usage")
        exit_code = 1
        child_exit_code: Optional[int] = None
        messages: list[str] = []
        lifecycle_state = TaskLifecycleState.FAILED.value
        error_code: Optional[str] = None
        diagnostic: Optional[str] = None
        stream_result = AgyStreamResult()

        binary = find_agy_binary()
        if binary is None:
            exit_code = 127
            error_code = "missing_executable"
            diagnostic = "Antigravity CLI (agy) is required on PATH"
        else:
            try:
                usage_proc = run_agy_subprocess([binary, "usage", "--json"], timeout=15)
                if usage_proc.returncode == 0:
                    allowance = parse_agy_usage(usage_proc.stdout)
            except (OSError, subprocess.TimeoutExpired):
                allowance = AllowanceState(status="unknown", source="agy-usage", remaining_hint="usage-check-failed")

            if allowance.status == "exhausted":
                exit_code = 1
                lifecycle_state = TaskLifecycleState.QUOTA_EXHAUSTED.value
                error_code = "quota_exhausted"
                diagnostic = "Antigravity quota is exhausted before dispatch"
            else:
                cmd = build_agy_command(binary, task, authorization)
                try:
                    proc = run_agy_subprocess(cmd, cwd=task.repository, timeout=task.timeout_seconds + 5)
                    child_exit_code = proc.returncode
                    stream_result = parse_agy_stream_json(proc.stdout)
                    messages = stream_result.messages

                    if stream_result.quota_exhausted:
                        exit_code = proc.returncode or 1
                        lifecycle_state = TaskLifecycleState.QUOTA_EXHAUSTED.value
                        error_code = "quota_exhausted"
                        diagnostic = "Antigravity quota exhausted during execution"
                        allowance = AllowanceState(
                            status="exhausted",
                            source="agy-stream-json",
                            remaining_hint="quota exhausted",
                            reset_at=stream_result.reset_at or allowance.reset_at,
                        )
                    elif stream_result.malformed_events > 0:
                        exit_code = 1
                        lifecycle_state = TaskLifecycleState.FAILED.value
                        error_code = "malformed_stream"
                        diagnostic = f"Antigravity emitted {stream_result.malformed_events} malformed stream-json event(s)"
                    elif not stream_result.has_final_result:
                        exit_code = proc.returncode or 1
                        lifecycle_state = TaskLifecycleState.FAILED.value
                        error_code = "missing_final_result"
                        diagnostic = "Antigravity stream ended without a final result event"
                    elif proc.returncode != 0 or stream_result.error_detected:
                        exit_code = proc.returncode or 1
                        lifecycle_state = TaskLifecycleState.FAILED.value
                        error_code = stream_result.error_code or f"child_exit_{proc.returncode}"
                        diagnostic = f"Antigravity failed ({error_code})"
                    else:
                        exit_code = 0
                        lifecycle_state = TaskLifecycleState.COMPLETED.value
                        if allowance.status == "unknown":
                            allowance = AllowanceState(status="available", source="agy-execution")
                except subprocess.TimeoutExpired:
                    exit_code = 124
                    lifecycle_state = TaskLifecycleState.INTERRUPTED.value
                    error_code = "timeout_expired"
                    diagnostic = "Antigravity exceeded its execution deadline"
                except KeyboardInterrupt:
                    exit_code = 130
                    lifecycle_state = TaskLifecycleState.INTERRUPTED.value
                    error_code = "keyboard_interrupt"
                    diagnostic = "Interrupted by operator"
                except OSError:
                    exit_code = 1
                    lifecycle_state = TaskLifecycleState.FAILED.value
                    error_code = "io_or_process_error"
                    diagnostic = "Could not execute Antigravity CLI"

        duration_ms = round((time.monotonic() - started_monotonic) * 1000)
        receipt = ExecutionReceipt(
            run_id=run_id,
            task_id=task.task_id,
            execution_agent=self._capability.execution_agent,
            inference_provider=self._capability.inference_provider,
            model=ModelSpec(
                name=task.model.name,
                digest=task.model.digest,
                context_budget=task.model.context_budget,
            ),
            auth_profile=auth_profile,
            eligibility=eligibility.to_dict(),
            execution_location=task.execution_location,
            allowance=allowance,
            authorization=authorization,
            lifecycle_state=lifecycle_state,
            started_at=started_at,
            repository=task.repository,
            backend_session_id=stream_result.conversation_id,
            continuation_id=task.continuation_id,
            child_exit_code=child_exit_code,
            exit_code=exit_code,
            duration_ms=duration_ms,
            timeout_seconds=task.timeout_seconds,
            error_code=error_code,
            tool_status=stream_result.tool_status_dict(),
            token_usage=stream_result.token_usage,
        )

        continuation: Optional[ContinuationRecord] = None
        if lifecycle_state in (TaskLifecycleState.INTERRUPTED.value, TaskLifecycleState.QUOTA_EXHAUSTED.value) or (
            lifecycle_state == TaskLifecycleState.FAILED.value and stream_result.conversation_id is not None
        ):
            git_info = collect_git_worktree_identity(Path(task.repository))
            outstanding = (
                ["Wait for quota reset and manually re-dispatch task"]
                if lifecycle_state == TaskLifecycleState.QUOTA_EXHAUSTED.value
                else ["Review interruption or failure cause and manually re-dispatch task"]
            )
            continuation = ContinuationRecord(
                continuation_id=str(uuid.uuid4()),
                task_id=task.task_id,
                source_run_id=run_id,
                lifecycle_state=lifecycle_state,
                provider_id=self._capability.provider_id,
                execution_agent=self._capability.execution_agent,
                model=task.model.name,
                beneficiary=eligibility.beneficiary,
                git_revision=git_info["git_revision"],
                git_branch=git_info["git_branch"],
                worktree_path=git_info["worktree_path"],
                worktree_dirty=git_info["worktree_dirty"],
                completed_work=[],
                validation_results=[
                    ValidationOutcome(
                        check="antigravity-cli-run",
                        status="failed",
                        summary=diagnostic,
                    )
                ],
                outstanding_requirements=outstanding,
                backend_session_id=stream_result.conversation_id,
            )

        return ExecutionOutcome(
            exit_code=exit_code,
            receipt=receipt,
            messages=messages,
            continuation=continuation,
            diagnostic=diagnostic,
        )
