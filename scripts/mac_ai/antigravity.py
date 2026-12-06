"""Native Google Antigravity CLI (agy) execution adapter."""

import base64
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Optional
import uuid

import ollama_handoff

from .continuation import ContinuationRecord, ValidationOutcome, collect_git_worktree_identity
from .antigravity_acp import ACPClient, ACPError, ACPTransport, start_remote_acp, stop_remote_acp
from .eligibility import AUTH_PROFILE_ACCOUNTS, EligibilityDecision
from .lifecycle import TaskLifecycleState
from .providers import (
    DoctorReport,
    DoctorRequest,
    ExecutionOutcome,
    ProviderAdapter,
    ProviderCapability,
)
from .remote import (
    cleanup_remote_run,
    load_remote_profile,
    prepare_remote_workspace,
    probe_remote_identity,
    retrieve_remote_workspace,
    run_remote_validation,
    run_ssh_command,
)
from .runtime import private_diagnostics
from .safety import atomic_private, export_source, file_inventory, safe_directory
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
    permission_mode: Optional[str] = None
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
    # Antigravity 1.5.24 nested structure: command.data.groups[].buckets[]
    command = payload.get("command")
    if isinstance(command, dict):
        data = command.get("data")
        if isinstance(data, dict):
            groups = data.get("groups")
            if isinstance(groups, list):
                buckets: list[dict[str, Any]] = []
                for group in groups:
                    if not isinstance(group, dict):
                        continue
                    group_name = group.get("name")
                    group_buckets = group.get("buckets")
                    if isinstance(group_buckets, list):
                        for b in group_buckets:
                            if isinstance(b, dict):
                                entry = dict(b)
                                if group_name and "group" not in entry:
                                    entry["group"] = group_name
                                buckets.append(entry)
                if buckets:
                    return buckets
            return _extract_quota_entries(data)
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
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            fval = float(val)
            if math.isnan(fval) or math.isinf(fval) or fval < 0.0 or fval > 1.0:
                return None
            return fval
    for key in ("remainingPercentage", "remaining_percent", "remainingPercent"):
        val = entry.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            fval = float(val)
            if math.isnan(fval) or math.isinf(fval) or fval < 0.0 or fval > 100.0:
                return None
            return fval / 100.0
    remaining = entry.get("remaining")
    limit = entry.get("limit")
    if isinstance(remaining, (int, float)) and not isinstance(remaining, bool):
        if isinstance(limit, (int, float)) and not isinstance(limit, bool) and limit > 0:
            return max(0.0, min(1.0, float(remaining) / float(limit)))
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

    if isinstance(parsed, dict) and "status" in parsed:
        top_status = str(parsed.get("status") or "").upper()
        if top_status and top_status != "SUCCESS":
            return AllowanceState(
                status="unknown",
                source="agy-usage",
                remaining_hint=f"usage-status-{top_status.lower()}",
            )

    entries = _extract_quota_entries(parsed)
    bucket_evidence = tuple({key: entry[key] for key in
                             ('id', 'name', 'group', 'window', 'remaining_fraction', 'remainingFraction', 'reset_time', 'reset_at')
                             if key in entry and isinstance(entry[key], (str, int, float))}
                            for entry in entries)
    reset_at = _extract_reset_at(parsed) if isinstance(parsed, dict) else None
    exhausted_count = 0
    available_count = 0
    invalid_count = 0
    min_pct: Optional[int] = None
    min_ratio: Optional[float] = None
    min_bucket_desc: Optional[str] = None

    for entry in entries:
        entry_reset = _extract_reset_at(entry)
        if reset_at is None and entry_reset is not None:
            reset_at = entry_reset
        bucket_id = str(entry.get("id") or entry.get("name") or entry.get("group") or "").strip()
        window = str(entry.get("window") or "").strip()
        desc_parts = [p for p in (bucket_id, window) if p]
        bucket_desc = ", ".join(desc_parts) if desc_parts else None

        if entry.get("exhausted") is True or entry.get("isExhausted") is True or entry.get("status") == "exhausted":
            exhausted_count += 1
            min_pct = 0
            min_ratio = 0.0
            min_bucket_desc = bucket_desc or min_bucket_desc
            if entry_reset is not None:
                reset_at = entry_reset
            continue
        ratio = _entry_remaining_ratio(entry)
        if ratio is not None:
            pct = max(0, min(100, round(ratio * 100)))
            if min_ratio is None or ratio < min_ratio:
                min_ratio = ratio
                min_pct = pct
                min_bucket_desc = bucket_desc
                if entry_reset is not None:
                    reset_at = entry_reset
            if ratio <= 0:
                exhausted_count += 1
            else:
                available_count += 1
        elif entry.get("status") == "available":
            available_count += 1
        else:
            invalid_count += 1

    if exhausted_count > 0:
        hint = "0% remaining" if min_pct == 0 else "quota exhausted"
        if min_bucket_desc:
            hint = f"{hint} ({min_bucket_desc})"
        return AllowanceState(status="exhausted", source="agy-usage", remaining_hint=hint, reset_at=reset_at, buckets=bucket_evidence)
    if invalid_count > 0 and available_count == 0:
        return AllowanceState(status="unknown", source="agy-usage", remaining_hint="quota-fields-missing", reset_at=reset_at, buckets=bucket_evidence)
    if invalid_count > 0:
        return AllowanceState(status="unknown", source="agy-usage", remaining_hint="partial-invalid-quota", reset_at=reset_at, buckets=bucket_evidence)
    if available_count > 0:
        hint = f"{min_pct}% min remaining" if min_pct is not None else "quota available"
        if min_bucket_desc:
            hint = f"{hint} ({min_bucket_desc})"
        return AllowanceState(status="available", source="agy-usage", remaining_hint=hint, reset_at=reset_at, buckets=bucket_evidence)
    return AllowanceState(status="unknown", source="agy-usage", remaining_hint="quota-fields-missing", reset_at=reset_at, buckets=bucket_evidence)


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


def parse_agy_tier(raw_output: str) -> Optional[str]:
    """Return an explicitly reported account tier/plan ID without inference."""
    try:
        payload = json.loads(raw_output)
    except (TypeError, ValueError):
        return None
    pending = [payload]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            for key, value in item.items():
                if str(key).lower() in ("tierid", "tier_id", "subscriptiontier", "subscription_tier", "planid", "plan_id"):
                    if isinstance(value, str) and value.strip() and len(value) <= 80:
                        return value.strip()
                if isinstance(value, (dict, list)):
                    pending.append(value)
        elif isinstance(item, list):
            pending.extend(item[:100])
    return None


def _normalize_token_usage(raw_usage: Any) -> Optional[dict[str, int]]:
    if not isinstance(raw_usage, dict):
        return None
    mapping = {
        "input_tokens": ("input_tokens", "inputTokens", "prompt_tokens", "promptTokens"),
        "output_tokens": ("output_tokens", "outputTokens", "completion_tokens", "completionTokens"),
        "thinking_tokens": ("thinking_tokens", "thinkingTokens"),
        "cache_read_tokens": ("cache_read_tokens", "cacheReadTokens", "cache_read_input_tokens"),
        "cached_tokens": ("cached_tokens", "cachedTokens"),
        "total_tokens": ("total_tokens", "totalTokens"),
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


def _extract_cid_from_obj(obj: Any) -> Optional[str]:
    if not isinstance(obj, dict):
        return None
    for cid_key in ("conversation_id", "conversationId", "session_id", "sessionId", "sessionID"):
        cid = obj.get(cid_key)
        if isinstance(cid, str) and cid.strip():
            return cid.strip()
    return None


def parse_agy_stream_json(stdout_text: str) -> AgyStreamResult:
    """Parse NDJSON output from agy --output-format stream-json."""
    result = AgyStreamResult()
    tool_steps: dict[int, str] = {}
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
            result.conversation_id = _extract_cid_from_obj(event)

        event_name = str(event.get("event") or "").lower()
        event_type = str(event.get("type") or "").lower()
        subtype = str(event.get("subtype") or "").lower()

        # Antigravity 1.5.24 protocol: {"event": "init"|"step_update"|"result", ...}
        if event_name == "init":
            init_payload = event.get("init")
            if result.conversation_id is None:
                result.conversation_id = _extract_cid_from_obj(init_payload)
            if isinstance(init_payload, dict):
                permission_mode = init_payload.get("permission_mode") or init_payload.get("permissionMode")
                if isinstance(permission_mode, str) and permission_mode.strip():
                    result.permission_mode = permission_mode.strip()
            continue

        if event_name == "step_update":
            step = event.get("step_update")
            if not isinstance(step, dict):
                result.malformed_events += 1
                continue
            if result.conversation_id is None:
                result.conversation_id = _extract_cid_from_obj(step)
            step_type = str(step.get("step_type") or "").lower()
            if step_type == "tool":
                step_index = step.get("step_index")
                state = str(step.get("state") or "").upper()
                tool_info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
                tool_name = step.get("tool_name") or tool_info.get("name")
                if isinstance(tool_name, str) and tool_name.strip() and tool_name.strip() not in result.tool_names:
                    result.tool_names.append(tool_name.strip())

                outcome = "active"
                if state in ("DENIED", "PERMISSION_DENIED") or tool_info.get("denied") is True or tool_info.get("permission_denied") is True:
                    outcome = "denied"
                elif state in ("ERROR", "FAILED") or tool_info.get("is_error") is True or bool(tool_info.get("error")):
                    outcome = "failed"
                elif state == "DONE":
                    outcome = "succeeded"

                if isinstance(step_index, int) and not isinstance(step_index, bool):
                    prev = tool_steps.get(step_index)
                    if prev is None:
                        result.tools_attempted += 1
                    if prev in (None, "active") and outcome != "active":
                        if outcome == "denied":
                            result.tools_denied += 1
                        elif outcome == "failed":
                            result.tools_failed += 1
                        elif outcome == "succeeded":
                            result.tools_succeeded += 1
                    tool_steps[step_index] = outcome
                else:
                    if outcome == "active":
                        result.tools_attempted += 1
                    else:
                        if result.tools_attempted == 0:
                            result.tools_attempted += 1
                        if outcome == "denied":
                            result.tools_denied += 1
                        elif outcome == "failed":
                            result.tools_failed += 1
                        elif outcome == "succeeded":
                            result.tools_succeeded += 1
            continue

        if event_name == "result":
            res_payload = event.get("result")
            if not isinstance(res_payload, dict):
                result.malformed_events += 1
                continue
            if result.conversation_id is None:
                result.conversation_id = _extract_cid_from_obj(res_payload)
            denied_actions = res_payload.get("denied_actions") or res_payload.get("deniedActions") or []
            if isinstance(denied_actions, list) and denied_actions:
                result.tools_attempted = max(result.tools_attempted, len(denied_actions))
                result.tools_denied = max(result.tools_denied, len(denied_actions))
                for action in denied_actions:
                    if isinstance(action, dict):
                        name = action.get("tool") or action.get("name") or action.get("type")
                        if isinstance(name, str) and name.strip() and name.strip() not in result.tool_names:
                            result.tool_names.append(name.strip()[:128])
            usage = _normalize_token_usage(res_payload.get("usage"))
            if usage is not None:
                result.token_usage = usage
            res_status = str(res_payload.get("status") or "").upper()
            response_text = res_payload.get("response")
            if isinstance(response_text, str) and response_text and not result.messages:
                result.messages.append(response_text)
            result.has_final_result = True
            if res_status != "SUCCESS":
                result.error_detected = True
                if _is_quota_error(res_payload) or _is_quota_error(event):
                    result.quota_exhausted = True
                    result.reset_at = result.reset_at or _extract_reset_at(res_payload) or _extract_reset_at(event)
                    result.error_code = "quota_exhausted"
                else:
                    result.error_code = str(res_payload.get("error_code") or res_payload.get("code") or "agy_result_error")
            continue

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
    *,
    workspace: Optional[str] = None,
) -> list[str]:
    """Construct the sandboxed agy CLI command without skipping permission review."""
    trusted_workspace = str(Path(workspace).expanduser()) if workspace is not None else str(Path(task.repository).resolve())
    session_settings = {
        "toolPermission": "proceed-in-sandbox",
        "enableTerminalSandbox": True,
        "allowNonWorkspaceAccess": False,
        "trustedWorkspaces": [trusted_workspace],
        "useG1Credits": False,
    }
    cmd = [binary, "--sandbox"]
    if authorization.mode == "read-only":
        if authorization.allow_tools:
            # Use the CLI's default permission behavior.
            # Read-only intent is not an enforced tool boundary.
            pass
        else:
            cmd.extend(["--mode", "plan"])
    elif authorization.mode == "workspace-write":
        cmd.extend(["--mode", "accept-edits"])
    cmd.extend(["--settings", json.dumps(session_settings, separators=(",", ":"))])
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


def require_qualified_identity_and_isolation():
    raise ContractError('Antigravity dispatch blocked: authenticated organization identity and credential isolation are unqualified; no allowance consumed')


class AntigravityAdapter(ProviderAdapter):
    """Provider adapter for the native Google Antigravity CLI (agy)."""

    def __init__(self, cap: ProviderCapability, *, transport: str = "print") -> None:
        if transport not in ("print", "acp"):
            raise ContractError("Antigravity transport must be print or acp")
        self._capability = cap
        self._transport = transport

    @property
    def capability(self) -> ProviderCapability:
        return self._capability

    def doctor(self, request: DoctorRequest) -> DoctorReport:
        if request.auth_profile in AUTH_PROFILE_ACCOUNTS:
            return self._remote_doctor(request)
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

        if allowance.status != "available":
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
            healthy=False,
            status="unhealthy",
            summary="CLI prerequisites found; dispatch blocked pending verified account identity and credential isolation",
            checks=tuple(checks),
            capability=self._capability.to_dict(),
            allowance=allowance.to_dict(),
            available_models=models,
        )

    def _remote_doctor(self, request: DoctorRequest) -> DoctorReport:
        checks: list[str] = []
        try:
            profile = load_remote_profile(request.auth_profile)
            checks.append("remote-profile-config-verified")
            probe_remote_identity(profile)
            checks.append("remote-ssh-identity-verified")
        except (ContractError, OSError, subprocess.SubprocessError) as exc:
            return DoctorReport(
                provider_id=self._capability.provider_id,
                healthy=False,
                status="unhealthy",
                summary=str(exc),
                checks=tuple(checks),
                capability=self._capability.to_dict(),
            )

        agy_version = "unknown"
        try:
            ver_proc = run_ssh_command(profile, '"$HOME/.local/bin/agy" --version', timeout=20)
            if ver_proc.returncode != 0:
                return DoctorReport(
                    provider_id=self._capability.provider_id,
                    healthy=False,
                    status="unhealthy",
                    summary=f"Remote agy binary check failed (exit {ver_proc.returncode})",
                    checks=tuple(checks),
                    capability=self._capability.to_dict(),
                )
            agy_version = ver_proc.stdout.decode("utf-8", errors="replace").strip() or "unknown"
            checks.append("remote-agy-version-verified")
        except (ContractError, OSError, subprocess.SubprocessError) as exc:
            return DoctorReport(
                provider_id=self._capability.provider_id,
                healthy=False,
                status="unhealthy",
                summary=f"Remote agy version check failed: {exc}",
                checks=tuple(checks),
                capability=self._capability.to_dict(),
            )

        allowance = AllowanceState(status="unknown", source="agy-usage")
        try:
            usage_proc = run_ssh_command(profile, '"$HOME/.local/bin/agy" usage --json', timeout=25)
            if usage_proc.returncode == 0:
                allowance = parse_agy_usage(usage_proc.stdout.decode("utf-8", errors="replace"))
                checks.append("agy-usage-checked")
            else:
                allowance = AllowanceState(status="unknown", source="agy-usage", remaining_hint=f"exit-{usage_proc.returncode}")
        except (ContractError, OSError, subprocess.SubprocessError):
            allowance = AllowanceState(status="unknown", source="agy-usage", remaining_hint="usage-check-failed")

        models: list[dict[str, Any]] = []
        try:
            models_proc = run_ssh_command(profile, '"$HOME/.local/bin/agy" models', timeout=25)
            if models_proc.returncode == 0:
                models = parse_agy_models(models_proc.stdout.decode("utf-8", errors="replace"))
                checks.append("agy-models-checked")
        except (ContractError, OSError, subprocess.SubprocessError):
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

        if allowance.status != "available":
            return DoctorReport(
                provider_id=self._capability.provider_id,
                healthy=False,
                status="unhealthy",
                summary="Antigravity quota is exhausted or unavailable",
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
                    summary=f"Requested model '{request.model}' was not found in remote agy models",
                    checks=tuple(checks),
                    capability=self._capability.to_dict(),
                    allowance=allowance.to_dict(),
                    available_models=models,
                )

        acct_label = profile.attested_account or "operator-attested"
        return DoctorReport(
            provider_id=self._capability.provider_id,
            healthy=True,
            status="ready",
            summary=(
                f"Remote Antigravity ({agy_version}) ready for profile '{profile.profile_id}' "
                f"({profile.linux_user}@{profile.host}; account={acct_label})"
            ),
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
        if task.auth_profile in AUTH_PROFILE_ACCOUNTS:
            if self._transport == "acp":
                return self._remote_execute_acp(task, authorization, eligibility)
            return self._remote_execute(task, authorization, eligibility)
        require_qualified_identity_and_isolation()
        if authorization.allow_production or authorization.mode not in ("read-only", "workspace-write"):
            raise ContractError(
                "Antigravity adapter only supports read-only or workspace-write authorization without production access"
            )

        run_id = str(uuid.uuid4())
        started_monotonic = time.monotonic()
        started_at = utc_now_iso()
        auth_profile = AuthProfile(
            profile_id=task.auth_profile,
            mechanism=self._capability.auth_mechanism,
            account_scope=None,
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

            if allowance.status != "available":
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
                    elif stream_result.tools_denied:
                        exit_code = 1
                        lifecycle_state = TaskLifecycleState.FAILED.value
                        error_code = "sandbox-denied-action"
                        diagnostic = "Antigravity denied one or more required actions"
                    elif stream_result.tools_failed:
                        exit_code = 1
                        lifecycle_state = TaskLifecycleState.FAILED.value
                        error_code = "tool-execution-failed"
                        diagnostic = "Antigravity reported one or more failed tools"
                    elif not any(message.strip() for message in messages):
                        exit_code = 1
                        lifecycle_state = TaskLifecycleState.FAILED.value
                        error_code = "empty-response"
                        diagnostic = "Antigravity completed without a nonempty response"
                    else:
                        exit_code = 0
                        lifecycle_state = TaskLifecycleState.COMPLETED.value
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
            workspace_evidence={"permission_mode": stream_result.permission_mode,
                                "requested_sandbox": True,
                                "trusted_workspace": str(Path(task.repository).resolve())},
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

    def _remote_execute_acp(
        self,
        task: TaskSpec,
        authorization: OperationalAuthorization,
        eligibility: EligibilityDecision,
    ) -> ExecutionOutcome:
        """Supervised ACP session over strict SSH with parent-owned recovery."""
        if authorization.allow_production or authorization.mode not in ("read-only", "workspace-write"):
            raise ContractError("Antigravity ACP supports only read-only/workspace-write and no production access")
        if not task.approve_disclosure:
            raise ContractError("Remote Antigravity disclosure requires explicit approval")
        if task.validation_commands:
            raise ContractError("ACP assignment validation must run through the separate parent validation runner")

        profile = load_remote_profile(task.auth_profile)
        probe_remote_identity(profile)
        run_id = str(uuid.uuid4())
        started = time.monotonic()
        started_at = utc_now_iso()
        auth_profile = AuthProfile(profile.profile_id, self._capability.auth_mechanism,
                                   profile.attested_account or f"linux:{profile.linux_user}")
        allowance = AllowanceState(status="unknown", source="agy-usage")
        exit_code, child_exit_code = 1, None
        lifecycle_state = TaskLifecycleState.FAILED.value
        error_code: Optional[str] = None
        diagnostic: Optional[str] = None
        messages: list[str] = []
        acp_result = None
        remote_rel: Optional[str] = None
        process: Optional[subprocess.Popen[bytes]] = None
        stderr_capture = bytearray()
        evidence: dict[str, Any] = {"remote_host": profile.host, "remote_user": profile.linux_user,
                                    "attested_account": profile.attested_account,
                                    "transport": "acp-v1-stdio", "os_isolation": "not-qualified-for-unattended-tools"}

        try:
            version = run_ssh_command(profile, '"$HOME/.local/bin/agy" --version', timeout=20)
            if version.returncode != 0:
                raise ContractError("Remote Antigravity version check failed")
            evidence["remote_agy_version"] = version.stdout.decode("utf-8", "replace").strip()
            usage = run_ssh_command(profile, '"$HOME/.local/bin/agy" usage --json', timeout=25)
            usage_text = usage.stdout.decode("utf-8", "replace")
            if usage.returncode == 0:
                allowance = parse_agy_usage(usage_text)
            evidence["allowance_observation"] = allowance.to_dict()
            evidence["provider_tier"] = parse_agy_tier(usage_text) or "unknown"
            inventory = run_ssh_command(profile, '"$HOME/.local/bin/agy" models', timeout=25)
            models = parse_agy_models(inventory.stdout.decode("utf-8", "replace")) if inventory.returncode == 0 else []
            evidence["available_models"] = models
            if allowance.status != "available":
                lifecycle_state = TaskLifecycleState.QUOTA_EXHAUSTED.value
                error_code, diagnostic = "quota_unavailable", "Antigravity allowance is unavailable before ACP dispatch"
            elif not any(item.get("name") == task.model.name for item in models):
                error_code, diagnostic = "model_identity_mismatch", "Requested Antigravity model is absent from the authenticated catalog"
            else:
                run = safe_directory(Path.home() / "Library/Application Support/RootedOps/MacAI/runs") / run_id
                run.mkdir(mode=0o700)
                work, returned = run / "workspace", run / "returned_workspace"
                work.mkdir(mode=0o700)
                returned.mkdir(mode=0o700)
                if task.scopes:
                    export_source(Path(task.repository), work, task.scopes)
                before = file_inventory(work)
                evidence.update(exported_files=sorted(before), returned_workspace=str(returned))
                remote_rel = prepare_remote_workspace(profile, run_id, work)
                evidence["remote_workspace"] = remote_rel
                home = run_ssh_command(profile, 'printf "%s\\n" "$HOME"', timeout=15)
                remote_home = home.stdout.decode("utf-8", "strict").strip()
                expected_home = "/root" if profile.linux_user == "root" else f"/home/{profile.linux_user}"
                if home.returncode != 0 or remote_home != expected_home:
                    raise ContractError("Could not resolve the authenticated remote home directory")
                remote_cwd = str(Path(remote_home) / remote_rel / "workspace")
                process = start_remote_acp(profile)

                def drain_stderr():
                    if process is None or process.stderr is None:
                        return
                    while True:
                        data = process.stderr.read(4096)
                        if not data:
                            return
                        if len(stderr_capture) < 256_000:
                            stderr_capture.extend(data[:256_000 - len(stderr_capture)])

                stderr_thread = threading.Thread(target=drain_stderr, name="rootedops-agy-acp-stderr", daemon=True)
                stderr_thread.start()
                transport = ACPTransport(process)

                def operator_approval(request: dict[str, Any]) -> bool:
                    if not authorization.allow_tools or not sys.stdin.isatty():
                        return False
                    details = json.dumps(request.get("tool_call", {}), ensure_ascii=True, indent=2)
                    print("Antigravity requested this exact operation:\n" + details, file=sys.stderr)
                    try:
                        return input("Approve this single ACP operation? Type yes: ").strip() == "yes"
                    except (EOFError, OSError):
                        return False

                client = ACPClient(transport, approval=operator_approval,
                                   allow_tools=authorization.allow_tools and sys.stdin.isatty())
                try:
                    acp_result = client.run(cwd=remote_cwd, prompt=task.prompt,
                                            model=task.model.name, timeout_seconds=task.timeout_seconds)
                except TimeoutError:
                    client.cancel()
                    raise
                finally:
                    transport.close()
                messages = list(acp_result.messages)
                for result_item in acp_result.tool_outcomes:
                    for key in ("content", "stdout", "output"):
                        value = result_item.get(key)
                        if isinstance(value, str) and value.strip():
                            messages.append(value)
                evidence["acp_session_id"] = acp_result.session_id
                evidence["selected_model"] = acp_result.model
                evidence["acp_agent_capabilities"] = acp_result.agent_capabilities
                evidence["acp_config_options"] = acp_result.config_options
                evidence["reported_context_tokens"] = acp_result.reported_context_tokens
                evidence["tool_outcomes"] = acp_result.tool_outcomes
                evidence["acp_events_path"] = str(run / "acp-events.json")
                atomic_private(run / "acp-events.json", json.dumps(acp_result.events, indent=2))
                if messages:
                    atomic_private(run / "findings.txt", "\n".join(messages))
                    evidence["findings_path"] = str(run / "findings.txt")
                stream_result = AgyStreamResult(
                    conversation_id=acp_result.session_id, messages=messages,
                    tools_attempted=acp_result.tools_attempted,
                    tools_succeeded=acp_result.tools_succeeded,
                    tools_failed=acp_result.tools_failed, tools_denied=acp_result.tools_denied,
                    tool_names=[str(item.get("name")) for item in acp_result.events
                                if item.get("type") == "tool" and item.get("name")],
                    token_usage=acp_result.token_usage, has_final_result=acp_result.stop_reason == "end_turn",
                    error_detected=bool(acp_result.error), error_code=acp_result.error,
                    permission_mode="acp-supervised-per-operation")
                if process.stdin:
                    process.stdin.close()
                try:
                    child_exit_code = process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    stop_remote_acp(process)
                    child_exit_code = process.returncode
                stderr_thread.join(timeout=1)
                evidence["remote_client_diagnostics"] = private_diagnostics(
                    run, "remote-agy-acp", subprocess.CompletedProcess(
                        ["ssh", "agy", "acp"], child_exit_code or 0,
                        stdout=json.dumps(acp_result.events).encode(), stderr=bytes(stderr_capture)),
                    sensitive=(task.prompt,))

                if not stream_result.has_final_result:
                    error_code, diagnostic = "missing-final-result", "ACP prompt ended without end_turn"
                elif child_exit_code not in (0, None):
                    error_code, diagnostic = "remote-process-failed", "Antigravity ACP exited unsuccessfully"
                elif stream_result.tools_denied:
                    error_code, diagnostic = "permission-denied", "An ACP operation was rejected or cancelled"
                elif stream_result.tools_failed or any(item.get("exit_code", 0) != 0 for item in acp_result.tool_outcomes):
                    error_code, diagnostic = "tool-execution-failed", "An ACP tool reported a failed result"
                elif acp_result.error:
                    error_code, diagnostic = acp_result.error, "ACP did not return a complete, usable result"
                else:
                    exit_code, lifecycle_state = 0, TaskLifecycleState.COMPLETED.value
                try:
                    retrieve_remote_workspace(profile, remote_rel, returned)
                    after = file_inventory(returned)
                    evidence["changed_files"] = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
                except (ContractError, OSError, subprocess.SubprocessError):
                    evidence["inspection_failed"] = True
                    exit_code, lifecycle_state = 1, TaskLifecycleState.FAILED.value
                    error_code, diagnostic = "artifact-retrieval-failed", "ACP artifacts were not recovered; remote workspace retained"
                evidence["remote_retained"] = True
        except subprocess.TimeoutExpired:
            exit_code, lifecycle_state = 124, TaskLifecycleState.INTERRUPTED.value
            error_code, diagnostic = "timeout_expired", "Antigravity ACP exceeded its task deadline"
        except KeyboardInterrupt:
            exit_code, lifecycle_state = 130, TaskLifecycleState.INTERRUPTED.value
            error_code, diagnostic = "keyboard_interrupt", "Antigravity ACP was interrupted by the operator"
        except (ACPError, ContractError, OSError, subprocess.SubprocessError, ValueError) as exc:
            exit_code, lifecycle_state = 1, TaskLifecycleState.FAILED.value
            error_code = "acp-execution-error"
            diagnostic = str(exc)[:300]
        finally:
            if process is not None:
                if process.poll() is None:
                    stop_remote_acp(process)
                if remote_rel:
                    evidence["remote_retained"] = True
                    evidence["remote_cleanup"] = "retained-for-explicit-reconciliation"

        duration = round((time.monotonic() - started) * 1000)
        acp_usage = acp_result.token_usage if acp_result else None
        acp_session = acp_result.session_id if acp_result else None
        receipt = ExecutionReceipt(
            run_id=run_id, task_id=task.task_id, execution_agent=self._capability.execution_agent,
            inference_provider=self._capability.inference_provider,
            model=ModelSpec(name=task.model.name, digest=task.model.digest, context_budget=task.model.context_budget),
            auth_profile=auth_profile, eligibility=eligibility.to_dict(), execution_location="remote-linode",
            allowance=allowance, authorization=authorization, lifecycle_state=lifecycle_state,
            started_at=started_at, repository=task.repository, backend_session_id=acp_session,
            continuation_id=task.continuation_id, child_exit_code=child_exit_code, exit_code=exit_code,
            duration_ms=duration, timeout_seconds=task.timeout_seconds, error_code=error_code,
            tool_status=stream_result.tool_status_dict() if acp_result else None,
            token_usage=acp_usage, workspace_evidence=evidence)
        continuation = None
        if lifecycle_state in (TaskLifecycleState.INTERRUPTED.value, TaskLifecycleState.QUOTA_EXHAUSTED.value) or (
                lifecycle_state == TaskLifecycleState.FAILED.value and acp_session):
            git_info = collect_git_worktree_identity(Path(task.repository))
            continuation = ContinuationRecord(
                continuation_id=str(uuid.uuid4()), task_id=task.task_id, source_run_id=run_id,
                lifecycle_state=lifecycle_state, provider_id=self._capability.provider_id,
                execution_agent=self._capability.execution_agent, model=task.model.name,
                beneficiary=eligibility.beneficiary, git_revision=git_info["git_revision"],
                git_branch=git_info["git_branch"], worktree_path=str(evidence.get("returned_workspace", "")),
                worktree_dirty=bool(evidence.get("changed_files")),
                validation_results=[ValidationOutcome(check="antigravity-acp", status="failed", summary=diagnostic)],
                outstanding_requirements=["Review recovered ACP workspace and permission/tool evidence before continuing"],
                backend_session_id=acp_session)
        return ExecutionOutcome(exit_code=exit_code, receipt=receipt, messages=messages,
                                continuation=continuation, diagnostic=diagnostic)

    def _remote_execute(
        self,
        task: TaskSpec,
        authorization: OperationalAuthorization,
        eligibility: EligibilityDecision,
    ) -> ExecutionOutcome:
        if authorization.allow_production or authorization.mode not in ("read-only", "workspace-write"):
            raise ContractError(
                "Antigravity adapter only supports read-only or workspace-write authorization without production access"
            )
        if not task.approve_disclosure:
            raise ContractError(
                "Remote Antigravity disclosure requires --approve-disclosure for prompt and any exported files"
            )

        profile = load_remote_profile(task.auth_profile)
        probe_remote_identity(profile)

        run_id = str(uuid.uuid4())
        started_monotonic = time.monotonic()
        started_at = utc_now_iso()
        auth_profile = AuthProfile(
            profile_id=profile.profile_id,
            mechanism=self._capability.auth_mechanism,
            account_scope=profile.attested_account or f"linux:{profile.linux_user}",
        )
        allowance = AllowanceState(status="unknown", source="agy-usage")
        exit_code = 1
        child_exit_code: Optional[int] = None
        messages: list[str] = []
        lifecycle_state = TaskLifecycleState.FAILED.value
        error_code: Optional[str] = None
        diagnostic: Optional[str] = None
        stream_result = AgyStreamResult()
        evidence: dict[str, Any] = {
            "remote_host": profile.host,
            "remote_user": profile.linux_user,
            "attested_account": profile.attested_account,
        }

        ver_proc = run_ssh_command(profile, '"$HOME/.local/bin/agy" --version', timeout=20)
        if ver_proc.returncode != 0:
            raise ContractError(f"Remote agy binary check failed (exit {ver_proc.returncode})")
        evidence["remote_agy_version"] = ver_proc.stdout.decode("utf-8", errors="replace").strip()

        try:
            usage_proc = run_ssh_command(profile, '"$HOME/.local/bin/agy" usage --json', timeout=25)
            if usage_proc.returncode == 0:
                allowance = parse_agy_usage(usage_proc.stdout.decode("utf-8", errors="replace"))
        except (ContractError, OSError, subprocess.SubprocessError):
            allowance = AllowanceState(status="unknown", source="agy-usage", remaining_hint="usage-check-failed")

        run = safe_directory(Path.home() / "Library/Application Support/RootedOps/MacAI/runs") / run_id
        run.mkdir(mode=0o700)
        work = run / "workspace"
        returned_work = run / "returned_workspace"
        work.mkdir(mode=0o700)
        returned_work.mkdir(mode=0o700)
        if task.scopes:
            export_source(Path(task.repository), work, task.scopes)
        before = file_inventory(work)
        evidence["exported_files"] = sorted(before)
        evidence["returned_workspace"] = str(returned_work)

        if allowance.status != "available":
            lifecycle_state = TaskLifecycleState.QUOTA_EXHAUSTED.value
            error_code = "quota_exhausted"
            diagnostic = "Antigravity quota is exhausted or unavailable before dispatch"
        else:
            remote_rel: Optional[str] = None
            try:
                remote_rel = prepare_remote_workspace(profile, run_id, work)
                evidence["remote_workspace"] = remote_rel
                agy_args = build_agy_command("__AGY_BIN__", task, authorization,
                                             workspace="__ROOTEDOPS_ASSIGNMENT_WORKSPACE__")
                # Replace -p <prompt> with stdin-supplied prompt inside remote python wrapper
                prompt_idx = agy_args.index("-p")
                args_without_prompt = agy_args[:prompt_idx] + agy_args[prompt_idx + 2 :]
                args_b64 = base64.b64encode(json.dumps(args_without_prompt).encode("utf-8")).decode("ascii")
                prompt_b64 = base64.b64encode(task.prompt.encode("utf-8")).decode("ascii")
                quoted_rel = shlex.quote(remote_rel)
                py_runner = (
                    "import base64,json,os,subprocess,sys;"
                    "rel=sys.argv[1];"
                    "home=os.environ['HOME'];"
                    "run_dir=os.path.join(home,rel);"
                    "workspace=os.path.join(run_dir,'workspace');"
                    "pid_file=os.path.join(run_dir,'state','agent.pid');"
                    "open(pid_file,'w').write(str(os.getpid()));"
                    "args=json.loads(base64.b64decode(sys.argv[2]));"
                    "args=[a.replace('__ROOTEDOPS_ASSIGNMENT_WORKSPACE__',workspace) if isinstance(a,str) else a for a in args];"
                    "args[0]=os.path.join(home,'.local','bin','agy');"
                    "prompt=base64.b64decode(sys.stdin.read()).decode('utf-8');"
                    "args.extend(['-p',prompt]);"
                    "env={'HOME':home,'PATH':os.path.join(home,'.local','bin')+':/usr/bin:/bin','TMPDIR':os.path.join(run_dir,'state')};"
                    "p=subprocess.run(args,cwd=os.path.join(run_dir,'workspace'),env=env,stdin=subprocess.DEVNULL);"
                    "sys.exit(p.returncode)"
                )
                remote_cmd = (
                    f"python3 -c {shlex.quote(py_runner)} {quoted_rel} {shlex.quote(args_b64)}"
                )
                proc = run_ssh_command(
                    profile,
                    remote_cmd,
                    stdin_bytes=prompt_b64.encode("ascii"),
                    timeout=task.timeout_seconds + 15,
                )
                child_exit_code = proc.returncode
                evidence["client_diagnostics"] = private_diagnostics(
                    run, "remote-agy", proc, sensitive=(task.prompt,)
                )
                stdout_text = proc.stdout.decode("utf-8", errors="replace")
                stream_result = parse_agy_stream_json(stdout_text)
                messages = stream_result.messages

                if stream_result.quota_exhausted:
                    exit_code = proc.returncode or 1
                    lifecycle_state = TaskLifecycleState.QUOTA_EXHAUSTED.value
                    error_code = "quota_exhausted"
                    diagnostic = "Antigravity quota exhausted during remote execution"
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
                    diagnostic = f"Remote Antigravity failed ({error_code})"
                elif stream_result.tools_denied:
                    exit_code = 1
                    lifecycle_state = TaskLifecycleState.FAILED.value
                    error_code = "sandbox-denied-action"
                    diagnostic = "Remote Antigravity denied one or more required actions"
                elif stream_result.tools_failed:
                    exit_code = 1
                    lifecycle_state = TaskLifecycleState.FAILED.value
                    error_code = "tool-execution-failed"
                    diagnostic = "Remote Antigravity reported one or more failed tools"
                elif not any(message.strip() for message in messages):
                    exit_code = 1
                    lifecycle_state = TaskLifecycleState.FAILED.value
                    error_code = "empty-response"
                    diagnostic = "Remote Antigravity completed without a nonempty response"
                else:
                    exit_code = 0
                    lifecycle_state = TaskLifecycleState.COMPLETED.value

                if exit_code == 0 and task.validation_commands:
                    validations = [
                        run_remote_validation(profile, remote_rel, cmd, timeout=min(120, task.timeout_seconds))
                        for cmd in task.validation_commands
                    ]
                    evidence["validations"] = validations
                    if any(v["exit_code"] != 0 for v in validations):
                        exit_code = 1
                        lifecycle_state = TaskLifecycleState.FAILED.value
                        error_code = "independent-validation"
                        diagnostic = "Independent validation failed in remote workspace"

                try:
                    retrieve_remote_workspace(profile, remote_rel, returned_work)
                    after = file_inventory(returned_work)
                    evidence["changed_files"] = sorted(
                        k for k in set(before) | set(after) if before.get(k) != after.get(k)
                    )
                except (ContractError, OSError, subprocess.SubprocessError):
                    evidence["inspection_failed"] = True
                    exit_code = 1
                    lifecycle_state = TaskLifecycleState.FAILED.value
                    error_code = "artifact-retrieval-failed"
                    diagnostic = "Remote artifacts not recovered; remote workspace retained"

                if messages:
                    atomic_private(run / "findings.txt", "\n".join(messages))
                    evidence["findings_path"] = str(run / "findings.txt")
            except subprocess.TimeoutExpired:
                exit_code = 124
                lifecycle_state = TaskLifecycleState.INTERRUPTED.value
                error_code = "timeout_expired"
                diagnostic = "Remote Antigravity exceeded its execution deadline"
            except KeyboardInterrupt:
                exit_code = 130
                lifecycle_state = TaskLifecycleState.INTERRUPTED.value
                error_code = "keyboard_interrupt"
                diagnostic = "Interrupted by operator"
            except (ContractError, OSError, subprocess.SubprocessError) as exc:
                exit_code = 1
                lifecycle_state = TaskLifecycleState.FAILED.value
                error_code = "remote_execution_error"
                diagnostic = str(exc)
            finally:
                if remote_rel is not None:
                    # Keep the remote workspace and logs until explicit operator reconciliation.
                    # Do not signal a process using an agent-writable PID file.
                    evidence["remote_retained"] = True
                    evidence["remote_cleanup"] = "explicit-operator-review-required"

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
            execution_location="remote-linode",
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
            workspace_evidence=evidence,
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
                worktree_path=str(returned_work),
                worktree_dirty=bool(evidence.get("changed_files")),
                completed_work=[],
                validation_results=[
                    ValidationOutcome(
                        check="antigravity-remote-run",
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
