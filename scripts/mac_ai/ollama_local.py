"""Consolidated local Ollama execution via the private OpenCode server/client engine."""

from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from typing import Any, Optional
import uuid

import ollama_handoff

from .continuation import ContinuationRecord, ValidationOutcome, collect_git_worktree_identity
from .eligibility import EligibilityDecision
from .hosted import (parse_events, parse_partial_events, summarize_partial_events,
                     successful_response_failure)
from .lifecycle import TaskLifecycleState
from .local_gateway import LocalInferenceGateway, _forward_to_ollama
from .providers import DoctorReport, DoctorRequest, ExecutionOutcome, ProviderAdapter, ProviderCapability
from .runtime import RuntimeFailure, category, private_diagnostics, private_server, stage_ripgrep, structured_error_category
from .safety import (
    atomic_private,
    export_source,
    file_inventory,
    python_executables,
    qualify_ripgrep_sandbox,
    qualify_sandbox,
    safe_directory,
    sandbox_command,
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

OLLAMA_HOST_PORT = 11434
OLLAMA_UPSTREAM_BASE_URL = f"http://127.0.0.1:{OLLAMA_HOST_PORT}/v1"
OLLAMA_PROVIDER_IDENTITY = "rootedops-ollama"
SUPPORTED_OLLAMA_MODELS = (
    "qwen3.5-opencode:16k",
    "mimo-opencode:16k",
    "gemma4-opencode:16k",
    "qwen2.5-coder:7b",
    "gpt-oss-mac-ai:16k",
    "gpt-oss-mac-ai:32k",
)
DELL_MODEL = "gpt-oss-mac-ai:16k"
DELL_DIGEST = "458a60afb7e97083760850020b418e1847442fa49889a6605941c3aeb6a4d84a"
DELL_PORT = 11435
DELL_MODELS = {
    DELL_MODEL: (DELL_DIGEST, 16384),
    "gpt-oss-mac-ai:32k": ("1a1598a63d162fab710db9243f19b8968d022179593a3233a833a04aa6e20f0c", 32768),
}


def verify_context_budget(model: str, context: int) -> None:
    if model in DELL_MODELS and not 1 <= context <= DELL_MODELS[model][1]:
        raise ContractError("Context budget exceeds approved Dell model configuration")


def verify_inference_model(model: str) -> str:
    if model not in DELL_MODELS:
        return ollama_handoff.verify_model(model)
    digest = ollama_handoff.verify_model(model, port=DELL_PORT)
    if digest != DELL_MODELS[model][0]:
        raise ContractError("Dell model does not match the operator-approved digest")
    return digest


def local_failure_category(stdout: bytes, stderr: bytes) -> str:
    # Only classify recognized structured local gateway errors; do not expose text.
    structured = structured_error_category(stdout, stderr)
    if structured in ("context_limit_exceeded", "output_limit_exceeded", "request_too_large",
                     "provider-rate-limit", "upstream-allowance-exhausted", "provider-authentication"):
        return structured
    for line in stdout.splitlines():
        try:
            event = ollama_handoff.json.loads(line)
            if event.get("type") != "error":
                continue
            error = event.get("error", {})
            body = ollama_handoff.json.loads(error.get("response", {}).get("body", ""))
            detail = body.get("error", {})
            if detail.get("type") == "rootedops_local_gateway":
                code = detail.get("code")
                if code in ("context_limit_exceeded", "output_limit_exceeded", "request_too_large"):
                    return code
        except (ValueError, TypeError, AttributeError):
            continue
    return category(stdout, stderr, "execution")


def inference_gateway_options(model: str) -> dict:
    if model not in DELL_MODELS:
        return {}
    return {
        "verify_model": verify_inference_model,
        "forward": lambda body, timeout: _forward_to_ollama(body, timeout, port=DELL_PORT),
    }



def ollama_opencode_config(
    model: str,
    context: int,
    *,
    tools: bool,
    write: bool,
    gateway_url: str,
    gateway_token: str,
    timeout_ms: int = 60000,
) -> tuple[str, dict[str, Any]]:
    """Build an OpenCode configuration that can reach only the parent gateway."""
    if (not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}/v1", gateway_url)
            or not gateway_token or len(gateway_token) < 32):
        raise ContractError("A private loopback gateway URL and bearer token are required")
    port = int(gateway_url.split(":")[2].split("/", 1)[0])
    if port > 65535:
        raise ContractError("Invalid local gateway port")
    permissions = [{"action": "*", "resource": "*", "effect": "deny"}]
    if tools:
        permissions.extend(
            {"action": action, "resource": "*", "effect": "allow"}
            for action in ("read", "glob", "grep", "shell")
        )
    if write:
        permissions.append({"action": "edit", "resource": "*", "effect": "allow"})
    config = {
        "$schema": "https://opencode.ai/config.json",
        "model": f"{OLLAMA_PROVIDER_IDENTITY}/{model}",
        "small_model": f"{OLLAMA_PROVIDER_IDENTITY}/{model}",
        "update": "disable",
        "snapshots": False,
        "formatter": False,
        "permissions": permissions,
        "policies": [
            {"action": "provider.use", "resource": "*", "effect": "deny"},
            {"action": "provider.use", "resource": OLLAMA_PROVIDER_IDENTITY, "effect": "allow"},
            *[
                {"action": action, "resource": "*", "effect": "deny"}
                for action in ("mcp.use", "plugin.use", "skill.use", "websearch.use")
            ],
        ],
        "providers": {
            OLLAMA_PROVIDER_IDENTITY: {
                "package": "@opencode/ai/providers/openai/chat",
                "settings": {
                    "baseURL": gateway_url,
                    "apiKey": gateway_token,
                    "encoding": "none",
                    "timeout": timeout_ms,
                },
                "models": {
                    model: {
                        "name": model,
                        "capabilities": {
                            "tools": True,
                            "input": ["text"],
                            "output": ["text"],
                        },
                        "limit": {
                            "context": context,
                            "output": min(4096, max(256, context // 4)),
                        },
                    }
                },
            }
        },
    }
    return OLLAMA_PROVIDER_IDENTITY, config


def _ollama_env(state: Path, model: str, context: int, *, tools: bool, write: bool,
                gateway_url: str, gateway_token: str, timeout_ms: int = 60000) -> tuple[str, dict[str, str]]:
    identity, config = ollama_opencode_config(model, context, tools=tools, write=write,
                                             gateway_url=gateway_url, gateway_token=gateway_token, timeout_ms=timeout_ms)
    env = {
        k: v
        for k, v in ollama_handoff.isolated_env(str(state), model, context).items()
        if k != "OPENCODE_CONFIG_CONTENT"
    }
    env["OPENCODE_CONFIG_CONTENT"] = ollama_handoff.json.dumps(config)
    env["OPENCODE_CONFIG_DIR"] = str(state / "config")
    return identity, env


class OllamaOpenCodeAdapter(ProviderAdapter):
    """Adapter running local Ollama through the native-qualified OpenCode server/client engine."""

    def __init__(self, cap: ProviderCapability) -> None:
        self._capability = cap

    @property
    def capability(self) -> ProviderCapability:
        return self._capability

    def doctor(self, request: DoctorRequest) -> DoctorReport:
        model = request.model or self._capability.default_model or ollama_handoff.DEFAULT_MODEL
        checks: list[str] = []
        available = [{"name": m, "local": True, "inference_host": "dell-lan" if m in DELL_MODELS else "mac"} for m in SUPPORTED_OLLAMA_MODELS]
        try:
            binary = ollama_handoff.shutil.which("opencode")
            if binary is None:
                raise ollama_handoff.HandoffError("OpenCode 2.4.4 is required on PATH")
            binary = str(Path(binary).resolve())
            checks.append("opencode-binary-found")

            verify_context_budget(model, request.context_budget)
            model_digest = verify_inference_model(model)
            checks.append("ollama-cloud-disabled-and-local-model-verified")

            with tempfile.TemporaryDirectory(prefix="rootedops-doctor-") as temp:
                run = Path(temp).resolve()
                work = run / "workspace"
                state = run / "state"
                work.mkdir(mode=0o700)
                state.mkdir(mode=0o700)
                staged_ripgrep = stage_ripgrep(run)
                checks.append("ripgrep-version-and-dependency-closure-verified")
                with LocalInferenceGateway(model, model_digest, context_tokens=request.context_budget or 16384,
                                           max_output_tokens=min(4096, max(256, (request.context_budget or 16384) // 4)),
                                           timeout_seconds=15, **inference_gateway_options(model)) as gateway:
                    _, env = _ollama_env(state, model, request.context_budget, tools=False, write=False,
                                         gateway_url=gateway.base_url, gateway_token=gateway.token)
                    base = sandbox_command(binary, run, work, write=False, port=gateway.port, tools=False)
                    probe = ollama_handoff.execute([*base, "--version"], cwd=state, env=env, prompt=b"", timeout=15)
                    if probe.returncode or probe.stdout.strip() != b"opencode v2.4.4":
                        raise ollama_handoff.HandoffError(
                            "OpenCode 2.4.4 must be runnable inside the macOS sandbox"
                        )
                    qualify_ripgrep_sandbox(run, work, staged_ripgrep["path"],
                                            staged_ripgrep["dependencies"])
                    checks.append("native-ripgrep-glob-grep-read-sandbox-verified")
            checks.append("opencode-sandbox-version-verified")

            with tempfile.NamedTemporaryFile(dir=ollama_handoff.private_log_dir()):
                pass
            checks.append("private-receipt-directory-verified")
        except (ollama_handoff.HandoffError, ContractError) as exc:
            return DoctorReport(
                provider_id=self._capability.provider_id,
                healthy=False,
                status="unhealthy",
                summary=str(exc),
                checks=tuple(checks),
                capability=self._capability.to_dict(),
                allowance=AllowanceState("unlimited-local", "local-ollama-policy").to_dict(),
                available_models=available,
            )
        except (OSError, subprocess.TimeoutExpired):
            return DoctorReport(
                provider_id=self._capability.provider_id,
                healthy=False,
                status="unhealthy",
                summary="Could not verify OpenCode or the private receipt directory",
                checks=tuple(checks),
                capability=self._capability.to_dict(),
                allowance=AllowanceState("unlimited-local", "local-ollama-policy").to_dict(),
                available_models=available,
            )

        return DoctorReport(
            provider_id=self._capability.provider_id,
            healthy=True,
            status="ready",
            summary=(f"OpenCode 2.4.4, local Ollama model {model}, verified ripgrep dependency closure, "
                     "native nested glob/grep/read sandbox probes, and private engine passed"),
            checks=tuple(checks),
            capability=self._capability.to_dict(),
            allowance=AllowanceState("unlimited-local", "local-ollama-policy").to_dict(),
            available_models=available,
        )

    def execute(
        self,
        task: TaskSpec,
        authorization: OperationalAuthorization,
        eligibility: EligibilityDecision,
    ) -> ExecutionOutcome:
        if not eligibility.eligible:
            raise ContractError(eligibility.reason)
        if authorization.allow_production or authorization.allow_network or authorization.mode not in (
            "read-only",
            "workspace-write",
        ):
            raise ContractError(
                "Local OpenCode Ollama adapter only supports read-only or workspace-write authorization without network or production access"
            )
        if authorization.mode == "workspace-write" and not task.scopes:
            raise ContractError("Local Ollama workspace-write requires at least one --scope")
        if authorization.mode == "workspace-write" and not authorization.allow_tools:
            raise ContractError("Local Ollama workspace-write requires --allow-tools")

        run_id = str(uuid.uuid4())
        started_monotonic = time.monotonic()
        started_at = utc_now_iso()
        context_budget = task.model.context_budget or 16384
        auth_profile = AuthProfile(profile_id="local-none", mechanism="none-local")
        allowance = AllowanceState(status="unlimited-local", source="local-ollama-policy")

        exit_code = 1
        child_exit_code: Optional[int] = None
        backend_session_id: Optional[str] = None
        tool_status: Optional[dict[str, Any]] = None
        messages: list[str] = []
        lifecycle_state = TaskLifecycleState.FAILED.value
        error_code: Optional[str] = None
        diagnostic: Optional[str] = None
        model_digest = task.model.digest
        evidence: dict[str, Any] = {
            "endpoint": "parent-held-loopback-gateway",
            "cloud_disabled_required": True,
            "inference_host": "dell-lan" if task.model.name in DELL_MODELS else "mac",
            "upstream_loopback_port": DELL_PORT if task.model.name in DELL_MODELS else OLLAMA_HOST_PORT,
        }
        before: dict[str, str] = {}

        try:
            binary = ollama_handoff.shutil.which("opencode")
            if binary is None:
                raise ollama_handoff.HandoffError("OpenCode 2.4.4 is required on PATH")
            binary = str(Path(binary).resolve())
            verify_context_budget(task.model.name, context_budget)
            model_digest = verify_inference_model(task.model.name)
            if task.model.digest and task.model.digest != model_digest:
                raise ContractError("Requested model digest does not match verified model")

            run = safe_directory(Path.home() / "Library/Application Support/RootedOps/MacAI/runs") / run_id
            run.mkdir(mode=0o700)
            work = run / "workspace"
            state = run / "state"
            work.mkdir(mode=0o700)
            state.mkdir(mode=0o700)
            try:
                staged_ripgrep = stage_ripgrep(run) if authorization.allow_tools else None
            except ContractError as exc:
                evidence["preflight_failure"] = {"stage": "ripgrep-runtime", "reason": str(exc),
                                                  "retained_workspace": str(work),
                                                  "execution_artifact_directory": str(run)}
                raise RuntimeFailure("tool-runtime-preflight", str(exc)) from exc
            evidence["retained_workspace"] = str(work)
            evidence["execution_artifact_directory"] = str(run)
            if staged_ripgrep:
                evidence["sandbox_runtime"] = {"ripgrep_version": staged_ripgrep["version"],
                                               "ripgrep_sha256": staged_ripgrep["sha256"],
                                               "ripgrep_staged_path": staged_ripgrep["path"],
                                               "dependencies": [{"path": item["path"],
                                                                 "load_paths": item["load_paths"],
                                                                 "sha256": item["sha256"]}
                                                                for item in staged_ripgrep["dependencies"]]}

            if task.scopes:
                export_source(Path(task.repository), work, task.scopes)
            before = file_inventory(work)
            source_sizes = {name: (work / name).stat().st_size for name in before
                            if (work / name).is_file() and not (work / name).is_symlink()}
            evidence["source_preflight"] = {
                "file_count": len(source_sizes),
                "total_bytes": sum(source_sizes.values()),
                "largest_file_bytes": max(source_sizes.values(), default=0),
                "context_limit_tokens": context_budget,
                "tokenizer_estimate": "not-available; gateway uses conservative rendered-envelope byte upper bound",
            }
            with LocalInferenceGateway(
                task.model.name,
                model_digest,
                context_tokens=context_budget,
                max_output_tokens=min(4096, max(256, context_budget // 4)),
                timeout_seconds=task.timeout_seconds,
                **inference_gateway_options(task.model.name),
            ) as gateway:
                write_mode = authorization.mode == "workspace-write"
                evidence.update(gateway_inference_only=True, gateway_model_digest=model_digest)
                evidence.update(endpoint=gateway.base_url, gateway_port=gateway.port)
                probes = qualify_sandbox(run, work, write=write_mode, gateway_port=gateway.port,
                                         rg_binary=staged_ripgrep["path"] if staged_ripgrep else None,
                                         rg_dependencies=staged_ripgrep["dependencies"] if staged_ripgrep else ())
                evidence.update(
                    {
                        "retained_workspace": str(work),
                        "exported_files": sorted(before),
                        "source": "committed HEAD; scoped files only" if task.scopes else "text-only",
                        "sandbox_checks": probes,
                    }
                )

                identity, env = _ollama_env(
                    state,
                    task.model.name,
                    context_budget,
                    tools=authorization.allow_tools,
                    write=write_mode,
                    gateway_url=gateway.base_url,
                    gateway_token=gateway.token,
                    timeout_ms=task.timeout_seconds * 1000,
                )
                if staged_ripgrep:
                    env["PATH"] = f"{Path(staged_ripgrep['path']).parent}:/usr/bin:/bin"
                base = sandbox_command(
                    binary,
                    run,
                    work,
                    write=write_mode,
                    port=gateway.port,
                    tools=authorization.allow_tools,
                    rg_binary=staged_ripgrep["path"] if staged_ripgrep else None,
                    rg_dependencies=staged_ripgrep["dependencies"] if staged_ripgrep else (),
                )
                probe = ollama_handoff.execute([*base, "--version"], cwd=state, env=env, prompt=b"", timeout=15)
                evidence["version_exit_code"] = probe.returncode
                private_diagnostics(run, "version", probe, sensitive=(task.prompt, gateway.token))
                if probe.returncode or probe.stdout.strip() != b"opencode v2.4.4":
                    raise RuntimeFailure("version-verification", "The pinned client version could not be verified.", probe.returncode)

                env["OPENCODE_PRINT_LOGS"] = "1"
                deadline = started_monotonic + task.timeout_seconds
                with private_server(
                    binary,
                    run,
                    work,
                    env,
                    gateway_port=gateway.port,
                    tools=authorization.allow_tools,
                    write=write_mode,
                    deadline=deadline,
                    sensitive=(task.prompt, gateway.token),
                    rg_binary=staged_ripgrep["path"] if staged_ripgrep else None,
                    rg_dependencies=staged_ripgrep["dependencies"] if staged_ripgrep else (),
                ) as (srv_base, client_env, url, server_port):
                    evidence.update(server_ready=True, private_server_port=server_port)
                    evidence["full_runtime_sandbox_checks"] = qualify_sandbox(
                        run,
                        work,
                        write=write_mode,
                        gateway_port=gateway.port,
                        server_port=server_port,
                        rg_binary=staged_ripgrep["path"] if staged_ripgrep else None,
                        rg_dependencies=staged_ripgrep["dependencies"] if staged_ripgrep else (),
                    )
                    result = ollama_handoff.execute(
                        [*srv_base, "run", "--server", url, "--model", f"{identity}/{task.model.name}", "--agent", "build", "--format", "json"],
                        cwd=work,
                        env=client_env,
                        prompt=task.prompt.encode("utf-8"),
                        timeout=max(1, task.timeout_seconds - (time.monotonic() - started_monotonic)),
                    )
                    child_exit_code = result.returncode
                    evidence["client_diagnostics"] = private_diagnostics(
                        run,
                        "client",
                        result,
                        sensitive=(client_env.get("OPENCODE_PASSWORD", ""), task.prompt, gateway.token),
                    )
                    if result.returncode:
                        backend_session_id, tool_status = parse_partial_events(result.stdout)
                        from .hosted import summarize_partial_events
                        partial = summarize_partial_events(result.stdout)
                        if partial["text"]:
                            partial_path = run / "partial-findings.incomplete.txt"
                            atomic_private(partial_path, partial["text"])
                            evidence["partial_findings_path"] = str(partial_path)
                        evidence["partial_findings_state"] = "incomplete"
                        evidence["partial_tool_events"] = partial["tools"]
                        raise RuntimeFailure(
                            local_failure_category(result.stdout, result.stderr),
                            "Inspect private client diagnostics; no hosted fallback was attempted.",
                            result.returncode,
                        )
                    messages, backend_session_id, tool_status = parse_events(result.stdout, authorization.allow_tools)
                    response_issue = successful_response_failure(messages, tool_status)
                    if response_issue:
                        partial = summarize_partial_events(result.stdout)
                        if partial["text"]:
                            partial_path = run / "partial-findings.incomplete.txt"
                            atomic_private(partial_path, partial["text"])
                            evidence["partial_findings_path"] = str(partial_path)
                        evidence["partial_findings_state"] = "incomplete"
                        evidence["partial_tool_events"] = partial["tools"]
                        raise RuntimeFailure(response_issue,
                            "OpenCode exited successfully but returned incomplete or empty work; inspect private evidence.",
                            result.returncode)

            atomic_private(run / "findings.txt", "\n".join(messages))
            evidence["findings_path"] = str(run / "findings.txt")

            validations: list[dict[str, Any]] = []
            for command in task.validation_commands:
                argv = shlex.split(command)
                if not argv or Path(argv[0]).name != argv[0]:
                    raise ContractError("Validation executable must be a system command name")
                executable = (
                    str(python_executables()[-1])
                    if argv[0] == "python3"
                    else shutil.which(argv[0], path="/usr/bin:/bin")
                )
                if not executable:
                    raise ContractError("Validation executable unavailable in isolated system PATH")
                val_base = sandbox_command(executable, run, work, write=write_mode, tools=True)
                val_res = ollama_handoff.execute(
                    [*val_base, *argv[1:]],
                    cwd=work,
                    env=env,
                    prompt=b"",
                    timeout=max(1, task.timeout_seconds - (time.monotonic() - started_monotonic)),
                )
                private_diagnostics(run, f"validation-{len(validations)}", val_res, sensitive=(task.prompt,))
                validations.append({"argv": argv, "exit_code": val_res.returncode})
            evidence["validations"] = validations
            if any(v["exit_code"] for v in validations):
                raise ContractError("Independent validation failed")

            exit_code = 0
            lifecycle_state = TaskLifecycleState.COMPLETED.value
        except RuntimeFailure as exc:
            exit_code = 1
            child_exit_code = exc.exit_code
            error_code = exc.category
            diagnostic = str(exc)
        except (ollama_handoff.HandoffError, ContractError) as exc:
            exit_code = 1
            error_code = "handoff_error"
            diagnostic = str(exc)
        except subprocess.TimeoutExpired:
            exit_code = 124
            lifecycle_state = TaskLifecycleState.INTERRUPTED.value
            error_code = "timeout_expired"
            diagnostic = "OpenCode exceeded its execution deadline"
        except (OSError, ValueError):
            exit_code = 1
            error_code = "io_or_process_error"
            diagnostic = "Handoff could not read its input or run OpenCode"
        except KeyboardInterrupt:
            exit_code = 130
            lifecycle_state = TaskLifecycleState.INTERRUPTED.value
            error_code = "keyboard_interrupt"
            diagnostic = "Interrupted by operator"

        if evidence.get("retained_workspace"):
            try:
                after = file_inventory(Path(evidence["retained_workspace"]))
                evidence["changed_files"] = sorted(
                    k for k in set(before) | set(after) if before.get(k) != after.get(k)
                )
            except OSError:
                evidence["inspection_failed"] = True

        duration_ms = round((time.monotonic() - started_monotonic) * 1000)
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
            backend_session_id=backend_session_id,
            continuation_id=task.continuation_id,
            child_exit_code=child_exit_code,
            exit_code=exit_code,
            duration_ms=duration_ms,
            timeout_seconds=task.timeout_seconds,
            error_code=error_code,
            tool_status=tool_status,
            workspace_evidence=evidence,
        )

        continuation: Optional[ContinuationRecord] = None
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
                worktree_path=evidence.get("retained_workspace", git_info["worktree_path"]),
                worktree_dirty=bool(evidence.get("changed_files")),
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

