"""Provider-neutral mac-ai-handoff CLI foundation."""

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Optional
import uuid

import ollama_handoff

from .adapters import build_default_registry
from .eligibility import (
    AUTH_PROFILE_ACCOUNTS,
    UNKNOWN_BENEFICIARY,
    evaluate_eligibility,
    evaluate_profile_eligibility,
)
from .providers import DoctorRequest, ProviderRegistry, ExecutionOutcome
from .safety import git_state, safe_directory
from .continuation import ContinuationRecord
from .schema import ExecutionReceipt, AuthProfile, AllowanceState, utc_now_iso
from .reports import ReportError, open_report_dir, read_latest_report, write_execution_report
from .objectives import (ObjectiveError, integrate_reviewed_patch, plan_from_file, plan_ready_batch,
                         prepare_objective, progress_report, record_progress, recover_assignment,
                         schedule_preview)
from .checkpoint import capture_checkpoint, restore_checkpoint
from .objective_validation import build_provider_runners, run_iterative_objective
from .schema import (
    AUTHORIZATION_MODES,
    EFFORT_LEVELS,
    ContractError,
    ModelSpec,
    OperationalAuthorization,
    TaskSpec,
)


def resolve_repository(repo_arg: str, workspace_arg: Path) -> Path:
    """Validate repository target inside workspace without following symlink escapes."""
    workspace = workspace_arg.expanduser().resolve()
    repo = Path.cwd().resolve() if repo_arg == "-" else (workspace / repo_arg).resolve()
    if repo_arg != "-" and (Path(repo_arg).name != repo_arg or repo.parent != workspace):
        raise ContractError("Specify one repository name inside the workspace")
    if not repo.is_dir() or not (repo / ".git").exists():
        raise ContractError("Target must be a Git checkout")
    return repo


def write_private_receipt(receipt_dict: dict) -> Path:
    """Write a validated metadata-only receipt to ~/Library/Logs/rootedops (0700/0600)."""
    directory = ollama_handoff.private_log_dir()
    run_id = receipt_dict["run_id"]
    with ollama_handoff.open_receipt(directory, run_id) as handle:
        json.dump(receipt_dict, handle, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    return directory / f"{run_id}.json"


def handle_status(args: argparse.Namespace, registry: ProviderRegistry) -> int:
    """Read-only status overview of registered providers and optional eligibility preview."""
    if args.provider:
        adapter = registry.get(args.provider)
        capabilities = [adapter.capability]
    else:
        capabilities = registry.list_capabilities()

    entries = []
    for cap in capabilities:
        entry = cap.to_dict()
        if args.beneficiary is not None or args.auth_profile is not None:
            decision = evaluate_profile_eligibility(
                args.auth_profile,
                args.beneficiary,
                organization_restricted=cap.organization_restricted,
                policy_scope=cap.policy_scope,
            )
            entry["eligibility_preview"] = decision.to_dict()
            if args.auth_profile is not None:
                entry["auth_profile"] = args.auth_profile
                if args.auth_profile in AUTH_PROFILE_ACCOUNTS:
                    entry["remote_linux_account"] = AUTH_PROFILE_ACCOUNTS[args.auth_profile]
        entries.append(entry)

    if args.json:
        print(json.dumps({"providers": entries}, indent=2))
        return 0

    for entry in entries:
        line = (
            f"{entry['provider_id']}: status={entry['implementation_status']} "
            f"agent={entry['execution_agent']} location={entry['execution_location']} "
            f"org_restricted={entry['organization_restricted']}"
        )
        if "eligibility_preview" in entry:
            line += f" eligible={entry['eligibility_preview']['eligible']}"
        print(line)
    return 0


def handle_doctor(args: argparse.Namespace, registry: ProviderRegistry) -> int:
    """Read-only prerequisite check for an explicitly selected provider."""
    adapter = registry.get(args.provider)
    cap = adapter.capability
    eligibility = evaluate_profile_eligibility(
        args.auth_profile,
        args.beneficiary,
        organization_restricted=cap.organization_restricted,
        policy_scope=cap.policy_scope,
    )
    report = adapter.doctor(
        DoctorRequest(
            provider_id=args.provider,
            model=args.model,
            beneficiary=args.beneficiary,
            context_budget=args.context,
            auth_profile=args.auth_profile,
        )
    )
    payload = report.to_dict()
    payload["eligibility"] = eligibility.to_dict()

    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"{report.provider_id} [{report.status}]: {report.summary}")
        if args.beneficiary is not None or cap.organization_restricted:
            print(f"Eligibility [{eligibility.eligible}]: {eligibility.reason}")

    return 0 if (report.healthy and eligibility.eligible) else 1


def handle_run(args: argparse.Namespace, registry: ProviderRegistry) -> int:
    """Execute a task with explicit provider selection and private receipt recording."""
    os.umask(0o077)
    if any('=' not in item or not all(item.split('=', 1)) for item in args.candidate):
        raise ContractError('Auto candidates must be provider=exact-model')
    if args.provider == 'auto':
        # Conservative deterministic routing: no probing of scarce subscription agents.
        selected = None
        for provider in ('opencode-hosted-free', 'openrouter-free'):
            candidates = dict(item.split('=', 1) for item in args.candidate)
            if provider not in candidates or not args.approve_disclosure or not args.allow_unknown_allowance:
                continue
            report = registry.get(provider).doctor(DoctorRequest(provider, model=candidates[provider]))
            if report.healthy:
                selected = provider
                args.model = candidates[provider]
                break
        if selected is None and not args.scope and not args.allow_tools and args.authorization_mode == 'read-only' and args.complexity == 'low':
            selected = 'ollama'
        if selected is None:
            raise ContractError('No approved capable provider; select an exact hosted candidate or explicit provider')
        args.provider = selected
    adapter = registry.get(args.provider)
    cap = adapter.capability

    repo = resolve_repository(args.repo, args.workspace)
    eligibility = evaluate_profile_eligibility(
        args.auth_profile,
        args.beneficiary,
        organization_restricted=cap.organization_restricted,
        policy_scope=cap.policy_scope,
        repository_name=repo.name,
    )
    if not eligibility.eligible:
        print(eligibility.reason, file=sys.stderr)
        return 1

    if cap.implementation_status != "implemented":
        print(
            f"Provider '{cap.provider_id}' is {cap.implementation_status} and cannot execute tasks in this increment.",
            file=sys.stderr,
        )
        return 1

    prompt = args.prompt if args.prompt is not None else sys.stdin.read()
    if not prompt.strip():
        raise ContractError("Supply a nonempty prompt via stdin or --prompt")

    model_name = args.model or cap.default_model
    if not model_name:
        raise ContractError(f"Specify --model for provider '{cap.provider_id}'")

    authorization = OperationalAuthorization(
        mode=args.authorization_mode,
        allow_network=False,
        allow_tools=bool(args.allow_tools),
        allow_production=False,
    )
    task = TaskSpec(
        task_id=str(uuid.uuid4()),
        provider_id=cap.provider_id,
        model=ModelSpec(name=model_name, context_budget=args.context),
        beneficiary=eligibility.beneficiary,
        repository=str(repo),
        prompt=prompt,
        execution_location=cap.execution_location,
        timeout_seconds=args.timeout,
        effort=args.effort,
        authorization=authorization,
        scopes=tuple(args.scope), approve_disclosure=args.approve_disclosure,
        allow_unknown_allowance=args.allow_unknown_allowance, auth_profile=args.auth_profile,
        max_requests=args.max_requests, max_tokens=args.max_tokens,
        validation_commands=tuple(args.validate),
    )

    # Verify durable output locations before any inference or tool dispatch.
    from .reports import ensure_safe_report_dir, resolve_report_dir
    ensure_safe_report_dir(resolve_report_dir(args.report_dir))
    ollama_handoff.private_log_dir()
    before = git_state(repo)
    try:
        outcome = adapter.execute(task, authorization, eligibility)
    except ContractError as exc:
        receipt = ExecutionReceipt(str(uuid.uuid4()), task.task_id, cap.execution_agent,
                    cap.inference_provider, task.model, AuthProfile(task.auth_profile, cap.auth_mechanism),
                    eligibility.to_dict(), task.execution_location, AllowanceState('unknown', 'dispatch-refused'),
                    authorization, 'failed', utc_now_iso(), repository=str(repo),
                    exit_code=1, error_code='dispatch_refused')
        outcome = ExecutionOutcome(1, receipt, diagnostic=str(exc))
    outcome.receipt.workspace_evidence = outcome.receipt.workspace_evidence or {}
    outcome.receipt.workspace_evidence.update({
        'approved_scopes': list(task.scopes), 'approved_disclosure': task.approve_disclosure,
        'unknown_allowance_exception': task.allow_unknown_allowance,
        'request_limit': task.max_requests, 'text_token_reservation_limit': task.max_tokens,
    })
    outcome.receipt.git_before = before
    outcome.receipt.git_after = git_state(repo)
    if outcome.continuation is None:
        outcome.continuation = ContinuationRecord(
            str(uuid.uuid4()), task.task_id, outcome.receipt.run_id, outcome.receipt.lifecycle_state,
            task.provider_id, cap.execution_agent, task.model.name, task.beneficiary,
            git_revision=outcome.receipt.git_after['revision'],
            git_branch=outcome.receipt.git_after['branch'],
            worktree_path=(outcome.receipt.workspace_evidence or {}).get('retained_workspace', str(repo)),
            worktree_dirty=outcome.receipt.git_after['dirty'],
            outstanding_requirements=['Review retained edits and validations; manually prepare a new task. No session replay.'])
    outcome.receipt.continuation_id = outcome.continuation.continuation_id
    outcome.receipt.continuation_record = outcome.continuation.to_dict()
    report_path: Optional[Path] = None
    try:
        report_path = write_execution_report(task, outcome, report_dir=args.report_dir, issue_ref=args.issue)
        print(f"Report: {report_path}", file=sys.stderr)
    except (ReportError, ContractError, OSError) as exc:
        print(f"Report failed: {exc}", file=sys.stderr)
        outcome.exit_code = 74
        outcome.receipt.exit_code = 74
        outcome.receipt.lifecycle_state = 'failed'
        outcome.receipt.error_code = 'report_write_failed'
        outcome.continuation.lifecycle_state = 'failed'
        outcome.receipt.continuation_record = outcome.continuation.to_dict()
    receipt_path = write_private_receipt(outcome.receipt.to_dict())
    print(f"Receipt: {receipt_path}", file=sys.stderr)
    if outcome.diagnostic:
        print(outcome.diagnostic, file=sys.stderr)

    if args.json:
        summary = {
            "exit_code": outcome.exit_code,
            "receipt_path": str(receipt_path),
            "report_path": str(report_path) if report_path else None,
            "receipt": outcome.receipt.to_dict(),
            "messages": outcome.messages,
        }
        if outcome.continuation is not None:
            summary["continuation"] = outcome.continuation.to_dict()
        print(json.dumps(summary, indent=2))
    else:
        for message in outcome.messages:
            print(message)
    return outcome.exit_code


def handle_reports(args: argparse.Namespace) -> int:
    try:
        if args.reports_action == "open":
            target = open_report_dir(args.report_dir)
            print(f"Opened {target}")
            return 0
        if args.reports_action == "latest":
            content = read_latest_report(args.report_dir, copy_to_clipboard=bool(args.copy))
            print(content)
            return 0
    except ReportError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 1


def handle_objective(args: argparse.Namespace, registry: Optional[ProviderRegistry] = None) -> int:
    if args.objective_action == "checkpoint-capture":
        result = capture_checkpoint(args.repository, args.destination)
        print(json.dumps({"checkpoint_manifest": str(result)}, indent=2))
        return 0
    if args.objective_action == "checkpoint-restore":
        result = restore_checkpoint(args.manifest, args.destination)
        print(json.dumps({"restored_checkout": str(result)}, indent=2))
        return 0
    if args.objective_action == "progress":
        print(json.dumps(progress_report(args.manifest), indent=2))
        return 0
    objective = plan_from_file(args.plan, verify_git=True) if hasattr(args, "plan") else None
    if args.objective_action == "execute":
        if not args.authorize_parent_validation:
            raise ObjectiveError("Parent validation execution requires --authorize-parent-validation")
        commands_path = args.validation_commands.expanduser().absolute()
        info = commands_path.stat()
        if commands_path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ObjectiveError("Validation command registry must be an owner-only regular file")
        commands = json.loads(commands_path.read_text())
        if not isinstance(commands, dict):
            raise ObjectiveError("Validation command registry must be a JSON object")
        runners = build_provider_runners(objective, registry or build_default_registry(),
                                         context_budget=args.context, timeout_seconds=args.worker_timeout)
        result = run_iterative_objective(objective, args.manifest, runners, commands,
                                         max_iterations=args.max_iterations,
                                         command_timeout_seconds=args.validation_timeout)
        print(json.dumps(result, indent=2))
    elif args.objective_action == "validate":
        print(json.dumps({"valid": True, "objective_id": objective.objective_id,
                          "baseline_revision": objective.baseline_revision}, indent=2))
    elif args.objective_action == "preview":
        print(json.dumps({"objective_id": objective.objective_id,
                          "ready_batch": plan_ready_batch(objective),
                          "schedule_waves": schedule_preview(objective)}, indent=2))
    elif args.objective_action == "prepare":
        manifest = prepare_objective(objective, args.workspace_root)
        print(json.dumps({"objective_id": objective.objective_id, "manifest": str(manifest)}, indent=2))
    elif args.objective_action == "recover":
        result = recover_assignment(objective, args.manifest, args.assignment_id)
        print(json.dumps(result, indent=2))
    elif args.objective_action == "record":
        result = record_progress(args.manifest, args.assignment_id, args.state, evidence=args.evidence)
        print(json.dumps(result, indent=2))
    elif args.objective_action == "integrate":
        result = integrate_reviewed_patch(objective, args.manifest, args.assignment_id,
            args.target_repo, args.reviewed_patch_sha256, authorize=args.authorize_integration)
        print(json.dumps(result, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mac-ai-handoff",
        description="Provider-neutral RootedOps mac-ai-handoff operator CLI.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    status_p = subparsers.add_parser("status", help="show registered providers and capabilities (read-only)")
    status_p.add_argument("--provider", help="inspect one registered provider")
    status_p.add_argument("--beneficiary", help="preview organization eligibility for a beneficiary")
    status_p.add_argument("--auth-profile", help="preview eligibility for an explicit authentication profile (edanks, dank, rooted)")
    status_p.add_argument("--json", action="store_true", help="emit JSON output")

    doctor_p = subparsers.add_parser("doctor", help="run read-only prerequisite checks for a provider")
    doctor_p.add_argument("--provider", required=True, help="explicit provider identifier")
    doctor_p.add_argument("--model", help="model identifier to verify")
    doctor_p.add_argument("--beneficiary", default=UNKNOWN_BENEFICIARY, help="intended task beneficiary")
    doctor_p.add_argument("--auth-profile", default="default", help="explicit authentication profile (edanks, dank, rooted)")
    doctor_p.add_argument("--context", type=int, default=16384, help="context budget")
    doctor_p.add_argument("--json", action="store_true", help="emit JSON output")

    run_p = subparsers.add_parser("run", help="run a task using an explicitly selected provider")
    run_p.add_argument("repo", help="repository name under --workspace, or - for current directory")
    run_p.add_argument("--provider", required=True, help="explicit provider identifier")
    run_p.add_argument("--beneficiary", default=UNKNOWN_BENEFICIARY, help="intended task beneficiary")
    run_p.add_argument(
        "--workspace",
        type=Path,
        default=os.environ.get("WORKSPACE") or Path.home() / "GitHub",
    )
    run_p.add_argument('--scope', action='append', default=[], help='literal committed file/directory to export; repeatable')
    run_p.add_argument('--approve-disclosure', action='store_true', help='approve this prompt and all scoped source for this provider')
    run_p.add_argument('--allow-unknown-allowance', action='store_true', help='explicit per-run exception for unknown free quota')
    run_p.add_argument('--auth-profile', default='default', help='non-secret operator/organization label; does not assert identity')
    run_p.add_argument('--max-requests', type=int, default=12)
    run_p.add_argument('--max-tokens', type=int, default=200000, help='aggregate conservative text token reservation budget')
    run_p.add_argument('--validate', action='append', default=[], help='independent system-command validation in isolated workspace')
    run_p.add_argument('--candidate', action='append', default=[], help='auto route approved provider=exact-model; repeatable')
    run_p.add_argument('--complexity', choices=('low', 'medium', 'high'), default='medium')
    run_p.add_argument("--model", help="model identifier")
    run_p.add_argument("--effort", choices=EFFORT_LEVELS, help="reasoning effort level")
    run_p.add_argument("--context", type=int, default=16384, help="context budget")
    run_p.add_argument("--timeout", type=int, default=300, help="execution deadline in seconds")
    run_p.add_argument("--prompt", help="supply prompt text instead of reading stdin")
    run_p.add_argument(
        "--authorization-mode",
        default="read-only",
        choices=AUTHORIZATION_MODES,
        help="explicit operational authorization mode",
    )
    run_p.add_argument(
        "--allow-tools",
        action="store_true",
        help="explicitly authorize tool execution within the selected authorization mode",
    )
    run_p.add_argument("--report-dir", type=Path, help="directory for Markdown execution reports")
    run_p.add_argument("--issue", help="issue or PR reference for the execution report")
    run_p.add_argument("--json", action="store_true", help="emit structured JSON result")

    continue_p = subparsers.add_parser('continuation', help='inspect durable continuation metadata; never replay')
    continue_p.add_argument('receipt', type=Path)

    reports_p = subparsers.add_parser("reports", help="open or view Markdown execution reports")
    reports_sub = reports_p.add_subparsers(dest="reports_action", required=True)
    reports_open = reports_sub.add_parser("open", help="open the report directory")
    reports_open.add_argument("--report-dir", type=Path, help="report directory path")
    reports_latest = reports_sub.add_parser("latest", help="display latest.md report")
    reports_latest.add_argument("--report-dir", type=Path, help="report directory path")
    reports_latest.add_argument("--copy", action="store_true", help="copy latest.md to macOS clipboard")

    objective_p = subparsers.add_parser("objective", help="manage deterministic Mac AI development objective workflows")
    objective_sub = objective_p.add_subparsers(dest="objective_action", required=True)
    objective_validate = objective_sub.add_parser("validate", help="validate a plan and its exact local Git baseline")
    objective_validate.add_argument("plan", type=Path, help="JSON development objective plan")
    objective_preview = objective_sub.add_parser("preview", help="show deterministic dependency/resource/quota scheduling")
    objective_preview.add_argument("plan", type=Path, help="JSON development objective plan")
    objective_prepare = objective_sub.add_parser("prepare", help="create private independent assignment Git workspaces at the exact baseline")
    objective_prepare.add_argument("plan", type=Path)
    objective_prepare.add_argument("workspace_root", type=Path, help="pre-created owner-only directory")
    objective_execute = objective_sub.add_parser("execute", help="run qualified workers with parent-controlled bounded validation")
    objective_execute.add_argument("plan", type=Path)
    objective_execute.add_argument("manifest", type=Path)
    objective_execute.add_argument("--validation-commands", type=Path, required=True,
                                   help="owner-only JSON mapping approved command IDs to exact argv")
    objective_execute.add_argument("--authorize-parent-validation", action="store_true",
                                   help="authorize this process to run the listed validation commands")
    objective_execute.add_argument("--max-iterations", type=int, default=3, choices=range(1, 6))
    objective_execute.add_argument("--worker-timeout", type=int, default=900)
    objective_execute.add_argument("--validation-timeout", type=int, default=600)
    objective_execute.add_argument("--context", type=int, default=16384)
    objective_progress = objective_sub.add_parser("progress", help="report persisted assignment states and ready work")
    objective_progress.add_argument("manifest", type=Path)
    objective_record = objective_sub.add_parser("record", help="record a truthful operator-supplied assignment state")
    objective_record.add_argument("manifest", type=Path)
    objective_record.add_argument("assignment_id")
    objective_record.add_argument("state", choices=("dispatched", "running", "failed", "cancelled", "validated"))
    objective_record.add_argument("--evidence", default="operator-update", help="short non-secret receipt reference or outcome")
    objective_recover = objective_sub.add_parser("recover", help="recover a scoped assignment patch and inventory")
    objective_recover.add_argument("plan", type=Path)
    objective_recover.add_argument("manifest", type=Path)
    objective_recover.add_argument("assignment_id")
    objective_integrate = objective_sub.add_parser("integrate", help="apply a reviewed patch to a separate exact-baseline development checkout")
    objective_integrate.add_argument("plan", type=Path)
    objective_integrate.add_argument("manifest", type=Path)
    objective_integrate.add_argument("assignment_id")
    objective_integrate.add_argument("target_repo", type=Path)
    objective_integrate.add_argument("--reviewed-patch-sha256", required=True)
    objective_integrate.add_argument("--authorize-integration", action="store_true")
    checkpoint_capture = objective_sub.add_parser("checkpoint-capture", help="capture a resumable private Git/source checkpoint")
    checkpoint_capture.add_argument("repository", type=Path)
    checkpoint_capture.add_argument("destination", type=Path)
    checkpoint_restore = objective_sub.add_parser("checkpoint-restore", help="restore a verified checkpoint into a new independent checkout")
    checkpoint_restore.add_argument("manifest", type=Path)
    checkpoint_restore.add_argument("destination", type=Path)

    return parser


def main(argv: Optional[list[str]] = None, registry: Optional[ProviderRegistry] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    reg = registry or build_default_registry()
    previous_umask = os.umask(0o077)
    try:
        if args.command == "status":
            return handle_status(args, reg)
        if args.command == "doctor":
            return handle_doctor(args, reg)
        if args.command == "run":
            return handle_run(args, reg)
        if args.command == 'continuation':
            path = args.receipt.expanduser()
            safe_directory(path.parent, create=False)
            if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
                raise ContractError('Continuation requires an owned private receipt')
            payload = json.loads(path.read_text())
            print(json.dumps(payload.get('continuation_record'), indent=2))
            return 0
        if args.command == "reports":
            return handle_reports(args)
        if args.command == "objective":
            return handle_objective(args, reg)
    except (ContractError, ReportError, ObjectiveError, ollama_handoff.HandoffError, OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        os.umask(previous_umask)
    return 1
