#!/usr/bin/env python3
"""Which CI suites does a change affect?

A path is narrowed to some suites only when a rule says one component owns it. Every other path, including all
shared infrastructure and anything new, affects every suite. So does any event that is not a pull request, a
release candidate, or a failure to work out what changed.

A merge commit on main is selected like the pull request it merges, and not run at all by a workflow whose
pull request run already passed on the identical tree (#463). Daily runs cover everything.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
import json
import os
import subprocess
import sys

# agentworks_unit is the AgentWorks unit job, which also runs commerce recovery and deployment tests.
# payroll_release adds the pinned version matrix and the release image stage to payroll. commerce_repeat adds the
# second Appsmith publish runner to commerce.
SUITES = ("payroll", "payroll_release", "commerce", "commerce_repeat", "commerce_foundation", "erpnext_image",
          "agentworks", "agentworks_unit", "host_recovery")
EVERYTHING = frozenset(SUITES)
# What a pull request runs for shared or unknown paths. The repeat run looks for flakiness, not for a defect in
# the change, so only daily, manual and release runs and changes to its harness include it.
# The payroll release image stage likewise runs only for the files that build and serve that image.
ALL = EVERYTHING - {"commerce_repeat", "payroll_release"}
NONE = frozenset()


def only(*suites: str) -> frozenset:
    return frozenset(suites)


AGENTWORKS = ("agentworks", "agentworks_unit")
# Host recovery runs "make commerce-test" and the AgentWorks unit job the commerce recovery tests.
COMMERCE = ("commerce", "commerce_foundation", "host_recovery", "agentworks_unit")


# Parts of a Frappe application that decide what the image builds, installs or migrates.
PACKAGING = ("*hooks.py", "*/public/*", "*patches*", "*install.py", "*modules.txt", "MANIFEST.in")


# First match wins. In a pattern "*" also crosses "/".
RULES: tuple[tuple[frozenset, tuple[str, ...]], ...] = (
    # Release candidates and the selection itself are never narrowed.
    (EVERYTHING, ("VERSION", "releases/v*", "releases/[0-9]*", "scripts/ci_change_impact.py",
           ".github/workflows/change-impact.yml", "tests/test_ci_change_impact.py")),
    # A workflow affects the suites it runs.
    (only("payroll", "payroll_release"), (".github/workflows/erpnext-payroll-acceptance.yml",)),
    (only("commerce", "commerce_repeat"), (".github/workflows/commerce-integration.yml",)),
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
        "scripts/github_broker_recovery.py", "tests/signaturegate_*")),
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
    # ERPNext applications share one image. Only what changes how it is built, installed or served runs the image
    # suites; the payroll and commerce suites test the application code itself.
    (ALL | {"payroll_release"}, (
        "erpnext/apps/*/pyproject.toml", "erpnext/apps/*/setup.py", "erpnext/apps/*/requirements*.txt",
        "docker/erpnext*", "docker/fetch-frappe-app.sh", "docker/docker-compose.yml", ".dockerignore",
        ".env.example", "scripts/host_recovery.py")),
    (only("payroll", "payroll_release", "erpnext_image"), tuple(
        f"erpnext/apps/rootedops_payroll/{part}" for part in PACKAGING)),
    (only("payroll", "payroll_release"), ("scripts/payroll_release_image_acceptance.sh",)),
    (only(*COMMERCE, "erpnext_image"), tuple(f"erpnext/apps/rootedops_commerce/{part}" for part in PACKAGING)),
    (only("payroll"), (
        "erpnext/apps/rootedops_payroll/*", "erpnext/client_scripts/*payroll*", "erpnext/scripts/*payroll*",
        "scripts/payroll_*", "scripts/check_fiscal_year_readiness.py", "tests/browser/payroll_*",
        "tests/test_payroll*", "tests/test_fiscal_year_readiness.py",
        "n8n/SignatureGate - Cash Deposit to ERPNext.json", "n8n/SignatureGate - ERP Bank Accounts.json")),
    (only(*COMMERCE), ("erpnext/apps/rootedops_commerce/*",)),
    (only(*COMMERCE, "commerce_repeat"), ("scripts/commerce_appsmith_publish*", "scripts/commerce_woo_webhook_ci.sh")),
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


# Older evidence may predate drift in the runner or upstream images.
EVIDENCE_AGE = timedelta(days=7)


def affected(path: str) -> frozenset:
    for suites, patterns in RULES:
        if any(fnmatchcase(path, pattern) for pattern in patterns):
            return suites
    return ALL


def select(paths: list[str]) -> frozenset:
    if not paths:  # nothing to go on
        return EVERYTHING
    return frozenset().union(*(affected(path) for path in paths))


def changed_paths(base: str, head: str) -> list[str]:
    # Without rename detection a moved file counts at both its old and its new path.
    output = subprocess.run(["git", "diff", "--name-only", "--no-renames", "-z", base, head],
                            check=True, capture_output=True).stdout
    return [p for p in output.decode("utf-8", "surrogateescape").split("\0") if p]


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def api(path: str) -> dict:
    return json.loads(subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True).stdout)


def reusable_evidence(repo: str, workflow: str, tested: str, now: datetime | None = None, get=api) -> str:
    """The URL of a pull request run of this workflow that already proves the commit ``tested``, or "".

    Only the newest run of that commit counts. It must come from this repository, be recent, and have run every
    job successfully: a skipped, canceled or failed job is not evidence.
    """
    found = get(f"repos/{repo}/actions/workflows/{workflow}/runs?head_sha={tested}&event=pull_request&per_page=20")
    runs = sorted(found.get("workflow_runs", []), key=lambda run: run["created_at"], reverse=True)
    if not runs:
        return ""
    run = runs[0]
    age = (now or datetime.now(timezone.utc)) - datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
    if (run["head_sha"] != tested or run["conclusion"] != "success" or age > EVIDENCE_AGE
            or (run.get("head_repository") or {}).get("full_name") != repo):
        return ""
    jobs = get(f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100")
    if not jobs["jobs"] or jobs["total_count"] > len(jobs["jobs"]):
        return ""
    return run["html_url"] if all(job["conclusion"] == "success" for job in jobs["jobs"]) else ""


def main_merge(before: str, head: str) -> tuple[frozenset, str]:
    """A push to main. Anything but one merge commit onto the previous tip gets full coverage."""
    try:
        parents = git("rev-list", "--parents", "-n", "1", head).split()[1:]
        if len(parents) != 2 or parents[0] != before:
            return EVERYTHING, "not a single merge onto the previous tip: full coverage"
        suites = select(changed_paths(parents[0], head))
        # The merge is the tree the pull request head carried, so its pull request runs tested exactly this.
        if git("rev-parse", f"{head}^{{tree}}") == git("rev-parse", f"{parents[1]}^{{tree}}"):
            workflow = os.environ["GITHUB_WORKFLOW_REF"].split("@")[0].rsplit("/", 1)[-1]
            url = reusable_evidence(os.environ["GITHUB_REPOSITORY"], workflow, parents[1])
            if url:
                return NONE, f"identical tree already passed in {url}"
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        return EVERYTHING, f"the merge could not be examined ({exc}): full coverage"
    return suites, "merge to main: the suites the merged change affects"


def decide(event: str, head_ref: str, base: str = "HEAD^1", head: str = "HEAD", ref: str = "",
           before: str = "") -> tuple[frozenset, str]:
    if event == "push" and ref == "refs/heads/main":
        return main_merge(before, head)
    if event != "pull_request":
        return EVERYTHING, f"{event or 'unknown'} event: full coverage"
    if head_ref.startswith("release/"):
        return EVERYTHING, "release candidate branch: full coverage"
    try:
        paths = changed_paths(base, head)
    except (OSError, subprocess.CalledProcessError) as exc:
        return EVERYTHING, f"the change could not be read ({exc}): full coverage"
    return select(paths), "\n".join(f"{p}: {', '.join(sorted(affected(p))) or 'no suite'}" for p in paths)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_NAME", ""))
    parser.add_argument("--head-ref", default=os.environ.get("GITHUB_HEAD_REF", ""))
    parser.add_argument("--base", default="HEAD^1", help="on a pull request's merge commit, the base branch")
    parser.add_argument("--head", default="HEAD")
    args = parser.parse_args(argv)
    suites, reason = decide(args.event, args.head_ref, args.base, args.head,
                            os.environ.get("GITHUB_REF", ""), os.environ.get("PUSH_BEFORE", ""))
    print(reason, file=sys.stderr)
    for suite in SUITES:
        print(f"{suite}={'true' if suite in suites else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
