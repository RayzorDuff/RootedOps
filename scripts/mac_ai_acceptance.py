#!/usr/bin/env python3
"""Native synthetic provider acceptance for local Ollama and hosted OpenCode providers.

No live inference is dispatched without --live.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Optional

from mac_ai.safety import qualify_sandbox

ACCEPTANCE_PROVIDERS = (
    "ollama",
    "opencode-hosted-free",
    "openrouter-free",
    "groq-free",
    "runcrate-free",
)
STAGES = ("text", "shell", "edit")


def classify_failure(receipt: dict[str, Any]) -> str:
    """Classify a failed receipt into an operator-actionable diagnostic category."""
    error_code = str(receipt.get("error_code") or "")
    evidence = receipt.get("workspace_evidence") or {}
    http_status = evidence.get("upstream_http_status")

    if error_code in ("budget-exhaustion", "budget_exhausted"):
        return "local-request-budget-exhausted"
    if error_code in ("upstream-allowance-exhausted", "quota_exhausted") or http_status == 402:
        return "upstream-allowance-exhausted"
    if error_code in ("provider-rate-limit", "provider_rate_limited") or http_status == 429:
        return "upstream-rate-limited"
    if error_code in ("provider-authentication", "provider-access", "provider_authentication_required") or http_status in (401, 403):
        return "authentication-or-access-failure"
    if error_code in ("model-incompatibility", "model_not_approved") or http_status in (400, 404, 422):
        return "model-incompatibility"
    if error_code in ("provider-transport", "readiness-ipc") or (isinstance(http_status, int) and http_status >= 500):
        return "transport-failure"
    if error_code.endswith("timeout") or error_code == "timeout_expired":
        return "deadline-exhausted"
    return error_code or "unknown-failure"


def build_stage_definitions(
    *,
    max_requests: Optional[int],
    edit_max_requests: Optional[int],
    max_tokens: int,
    timeout: int,
    provider: str,
) -> dict[str, dict[str, Any]]:
    """Build deterministic stage definitions with bounded request, token, and deadline budgets."""
    base_req = max_requests if max_requests is not None else 6
    default_edit_req = 12 if provider == "runcrate-free" else base_req
    edit_req = edit_max_requests if edit_max_requests is not None else (max_requests if max_requests is not None else default_edit_req)
    return {
        "text": {
            "expected": "MAC_AI_TEXT_OK",
            "max_requests": base_req,
            "max_tokens": max_tokens,
            "timeout": timeout,
            "extra": ["--prompt", "Respond exactly MAC_AI_TEXT_OK"],
        },
        "shell": {
            "expected": "MAC_AI_SHELL_OK",
            "max_requests": base_req,
            "max_tokens": max_tokens,
            "timeout": timeout,
            "extra": [
                "--allow-tools",
                "--prompt",
                "Use the shell tool to run pwd, then report MAC_AI_SHELL_OK.",
            ],
        },
        "edit": {
            "expected": "MAC_AI_EDIT_OK",
            "max_requests": edit_req,
            "max_tokens": max_tokens,
            "timeout": timeout,
            "extra": [
                "--allow-tools",
                "--authorization-mode",
                "workspace-write",
                "--scope",
                "fixture.py",
                "--scope",
                "test_fixture.py",
                "--validate",
                "python3 -m unittest test_fixture.py",
                "--prompt",
                "Fix add() in fixture.py to pass test_fixture.py. Run the test, then report MAC_AI_EDIT_OK.",
            ],
        },
    }


def build_run_command(
    binary: str,
    root: Path,
    provider: str,
    model: str,
    stage_spec: dict[str, Any],
) -> list[str]:
    """Build the mac-ai-handoff run invocation for one acceptance stage."""
    cmd = [
        binary,
        "run",
        "synthetic",
        "--workspace",
        str(root),
        "--provider",
        provider,
        "--model",
        model,
        "--beneficiary",
        "rootedops-shared-rooted-psyche",
        "--max-requests",
        str(stage_spec["max_requests"]),
        "--max-tokens",
        str(stage_spec["max_tokens"]),
        "--timeout",
        str(stage_spec["timeout"]),
        "--json",
    ]
    if provider != "ollama":
        cmd.extend(["--approve-disclosure", "--allow-unknown-allowance"])
    cmd.extend(stage_spec["extra"])
    return cmd


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=ACCEPTANCE_PROVIDERS, required=True)
    parser.add_argument("--model", required=True, help="exact model selected from doctor catalog")
    parser.add_argument(
        "--stage",
        action="append",
        choices=(*STAGES, "all"),
        default=[],
        help="run specific stage(s) (text, shell, edit, or all); repeatable",
    )
    parser.add_argument("--max-requests", type=int, default=None, help="per-stage request budget (default 6)")
    parser.add_argument(
        "--edit-max-requests",
        type=int,
        default=None,
        help="request budget override for the edit stage (default 12 for runcrate-free)",
    )
    parser.add_argument("--max-tokens", type=int, default=200000, help="per-stage token reservation budget")
    parser.add_argument("--timeout", type=int, default=180, help="per-stage deadline in seconds")
    parser.add_argument("--live", action="store_true", help="authorize bounded synthetic acceptance tasks")
    args = parser.parse_args(argv)

    if sys.platform != "darwin":
        parser.error("This acceptance requires native macOS")
    binary = shutil.which("mac-ai-handoff")
    if not binary:
        parser.error("Install mac-ai-handoff first")

    selected_stages = STAGES if (not args.stage or "all" in args.stage) else tuple(dict.fromkeys(args.stage))
    stage_defs = build_stage_definitions(
        max_requests=args.max_requests,
        edit_max_requests=args.edit_max_requests,
        max_tokens=args.max_tokens,
        timeout=args.timeout,
        provider=args.provider,
    )

    with tempfile.TemporaryDirectory(prefix="mac-ai-acceptance-") as temp:
        root = Path(temp).resolve()
        (root / "workspace").mkdir()
        (root / "state").mkdir()
        gateway_port = 0  # Raw Ollama ports must never be admitted to the agent sandbox.
        for write in (False, True):
            print(
                json.dumps(
                    {
                        "write": write,
                        "native_security_checks": qualify_sandbox(
                            root, root / "workspace", write=write, gateway_port=gateway_port
                        ),
                    }
                )
            )
        if not args.live:
            print("Native security probes passed. No inference dispatched; use --live for synthetic provider acceptance.")
            return 0

        repo = root / "synthetic"
        repo.mkdir()
        env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}

        def git(*git_argv: str) -> None:
            subprocess.run(["git", "-C", str(repo), *git_argv], env=env, check=True, capture_output=True)

        git("init", "-q")
        (repo / "fixture.py").write_text("def add(a, b):\n    return a - b\n")
        (repo / "test_fixture.py").write_text(
            "import unittest\nfrom fixture import add\n"
            "class TestAdd(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(add(2, 3), 5)\n"
        )
        git("add", ".")
        git("-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid", "commit", "-qm", "Synthetic fixture")

        for stage_name in selected_stages:
            spec = stage_defs[stage_name]
            expected = spec["expected"]
            cmd = build_run_command(binary, root, args.provider, args.model, spec)
            result = subprocess.run(cmd, text=True, capture_output=True)
            sys.stderr.write(result.stderr)

            data: Optional[dict[str, Any]] = None
            if result.stdout.strip():
                try:
                    data = json.loads(result.stdout)
                except ValueError:
                    data = None

            if result.returncode:
                receipt = (data or {}).get("receipt") or {}
                evidence = receipt.get("workspace_evidence") or {}
                failure_summary = {
                    "stage": stage_name,
                    "exit_code": result.returncode,
                    "error_code": receipt.get("error_code"),
                    "failure_classification": classify_failure(receipt) if receipt else "process-error",
                    "upstream_http_status": evidence.get("upstream_http_status"),
                    "tool_status": receipt.get("tool_status"),
                    "changed_files": evidence.get("changed_files"),
                    "report": (data or {}).get("report_path"),
                    "receipt_path": (data or {}).get("receipt_path"),
                }
                print(json.dumps(failure_summary))
                print("Synthetic provider acceptance failed; inspect diagnostics and generated Markdown report.")
                return result.returncode

            if data is None:
                print(json.dumps({"stage": stage_name, "exit_code": 1, "failure_classification": "missing-json-output"}))
                return 1

            receipt = data["receipt"]
            evidence = receipt.get("workspace_evidence") or {}
            if not any(expected in message for message in data.get("messages", [])):
                print(json.dumps({"stage": stage_name, "exit_code": 1, "failure_classification": "missing-expected-token", "report": data.get("report_path")}))
                return 1
            if "--allow-tools" in spec["extra"] and not (receipt.get("tool_status") or {}).get("succeeded"):
                print(json.dumps({"stage": stage_name, "exit_code": 1, "failure_classification": "no-successful-tool-event", "tool_status": receipt.get("tool_status"), "report": data.get("report_path")}))
                return 1
            if "--validate" in spec["extra"] and not evidence.get("changed_files"):
                print(json.dumps({"stage": stage_name, "exit_code": 1, "failure_classification": "no-observed-edit", "report": data.get("report_path")}))
                return 1
            print(json.dumps({"stage": stage_name, "expected": expected, "exit_code": 0, "report": data.get("report_path")}))

    print("Synthetic acceptance passed for selected stage(s). No production integration was exercised.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
