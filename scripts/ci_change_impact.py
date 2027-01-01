#!/usr/bin/env python3
"""Which CI suites does a change affect?

A path is narrowed to some suites only when a rule says one component owns it. Every other path, including all
shared infrastructure and anything new, affects every suite. So does any event that is not a pull request, a
release candidate, or a failure to work out what changed.
"""
from __future__ import annotations

import argparse
from fnmatch import fnmatchcase
import os
import subprocess
import sys

# agentworks_unit is the AgentWorks unit job, which also runs commerce recovery and deployment tests.
SUITES = ("payroll", "commerce", "commerce_foundation", "erpnext_image", "agentworks", "agentworks_unit",
          "host_recovery")
ALL = frozenset(SUITES)
NONE = frozenset()


def only(*suites: str) -> frozenset:
    return frozenset(suites)


AGENTWORKS = ("agentworks", "agentworks_unit")
# Host recovery runs "make commerce-test" and the AgentWorks unit job the commerce recovery tests.
COMMERCE = ("commerce", "commerce_foundation", "host_recovery", "agentworks_unit")


# First match wins. In a pattern "*" also crosses "/".
RULES: tuple[tuple[frozenset, tuple[str, ...]], ...] = (
    # Release candidates and the selection itself are never narrowed.
    (ALL, ("VERSION", "releases/v*", "releases/[0-9]*", "scripts/ci_change_impact.py",
           ".github/workflows/change-impact.yml", "tests/test_ci_change_impact.py")),
    # A workflow affects the suites it runs.
    (only("payroll"), (".github/workflows/erpnext-payroll-acceptance.yml",)),
    (only("commerce"), (".github/workflows/commerce-integration.yml",)),
    (only("commerce_foundation"), (".github/workflows/commerce-foundation.yml",)),
    (only("erpnext_image"), (".github/workflows/erpnext-image.yml",)),
    (only(*AGENTWORKS), (".github/workflows/agentworks.yml",)),
    (only("host_recovery"), (".github/workflows/host-recovery.yml",)),
    # Any other workflow, existing or new, changes only its own jobs; workflow-lint checks it.
    (NONE, (".github/workflows/*",)),
    # The coordinated deployment tooling, the flows it installs and what it imports.
    (only(*AGENTWORKS, "commerce_foundation", "host_recovery"), (
        "scripts/deployment_*.py", "tests/test_deployment_orchestrator.py", "scripts/install_n8n_workflows.py",
        "scripts/n8n_project_workflows.py", "tests/test_n8n_project_workflows.py", "tests/n8n_project_acceptance.py",
        "scripts/github_broker_recovery.py", "tests/signaturegate_*",
        # Imported by the deployment components, so the suites that run them reach these too.
        "scripts/signaturegate_database.py", "scripts/signaturegate_fence.py")),
    # AgentWorks, including the documents its release validation reads.
    (only(*AGENTWORKS), (
        "docs/agentworks/*", "docs/engineering/specifications/agentworks*", "docs/operations/agentworks*",
        "docker/agentworks-workers/*", "docker/omnigent/*", "docker/docker-compose.omnigent-*.yml",
        "config/agentworks/*", "scripts/agentworks_*", "scripts/*agentworks*", "scripts/ai_*", "scripts/*omnigent*",
        "scripts/*github_broker*", "integrations/omnigent_migration/*",
        "tests/test_agentworks_*", "tests/test_ai_*", "tests/test_omnigent*", "tests/omnigent_*",
        "tests/test_*authz*", "tests/test_github_broker*", "tests/fixtures/omnigent_migration/*")),
    # Documentation is covered by the documentation and release workflows.
    (NONE, ("*.md", "docs/*")),
    # ERPNext applications share one image, so their changes also run the image suite.
    (ALL, ("erpnext/apps/*/pyproject.toml", "erpnext/apps/*/setup.py", "erpnext/apps/*/requirements*.txt")),
    (only("payroll", "erpnext_image"), (
        "erpnext/apps/rootedops_payroll/*", "erpnext/client_scripts/*payroll*", "erpnext/scripts/*payroll*")),
    (only("payroll"), (
        "scripts/payroll_*", "scripts/check_fiscal_year_readiness.py", "tests/browser/payroll_*",
        "tests/test_payroll*", "tests/test_fiscal_year_readiness.py",
        "n8n/SignatureGate - Cash Deposit to ERPNext.json", "n8n/SignatureGate - ERP Bank Accounts.json")),
    (only(*COMMERCE, "erpnext_image"), ("erpnext/apps/rootedops_commerce/*",)),
    (only(*COMMERCE), ("wordpress/*", "integrations/commerce/*")),
    # Only the suites that run make.
    (only("commerce_foundation", "host_recovery"), ("Makefile",)),
    (only(*COMMERCE), (
        "scripts/commerce*", "tests/test_commerce*", "tests/php/*", "n8n/RootedOps - Catalog*",
        "n8n/RootedOps - Colorado Tax Metadata.json", "tests/test_n8n_catalog_workflows.py",
        "tests/test_catalog_projection_authorization.py")),
    # SignatureGate's own tooling has no suite here; its workflow selects itself.
    (NONE, ("scripts/signaturegate_*", "tests/test_signaturegate_*", "config/signaturegate/*")),
)


def affected(path: str) -> frozenset:
    for suites, patterns in RULES:
        if any(fnmatchcase(path, pattern) for pattern in patterns):
            return suites
    return ALL


def select(paths: list[str]) -> frozenset:
    if not paths:  # nothing to go on
        return ALL
    return frozenset().union(*(affected(path) for path in paths))


def changed_paths(base: str, head: str) -> list[str]:
    # Without rename detection a moved file counts at both its old and its new path.
    output = subprocess.run(["git", "diff", "--name-only", "--no-renames", "-z", base, head],
                            check=True, capture_output=True).stdout
    return [p for p in output.decode("utf-8", "surrogateescape").split("\0") if p]


def decide(event: str, head_ref: str, base: str = "HEAD^1", head: str = "HEAD") -> tuple[frozenset, str]:
    if event != "pull_request":
        return ALL, f"{event or 'unknown'} event: full coverage"
    if head_ref.startswith("release/"):
        return ALL, "release candidate branch: full coverage"
    try:
        paths = changed_paths(base, head)
    except (OSError, subprocess.CalledProcessError) as exc:
        return ALL, f"the change could not be read ({exc}): full coverage"
    return select(paths), "\n".join(f"{p}: {', '.join(sorted(affected(p))) or 'no suite'}" for p in paths)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_NAME", ""))
    parser.add_argument("--head-ref", default=os.environ.get("GITHUB_HEAD_REF", ""))
    parser.add_argument("--base", default="HEAD^1", help="on a pull request's merge commit, the base branch")
    parser.add_argument("--head", default="HEAD")
    args = parser.parse_args(argv)
    suites, reason = decide(args.event, args.head_ref, args.base, args.head)
    print(reason, file=sys.stderr)
    for suite in SUITES:
        print(f"{suite}={'true' if suite in suites else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
