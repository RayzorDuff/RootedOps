"""Concrete provider adapters and default registry builder."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import uuid

import ollama_handoff

from .antigravity import AntigravityAdapter
from .hosted import HostedOpenCodeAdapter
from .codex import NativeCodexAdapter
from .continuation import ContinuationRecord, ValidationOutcome, collect_git_worktree_identity
from .eligibility import EligibilityDecision
from .lifecycle import TaskLifecycleState
from .providers import (
    DoctorReport,
    DoctorRequest,
    ExecutionOutcome,
    PlannedProviderAdapter,
    ProviderAdapter,
    ProviderCapability,
    ProviderRegistry,
    builtin_capabilities,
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


class OllamaOpenCodeAdapter(ProviderAdapter):
    """Adapter wrapping the verified local OpenCode + Ollama implementation."""

    def __init__(self, cap: ProviderCapability) -> None:
        self._capability = cap

    @property
    def capability(self) -> ProviderCapability:
        return self._capability

    def doctor(self, request: DoctorRequest) -> DoctorReport:
        model = request.model or self._capability.default_model or ollama_handoff.DEFAULT_MODEL
        checks: list[str] = []
        try:
            binary = ollama_handoff.shutil.which("opencode")
            if binary is None:
                raise ollama_handoff.HandoffError("OpenCode 2.4.4 is required on PATH")
            checks.append("opencode-binary-found")

            ollama_handoff.verify_model(model)
            checks.append("ollama-cloud-disabled-and-local-model-verified")

            with tempfile.TemporaryDirectory(prefix="rootedops-doctor-") as temp:
                directory = str(Path(temp).resolve())
                ollama_handoff.verify_opencode(
                    str(Path(binary).resolve()),
                    directory,
                    ollama_handoff.isolated_env(directory, model, request.context_budget),
                )
            checks.append("opencode-sandbox-version-verified")

            with tempfile.NamedTemporaryFile(dir=ollama_handoff.private_log_dir()):
                pass
            checks.append("private-receipt-directory-verified")
        except ollama_handoff.HandoffError as exc:
            return DoctorReport(
                provider_id=self._capability.provider_id,
                healthy=False,
                status="unhealthy",
                summary=str(exc),
                checks=tuple(checks),
                capability=self._capability.to_dict(),
            )
        except (OSError, subprocess.TimeoutExpired):
            return DoctorReport(
                provider_id=self._capability.provider_id,
                healthy=False,
                status="unhealthy",
                summary="Could not verify OpenCode or the private receipt directory",
                checks=tuple(checks),
                capability=self._capability.to_dict(),
            )

        return DoctorReport(
            provider_id=self._capability.provider_id,
            healthy=True,
            status="ready",
            summary=f"OpenCode 2.4.4, local Ollama model {model}, and receipt directory passed",
            checks=tuple(checks),
            capability=self._capability.to_dict(),
        )

    def execute(
        self,
        task: TaskSpec,
        authorization: OperationalAuthorization,
        eligibility: EligibilityDecision,
    ) -> ExecutionOutcome:
        if not eligibility.eligible:
            raise ContractError(eligibility.reason)
        if task.scopes:
            raise ContractError("Local Ollama adapter accepts prompt text only; scoped source export is unsupported")
        if authorization.mode != "read-only" or authorization.allow_tools or authorization.allow_network:
            raise ContractError(
                "Local OpenCode Ollama adapter only supports read-only authorization without tool or network access"
            )

        run_id = str(uuid.uuid4())
        started_monotonic = time.monotonic()
        started_at = utc_now_iso()
        context_budget = task.model.context_budget or 16384
        auth_profile = AuthProfile(profile_id="local-none", mechanism="none-local")
        allowance = AllowanceState(status="unlimited-local", source="local-ollama-policy")

        legacy_receipt: dict[str, object] = {}
        exit_code = 1
        messages: list[str] = []
        lifecycle_state = TaskLifecycleState.FAILED.value
        error_code: str | None = None
        diagnostic: str | None = None
        model_digest = task.model.digest

        try:
            binary = ollama_handoff.shutil.which("opencode")
            if binary is None:
                raise ollama_handoff.HandoffError("OpenCode 2.4.4 is required on PATH")
            model_digest = ollama_handoff.verify_model(task.model.name)
            exit_code, messages = ollama_handoff.run_opencode(
                str(Path(binary).resolve()),
                task.model.name,
                context_budget,
                task.prompt,
                task.timeout_seconds,
                legacy_receipt,
            )
            if exit_code == 0:
                lifecycle_state = TaskLifecycleState.COMPLETED.value
            else:
                error_code = f"child_exit_{exit_code}"
                diagnostic = f"OpenCode failed with exit status {exit_code}"
        except ollama_handoff.HandoffError as exc:
            error_code = "handoff_error"
            diagnostic = str(exc)
        except subprocess.TimeoutExpired:
            exit_code = 124
            lifecycle_state = TaskLifecycleState.INTERRUPTED.value
            error_code = "timeout_expired"
            diagnostic = "OpenCode exceeded its execution deadline"
        except (OSError, ValueError):
            error_code = "io_or_process_error"
            diagnostic = "Handoff could not read its input or run OpenCode"
        except KeyboardInterrupt:
            exit_code = 130
            lifecycle_state = TaskLifecycleState.INTERRUPTED.value
            error_code = "keyboard_interrupt"
            diagnostic = "Interrupted by operator"

        duration_ms = round((time.monotonic() - started_monotonic) * 1000)
        backend_session_id = legacy_receipt.get("backend_session_id")
        child_exit_code = legacy_receipt.get("child_exit_code")

        receipt = ExecutionReceipt(
            run_id=run_id,
            task_id=task.task_id,
            execution_agent=self._capability.execution_agent,
            inference_provider=self._capability.inference_provider,
            model=ModelSpec(
                name=task.model.name,
                digest=model_digest,
                context_budget=context_budget,
            ),
            auth_profile=auth_profile,
            eligibility=eligibility.to_dict(),
            execution_location=task.execution_location,
            allowance=allowance,
            authorization=authorization,
            lifecycle_state=lifecycle_state,
            started_at=started_at,
            repository=task.repository,
            backend_session_id=backend_session_id if isinstance(backend_session_id, str) else None,
            continuation_id=task.continuation_id,
            child_exit_code=child_exit_code if isinstance(child_exit_code, int) else None,
            exit_code=exit_code,
            duration_ms=duration_ms,
            timeout_seconds=task.timeout_seconds,
            error_code=error_code,
        )

        continuation: ContinuationRecord | None = None
        if lifecycle_state == TaskLifecycleState.INTERRUPTED.value:
            git_info = collect_git_worktree_identity(Path(task.repository))
            continuation = ContinuationRecord(
                continuation_id=str(uuid.uuid4()),
                task_id=task.task_id,
                source_run_id=run_id,
                lifecycle_state=TaskLifecycleState.INTERRUPTED.value,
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
                        check="ollama-opencode-run",
                        status="failed",
                        summary=diagnostic,
                    )
                ],
                outstanding_requirements=["Review interruption cause and re-dispatch task"],
                backend_session_id=receipt.backend_session_id,
            )

        return ExecutionOutcome(
            exit_code=exit_code,
            receipt=receipt,
            messages=messages,
            continuation=continuation,
            diagnostic=diagnostic,
        )


def build_default_registry() -> ProviderRegistry:
    """Construct the default provider registry with implemented and planned adapters."""
    registry = ProviderRegistry()
    for cap in builtin_capabilities():
        if cap.provider_id == "ollama":
            registry.register(OllamaOpenCodeAdapter(cap))
        elif cap.provider_id == "google-antigravity":
            registry.register(AntigravityAdapter(cap))
        elif cap.provider_id == "openai-chatgpt":
            registry.register(NativeCodexAdapter(cap))
        elif cap.provider_id in ("opencode-hosted-free", "openrouter-free", "groq-free", "runcrate-free"):
            registry.register(HostedOpenCodeAdapter(cap))
        else:
            registry.register(PlannedProviderAdapter(cap))
    return registry
