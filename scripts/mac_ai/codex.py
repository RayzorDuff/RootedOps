"""Native ChatGPT Codex contract and SSH-based remote execution adapter.

Local dispatch remains blocked. Remote execution over strict SSH requires an
explicit authentication profile (edanks, dank, rooted), verified remote Linux
identity, exact Codex CLI version (0.174.0), and explicit --allow-unknown-allowance
because Codex exposes no supported quota interface.
"""

import base64
from dataclasses import dataclass, field
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import time
from typing import Any, Optional
import uuid

import ollama_handoff

from .continuation import ContinuationRecord, ValidationOutcome, collect_git_worktree_identity
from .eligibility import AUTH_PROFILE_ACCOUNTS, EligibilityDecision
from .lifecycle import TaskLifecycleState
from .providers import DoctorReport, DoctorRequest, ExecutionOutcome, ProviderAdapter, ProviderCapability
from .remote import (
    build_remote_supervisor,
    load_remote_profile,
    prepare_remote_workspace,
    probe_remote_identity,
    probe_remote_bubblewrap,
    retrieve_remote_logs,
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

EXPECTED_CODEX_VERSION = "codex-cli 0.174.0"


@dataclass
class CodexStreamResult:
    """Structured summary of a codex exec --json run."""

    session_id: Optional[str] = None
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
    malformed_events: int = 0

    def tool_status_dict(self) -> dict[str, Any]:
        return {
            "attempted": self.tools_attempted,
            "succeeded": self.tools_succeeded,
            "failed": self.tools_failed,
            "denied": self.tools_denied,
            "tools": list(self.tool_names),
        }


def build_codex_command(binary: str, task: TaskSpec, *, workdir: Optional[str] = None) -> list[str]:
    """Construct the codex exec command with explicit sandbox and stdin prompt."""
    sandbox_mode = "workspace-write" if task.authorization.mode == "workspace-write" else "read-only"
    cmd = [
        binary,
        "--ask-for-approval", "never",
        "exec",
        "--config", 'approval_policy="never"',
        "--json",
        "--ephemeral",
        "--skip-git-repo-check",
        "--sandbox",
        sandbox_mode,
        "-C",
        workdir or task.repository,
    ]
    # `native-default` is a selection policy, not an asserted model identity.
    # Omit --model so Codex 0.174.0 selects the default supported by this login.
    if task.model.name != "native-default":
        cmd.extend(["--model", task.model.name])
    cmd.append("-")
    return cmd


def parse_codex_json_events(stdout_text: str) -> CodexStreamResult:
    """Parse Codex CLI --json JSONL events into a structured CodexStreamResult."""
    result = CodexStreamResult()
    for raw_line in stdout_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            result.malformed_events += 1
            continue
        if not isinstance(event, dict):
            result.malformed_events += 1
            continue

        etype = event.get("type")
        if etype in ("thread.started", "session.started", "session"):
            tid = event.get("thread_id") or event.get("session_id") or event.get("id")
            if isinstance(tid, str) and tid.strip():
                result.session_id = tid.strip()
        elif etype == "item.completed":
            item = event.get("item")
            if isinstance(item, dict):
                itype = item.get("type")
                if itype == "agent_message":
                    text = item.get("text")
                    if isinstance(text, str) and text.strip():
                        result.messages.append(text.strip())
                elif itype in ("command_execution", "file_change", "mcp_tool_call", "tool_call"):
                    result.tools_attempted += 1
                    name = item.get("command") or item.get("tool") or itype
                    if isinstance(name, str) and name not in result.tool_names:
                        result.tool_names.append(name[:64])
                    status = str(item.get("status", "")).lower()
                    exit_code = item.get("exit_code")
                    if status in ("failed", "error") or (isinstance(exit_code, int) and exit_code != 0):
                        result.tools_failed += 1
                    elif status == "denied":
                        result.tools_denied += 1
                    else:
                        result.tools_succeeded += 1
        elif etype == "turn.completed":
            result.has_final_result = True
            usage = event.get("usage")
            if isinstance(usage, dict):
                normalized: dict[str, int] = {}
                for k in ("input_tokens", "output_tokens", "cached_input_tokens"):
                    if isinstance(usage.get(k), int):
                        normalized[k] = usage[k]
                if normalized:
                    result.token_usage = normalized
        elif etype in ("turn.failed", "error"):
            result.error_detected = True
            err_obj = event.get("error") if isinstance(event.get("error"), dict) else event
            msg = str(err_obj.get("message") or err_obj.get("code") or "").lower()
            if "rate" in msg or "429" in msg:
                result.error_code = "provider_rate_limited"
            elif "quota" in msg or "usage_limit" in msg:
                result.error_code = "quota_exhausted"
            elif "auth" in msg or "401" in msg or "unauthorized" in msg:
                result.error_code = "provider_authentication_required"
            elif "model" in msg and ("not supported" in msg or "unsupported" in msg):
                result.error_code = "model_incompatibility"
            else:
                result.error_code = str(err_obj.get("code") or "codex_error")
    return result


class NativeCodexAdapter(ProviderAdapter):
    """Provider adapter for OpenAI Codex CLI (local blocked; remote SSH supported)."""

    def __init__(self, capability: ProviderCapability) -> None:
        self._capability = capability

    @property
    def capability(self) -> ProviderCapability:
        return self._capability

    def doctor(self, request: DoctorRequest) -> DoctorReport:
        if request.auth_profile in AUTH_PROFILE_ACCOUNTS:
            return self._remote_doctor(request)
        binary = shutil.which("codex")
        authenticated = False
        if binary:
            try:
                proc = subprocess.run([binary, "login", "status"], capture_output=True, text=True, timeout=10)
                authenticated = proc.returncode == 0 and "ChatGPT" in proc.stdout + proc.stderr
            except (OSError, subprocess.TimeoutExpired):
                pass
        return DoctorReport(
            self.capability.provider_id,
            False,
            "unhealthy",
            "ChatGPT auth observed; local dispatch blocked (select remote --auth-profile)"
            if authenticated
            else "ChatGPT auth not verified",
            checks=("dispatch-blocked-native-credential-isolation-unqualified",),
            capability=self._capability.to_dict(),
            allowance=AllowanceState("unknown", "no-supported-quota-interface-verified").to_dict(),
        )

    def _remote_doctor(self, request: DoctorRequest) -> DoctorReport:
        checks: list[str] = []
        allowance = AllowanceState("unknown", "no-supported-quota-interface-verified")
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
                allowance=allowance.to_dict(),
            )

        try:
            ver_proc = run_ssh_command(profile, '"$HOME/.local/bin/codex" --version', timeout=20)
            ver_text = ver_proc.stdout.decode("utf-8", errors="replace").strip()
            if ver_proc.returncode != 0 or ver_text != EXPECTED_CODEX_VERSION:
                return DoctorReport(
                    provider_id=self._capability.provider_id,
                    healthy=False,
                    status="unhealthy",
                    summary=f"Expected remote {EXPECTED_CODEX_VERSION}, got '{ver_text}' (exit {ver_proc.returncode})",
                    checks=tuple(checks),
                    capability=self._capability.to_dict(),
                    allowance=allowance.to_dict(),
                )
            checks.append("remote-codex-version-verified")
        except (ContractError, OSError, subprocess.SubprocessError) as exc:
            return DoctorReport(
                provider_id=self._capability.provider_id,
                healthy=False,
                status="unhealthy",
                summary=f"Remote codex version check failed: {exc}",
                checks=tuple(checks),
                capability=self._capability.to_dict(),
                allowance=allowance.to_dict(),
            )

        try:
            login_proc = run_ssh_command(profile, '"$HOME/.local/bin/codex" login status', timeout=20)
            login_text = (login_proc.stdout + login_proc.stderr).decode("utf-8", errors="replace")
            if login_proc.returncode != 0 or "ChatGPT" not in login_text:
                return DoctorReport(
                    provider_id=self._capability.provider_id,
                    healthy=False,
                    status="unhealthy",
                    summary="Remote Codex ChatGPT authentication not verified",
                    checks=tuple(checks),
                    capability=self._capability.to_dict(),
                    allowance=allowance.to_dict(),
                )
            checks.append("remote-codex-auth-verified")
        except (ContractError, OSError, subprocess.SubprocessError) as exc:
            return DoctorReport(
                provider_id=self._capability.provider_id,
                healthy=False,
                status="unhealthy",
                summary=f"Remote codex login status check failed: {exc}",
                checks=tuple(checks),
                capability=self._capability.to_dict(),
                allowance=allowance.to_dict(),
            )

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
            )

        acct_label = profile.attested_account or "operator-attested"
        return DoctorReport(
            provider_id=self._capability.provider_id,
            healthy=True,
            status="ready",
            summary=(
                f"Remote {EXPECTED_CODEX_VERSION} ready for profile '{profile.profile_id}' "
                f"({profile.linux_user}@{profile.host}; account={acct_label}; quota=unknown)"
            ),
            checks=tuple(checks),
            capability=self._capability.to_dict(),
            allowance=allowance.to_dict(),
        )

    def execute(
        self,
        task: TaskSpec,
        authorization: OperationalAuthorization,
        eligibility: EligibilityDecision,
    ) -> ExecutionOutcome:
        if task is None or getattr(task, "auth_profile", "default") not in AUTH_PROFILE_ACCOUNTS:
            raise ContractError(
                "Native Codex dispatch blocked: select an explicit remote --auth-profile (edanks, dank, rooted)"
            )
        if not eligibility.eligible:
            raise ContractError(eligibility.reason)
        if authorization.allow_production or authorization.mode not in ("read-only", "workspace-write"):
            raise ContractError(
                "Codex adapter only supports read-only or workspace-write authorization without production access"
            )
        if not task.approve_disclosure:
            raise ContractError(
                "Remote Codex disclosure requires --approve-disclosure for prompt and any exported files"
            )
        if not task.allow_unknown_allowance:
            raise ContractError(
                "Codex exposes no supported quota interface; pass --allow-unknown-allowance to authorize dispatch"
            )

        profile = load_remote_profile(task.auth_profile)
        probe_remote_identity(profile)
        probe_remote_bubblewrap(profile)

        ver_proc = run_ssh_command(profile, '"$HOME/.local/bin/codex" --version', timeout=20)
        ver_text = ver_proc.stdout.decode("utf-8", errors="replace").strip()
        if ver_proc.returncode != 0 or ver_text != EXPECTED_CODEX_VERSION:
            raise ContractError(f"Expected remote {EXPECTED_CODEX_VERSION}, got '{ver_text}'")

        login_proc = run_ssh_command(profile, '"$HOME/.local/bin/codex" login status', timeout=20)
        login_text = (login_proc.stdout + login_proc.stderr).decode("utf-8", errors="replace")
        if login_proc.returncode != 0 or "ChatGPT" not in login_text:
            raise ContractError("Remote Codex ChatGPT authentication not verified")

        run_id = str(uuid.uuid4())
        started_monotonic = time.monotonic()
        started_at = utc_now_iso()
        auth_profile = AuthProfile(
            profile_id=profile.profile_id,
            mechanism=self._capability.auth_mechanism,
            account_scope=profile.attested_account or f"linux:{profile.linux_user}",
        )
        allowance = AllowanceState("unknown", "no-supported-quota-interface-verified")
        exit_code = 1
        child_exit_code: Optional[int] = None
        messages: list[str] = []
        lifecycle_state = TaskLifecycleState.FAILED.value
        error_code: Optional[str] = None
        diagnostic: Optional[str] = None
        stream_result = CodexStreamResult()
        evidence: dict[str, Any] = {
            "remote_host": profile.host,
            "remote_user": profile.linux_user,
            "attested_account": profile.attested_account,
            "remote_codex_version": ver_text,
            "requested_model": task.model.name,
            "model_selection": "native-default" if task.model.name == "native-default" else "explicit",
            "actual_model": None,
            "approval_policy": "never",
            "sandbox_mode": "workspace-write" if task.authorization.mode == "workspace-write" else "read-only",
        }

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

        remote_rel: Optional[str] = None
        workspace_retrieved = False
        try:
            remote_rel = prepare_remote_workspace(profile, run_id, work)
            evidence["remote_workspace"] = remote_rel
            codex_args = build_codex_command("__CODEX_BIN__", task, workdir="__WORKDIR__")
            remote_cmd = build_remote_supervisor("codex", remote_rel, codex_args, task.timeout_seconds)
            proc = run_ssh_command(
                profile,
                remote_cmd,
                stdin_bytes=task.prompt.encode("utf-8"),
                timeout=task.timeout_seconds + 15,
            )
            child_exit_code = proc.returncode
            evidence["client_diagnostics"] = private_diagnostics(
                run, "remote-codex", proc, sensitive=(task.prompt,)
            )
            stdout_text = proc.stdout.decode("utf-8", errors="replace")
            stream_result = parse_codex_json_events(stdout_text)
            if proc.returncode == 124:
                exit_code = 124
                lifecycle_state = TaskLifecycleState.INTERRUPTED.value
                error_code = "timeout_expired"
                diagnostic = "Remote Codex exceeded its server-side execution deadline"
            elif proc.returncode == 130:
                exit_code = 130
                lifecycle_state = TaskLifecycleState.INTERRUPTED.value
                error_code = "remote_cancelled"
                diagnostic = "Remote Codex supervisor cancelled its process group"
            elif proc.returncode == 125:
                exit_code = 1
                lifecycle_state = TaskLifecycleState.FAILED.value
                error_code = "output_limit_exceeded"
                diagnostic = "Remote Codex exceeded its bounded stdout or stderr limit"
            messages = stream_result.messages

            if proc.returncode in (124, 130, 125):
                pass
            elif getattr(proc, "stdout_truncated", False) or getattr(proc, "stderr_truncated", False):
                exit_code = 1
                lifecycle_state = TaskLifecycleState.FAILED.value
                error_code = "output_limit_exceeded"
                diagnostic = "Remote Codex output exceeded the bounded capture limit"
            elif stream_result.malformed_events > 0:
                exit_code = 1
                lifecycle_state = TaskLifecycleState.FAILED.value
                error_code = "malformed_stream"
                diagnostic = f"Codex emitted {stream_result.malformed_events} malformed JSON event(s)"
            elif stream_result.error_detected:
                exit_code = proc.returncode or 1
                error_code = stream_result.error_code or f"child_exit_{proc.returncode}"
                lifecycle_state = (
                    TaskLifecycleState.QUOTA_EXHAUSTED.value
                    if error_code == "quota_exhausted"
                    else TaskLifecycleState.FAILED.value
                )
                diagnostic = f"Remote Codex failed ({error_code})"
            elif not stream_result.has_final_result:
                exit_code = proc.returncode or 1
                lifecycle_state = TaskLifecycleState.FAILED.value
                error_code = "missing_final_result"
                diagnostic = "Codex stream ended without a turn.completed event"
            elif proc.returncode != 0:
                exit_code = proc.returncode
                lifecycle_state = TaskLifecycleState.FAILED.value
                error_code = f"child_exit_{proc.returncode}"
                diagnostic = f"Remote Codex failed with exit status {proc.returncode}"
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
                workspace_retrieved = True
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
            diagnostic = "Remote Codex exceeded its execution deadline"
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
                # Recovery is attempted on success, failure, deadline, and interruption.
                if not workspace_retrieved:
                    try:
                        retrieve_remote_workspace(profile, remote_rel, returned_work)
                        after = file_inventory(returned_work)
                        evidence["changed_files"] = sorted(
                            k for k in set(before) | set(after) if before.get(k) != after.get(k)
                        )
                        workspace_retrieved = True
                    except (ContractError, OSError, subprocess.SubprocessError):
                        evidence["inspection_failed"] = True
                logs = run / "remote_logs"
                logs.mkdir(mode=0o700, exist_ok=True)
                try:
                    retrieve_remote_logs(profile, remote_rel, logs)
                    evidence["remote_logs"] = str(logs)
                except (ContractError, OSError, subprocess.SubprocessError):
                    evidence["remote_logs_retrieval_failed"] = True
                if evidence.get("inspection_failed") or evidence.get("remote_logs_retrieval_failed"):
                    exit_code = 1
                    lifecycle_state = TaskLifecycleState.FAILED.value
                    error_code = "artifact-retrieval-failed"
                    diagnostic = "Remote artifacts not fully recovered; remote workspace retained"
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
            backend_session_id=stream_result.session_id,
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
            lifecycle_state == TaskLifecycleState.FAILED.value and stream_result.session_id is not None
        ):
            git_info = collect_git_worktree_identity(Path(task.repository))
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
                        check="codex-remote-run",
                        status="failed",
                        summary=diagnostic,
                    )
                ],
                outstanding_requirements=["Review interruption or failure cause and manually re-dispatch task"],
                backend_session_id=stream_result.session_id,
            )

        return ExecutionOutcome(
            exit_code=exit_code,
            receipt=receipt,
            messages=messages,
            continuation=continuation,
            diagnostic=diagnostic,
        )

