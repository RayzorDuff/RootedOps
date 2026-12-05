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
from .eligibility import UNKNOWN_BENEFICIARY, evaluate_eligibility
from .providers import DoctorRequest, ProviderRegistry
from .reports import ReportError, open_report_dir, read_latest_report, write_execution_report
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
        if args.beneficiary is not None:
            decision = evaluate_eligibility(
                organization_restricted=cap.organization_restricted,
                policy_scope=cap.policy_scope,
                beneficiary=args.beneficiary,
            )
            entry["eligibility_preview"] = decision.to_dict()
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
    eligibility = evaluate_eligibility(
        organization_restricted=cap.organization_restricted,
        policy_scope=cap.policy_scope,
        beneficiary=args.beneficiary,
    )
    report = adapter.doctor(
        DoctorRequest(
            provider_id=args.provider,
            model=args.model,
            beneficiary=args.beneficiary,
            context_budget=args.context,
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
    adapter = registry.get(args.provider)
    cap = adapter.capability

    repo = resolve_repository(args.repo, args.workspace)
    eligibility = evaluate_eligibility(
        organization_restricted=cap.organization_restricted,
        policy_scope=cap.policy_scope,
        beneficiary=args.beneficiary,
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
    )

    outcome = adapter.execute(task, authorization, eligibility)
    receipt_path = write_private_receipt(outcome.receipt.to_dict())
    print(f"Receipt: {receipt_path}", file=sys.stderr)
    report_path: Optional[Path] = None
    try:
        report_path = write_execution_report(
            task,
            outcome,
            report_dir=args.report_dir,
            issue_ref=args.issue,
        )
        print(f"Report: {report_path}", file=sys.stderr)
    except (ReportError, OSError) as exc:
        print(f"Report warning: {exc}", file=sys.stderr)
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mac-ai-handoff",
        description="Provider-neutral RootedOps mac-ai-handoff operator CLI.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    status_p = subparsers.add_parser("status", help="show registered providers and capabilities (read-only)")
    status_p.add_argument("--provider", help="inspect one registered provider")
    status_p.add_argument("--beneficiary", help="preview organization eligibility for a beneficiary")
    status_p.add_argument("--json", action="store_true", help="emit JSON output")

    doctor_p = subparsers.add_parser("doctor", help="run read-only prerequisite checks for a provider")
    doctor_p.add_argument("--provider", required=True, help="explicit provider identifier")
    doctor_p.add_argument("--model", help="model identifier to verify")
    doctor_p.add_argument("--beneficiary", default=UNKNOWN_BENEFICIARY, help="intended task beneficiary")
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

    reports_p = subparsers.add_parser("reports", help="open or view Markdown execution reports")
    reports_sub = reports_p.add_subparsers(dest="reports_action", required=True)
    reports_open = reports_sub.add_parser("open", help="open the report directory")
    reports_open.add_argument("--report-dir", type=Path, help="report directory path")
    reports_latest = reports_sub.add_parser("latest", help="display latest.md report")
    reports_latest.add_argument("--report-dir", type=Path, help="report directory path")
    reports_latest.add_argument("--copy", action="store_true", help="copy latest.md to macOS clipboard")

    return parser


def main(argv: Optional[list[str]] = None, registry: Optional[ProviderRegistry] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    reg = registry or build_default_registry()
    try:
        if args.command == "status":
            return handle_status(args, reg)
        if args.command == "doctor":
            return handle_doctor(args, reg)
        if args.command == "run":
            return handle_run(args, reg)
        if args.command == "reports":
            return handle_reports(args)
    except (ContractError, ollama_handoff.HandoffError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 1
