#!/usr/bin/env python3
"""Compare a repository's branch rules and workflows with its reviewed CI contract (#370). Read only.

Two questions GitHub does not answer by itself: does the default branch enforce what was reviewed, and can each
required check be trusted to run, and to fail, on every pull request? It sends only GET requests, never changes a
rule, and reports what it could not read as unknown instead of passing it.
"""
from __future__ import annotations

import argparse
from fnmatch import fnmatchcase
import json
from pathlib import Path
import re
import subprocess
import sys

KIND = "rootedops.ci_governance"
ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "config" / "agentworks" / "ci-governance.json"
REPOSITORY = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
ENFORCEMENT = ("ruleset", "operator-review")  # operator-review: the plan offers no rulesets, so a person checks CI
# block: the contract is not met. unknown: could not be established. info: for the reviewer.
SEVERITIES = ("block", "unknown", "info")


class GovernanceError(Exception):
    pass


def finding(severity, code, detail, **facts):
    return {"severity": severity, "code": code, "detail": detail, **facts}


# ---------------------------------------------------------------- contract

def validate_contract(data):
    if not isinstance(data, dict) or data.get("kind") != KIND or data.get("schema_version") != 1:
        raise GovernanceError("not a CI governance contract")
    repositories = data.get("repositories")
    if not isinstance(repositories, dict) or not repositories:
        raise GovernanceError("the contract names no repository")
    for name, entry in repositories.items():
        if not REPOSITORY.fullmatch(name) or not isinstance(entry, dict):
            raise GovernanceError("repositories are named OWNER/NAME")
        if not isinstance(entry.get("default_branch"), str) or entry.get("enforcement") not in ENFORCEMENT:
            raise GovernanceError(f"{name}: default_branch and a known enforcement are required")
        if not isinstance(entry.get("rules", []), list):
            raise GovernanceError(f"{name}: rules must be a list")
        checks = entry.get("required", []) + entry.get("proposed", [])
        for check in checks:
            if not isinstance(check, dict) or not isinstance(check.get("context"), str) or not check["context"] \
                    or type(check.get("app_id")) is not int:
                raise GovernanceError(f"{name}: each check needs a context and the app_id that must report it")
        if len({c["context"] for c in checks}) != len(checks):
            raise GovernanceError(f"{name}: a check is listed twice")
    return data


# --------------------------------------------------------------- workflows

def parse_workflow(text):
    import yaml  # only this half needs it
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
        return None
    on = data.get("on", data.get(True))  # YAML 1.1 reads the key "on" as true
    if isinstance(on, str):
        on = {on: None}
    elif isinstance(on, list):
        on = {event: None for event in on}
    return {"on": on if isinstance(on, dict) else {},
            "jobs": {str(k): v for k, v in data["jobs"].items() if isinstance(v, dict)}}


def _listed(value):
    return [value] if isinstance(value, str) else list(value or [])


def _always(job):
    return re.sub(r"^\$\{\{(.*)\}\}$", r"\1", str(job.get("if", "")).strip()).strip() == "always()"


def check_findings(context, workflows, default_branch):
    """Can this check be relied on as a required check? ``workflows`` maps path to parsed workflow."""
    producers = [(path, key, flow) for path, flow in sorted(workflows.items()) for key, job in flow["jobs"].items()
                 if "uses" not in job and "strategy" not in job and str(job.get("name") or key) == context]
    if not producers:
        return [finding("block", "check_not_produced", "no job reports exactly this name, so it would stay pending",
                        check=context)]
    if len(producers) > 1:
        return [finding("block", "check_name_duplicated", "several jobs report this name; any of them could satisfy it",
                        check=context, workflows=[p for p, _, _ in producers])]
    path, key, flow = producers[0]
    job, out = flow["jobs"][key], []

    def block(code, detail, **facts):
        out.append(finding("block", code, detail, check=context, workflow=path, **facts))

    if "pull_request" not in flow["on"]:
        block("not_run_on_pull_requests", "the workflow has no pull_request trigger")
    trigger = flow["on"].get("pull_request") or {}
    if "paths" in trigger or "paths-ignore" in trigger:
        block("path_filtered", "pull requests outside the path filter would wait for this check for ever")
    branches, ignored = _listed(trigger.get("branches")), _listed(trigger.get("branches-ignore"))
    if (branches and not any(fnmatchcase(default_branch, b) for b in branches)) \
            or any(fnmatchcase(default_branch, b) for b in ignored):
        block("branch_filtered", "the trigger leaves out pull requests into the default branch")
    if "types" in trigger and not {"opened", "synchronize", "reopened"} <= set(_listed(trigger["types"])):
        block("events_filtered", "a new head would not be checked")
    needs = _listed(job.get("needs"))
    if (needs or "if" in job) and not _always(job):
        block("skip_counts_as_success", "the job can be skipped, and GitHub accepts a skipped job as passing; "
              "use exactly if: always()")
    script = "\n".join(str(s.get("run", "")) for s in job.get("steps", []) if isinstance(s, dict))
    unchecked = [n for n in needs if not re.search(rf"needs\.{re.escape(n)}\.result\b", script)]
    if unchecked:
        block("result_not_checked", "the job never reads these results, so their failure would pass", jobs=unchecked)
    lenient = [n for n in [key, *needs] if flow["jobs"].get(n, {}).get("continue-on-error")]
    if lenient:
        block("failure_tolerated", "continue-on-error reports a failed job as successful", jobs=lenient)
    left_out = sorted(set(flow["jobs"]) - set(needs) - {key}) if needs else []
    if left_out:
        block("job_not_aggregated", "these jobs of the same workflow do not affect the check", jobs=left_out)
    return out


def workflow_findings(contract, texts):
    workflows, out = {}, []
    for path, text in texts.items():
        flow = parse_workflow(text)
        if flow is None:
            out.append(finding("unknown", "workflow_unreadable", "not a readable workflow", workflow=path))
        else:
            workflows[path] = flow
    for state in ("required", "proposed"):
        for check in contract.get(state, []):
            out += [dict(f, state=state) for f in check_findings(check["context"], workflows,
                                                                 contract["default_branch"])]
    return out


# ------------------------------------------------------------------- rules

def classify_refusal(text):
    """A GitHub refusal as a code. The text itself is never reported: it can carry private names."""
    if re.search(r"upgrade to github", text, re.I):
        return "unsupported_by_plan"
    if re.search(r"HTTP 40[134]", text):
        return "not_permitted_or_absent"
    return "request_failed"


def gh_get(path, runner=subprocess.run):
    """``(data, None)`` or ``(None, refusal code)``."""
    try:
        done = runner(["gh", "api", "--method", "GET", path], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None, "request_failed"
    if done.returncode != 0:
        return None, classify_refusal(done.stderr + done.stdout)
    try:
        return json.loads(done.stdout), None
    except ValueError:
        return None, "request_failed"


def observe(repository, get=gh_get):
    """Everything this needs from GitHub, each part with its refusal if it was not readable."""
    if not REPOSITORY.fullmatch(repository):
        raise GovernanceError("repositories are named OWNER/NAME")
    seen, refused = {"rulesets": {}}, {}
    repo, refused["repository"] = get(f"repos/{repository}")
    branch = repo.get("default_branch") if isinstance(repo, dict) else None
    seen["default_branch"] = branch
    if branch:
        # The effective rules: every active ruleset that applies to this branch.
        seen["rules"], refused["rules"] = get(f"repos/{repository}/rules/branches/{branch}?per_page=100")
        for ident in sorted({r.get("ruleset_id") for r in seen["rules"] or [] if r.get("ruleset_id")}):
            data, refusal = get(f"repos/{repository}/rulesets/{ident}")
            seen["rulesets"][str(ident)] = data if data is not None else {"refused": refusal}
    seen["refused"] = {k: v for k, v in refused.items() if v}
    return seen


def rule_findings(contract, seen):
    refused = seen.get("refused", {})
    if "repository" in refused or not seen.get("default_branch"):
        return [finding("unknown", "repository_unreadable", "the repository could not be read",
                        reason=refused.get("repository", "request_failed"))]
    out = []
    if seen["default_branch"] != contract["default_branch"]:
        out.append(finding("block", "default_branch_changed", "the contract was reviewed for another branch",
                           expected=contract["default_branch"], found=seen["default_branch"]))
    if contract["enforcement"] == "operator-review":
        out.append(finding("info", "not_enforced_by_github", "an operator must check CI on the exact head "
                           "before merging; GitHub does not enforce it"))
        return out
    if "rules" in refused or not isinstance(seen.get("rules"), list):
        out.append(finding("unknown", "rules_unreadable", "branch rules could not be read, so nothing is claimed",
                           reason=refused.get("rules", "request_failed")))
        return out
    present = {r.get("type") for r in seen["rules"]}
    for rule in contract.get("rules", []):
        if rule not in present:
            out.append(finding("block", "rule_missing", "the default branch does not have this rule", rule=rule))
    enforced, strict = {}, False
    for rule in seen["rules"]:
        if rule.get("type") == "required_status_checks":
            parameters = rule.get("parameters") or {}
            strict = strict or bool(parameters.get("strict_required_status_checks_policy"))
            for check in parameters.get("required_status_checks", []):
                enforced.setdefault(check.get("context"), set()).add(check.get("integration_id"))
    for check in contract.get("required", []):
        sources = enforced.get(check["context"])
        if sources is None:
            out.append(finding("block", "check_not_enforced", "reviewed as required, but not required",
                               check=check["context"]))
        elif sources == {None}:
            out.append(finding("block", "check_source_unpinned", "any app with write access could report it",
                               check=check["context"]))
        elif check["app_id"] not in sources:
            out.append(finding("block", "check_wrong_source", "required from another app", check=check["context"],
                               expected=check["app_id"]))
    proposed = {c["context"] for c in contract.get("proposed", [])}
    for context in sorted(set(enforced) - {c["context"] for c in contract.get("required", [])}):
        out.append(finding("info" if context in proposed else "block",
                           "proposed_check_enforced" if context in proposed else "check_not_reviewed",
                           "required on GitHub but not in the contract's required list; update the contract",
                           check=context))
    for context in sorted(proposed - set(enforced)):
        out.append(finding("info", "proposed_check_not_enforced", "waiting for an operator decision", check=context))
    if enforced and not strict:
        out.append(finding("info", "stale_base_allowed", "a pull request may merge on checks that ran against an "
                           "older default branch"))
    for ident, ruleset in sorted(seen["rulesets"].items()):
        if "bypass_actors" not in ruleset:  # GitHub shows these only to an administrator
            out.append(finding("unknown", "bypass_not_visible", "an administrator must confirm who can bypass this "
                               "ruleset", ruleset=ident))
        elif ruleset["bypass_actors"]:
            out.append(finding("block", "bypass_allowed", "this ruleset has bypass actors", ruleset=ident,
                               count=len(ruleset["bypass_actors"])))
    return out


# --------------------------------------------------------------------- CLI

def report(repository, findings):
    counts = {s: sum(f["severity"] == s for f in findings) for s in SEVERITIES}
    # A proposed check that is not ready does not break what is enforced today.
    broken = any(f["severity"] == "block" and f.get("state") != "proposed" for f in findings)
    verdict = "NOT_MET" if broken else "UNKNOWN" if counts["unknown"] else "MET"
    return {"kind": "rootedops.ci_governance_report", "repository": repository, "verdict": verdict,
            "counts": counts, "findings": sorted(findings, key=lambda f: SEVERITIES.index(f["severity"]))}


def main(argv=None, get=gh_get):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("repository", help="OWNER/NAME, as listed in the contract")
    parser.add_argument("--contract", type=Path, default=CONTRACT)
    parser.add_argument("--checkout", type=Path, help="a checkout of that repository, to examine its workflows")
    parser.add_argument("--offline", action="store_true", help="examine only the workflows; contact nothing")
    args = parser.parse_args(argv)
    try:
        contract = validate_contract(json.loads(args.contract.read_text()))["repositories"].get(args.repository)
        if contract is None:
            raise GovernanceError("the contract does not cover this repository")
        if args.offline and not args.checkout:
            raise GovernanceError("--offline needs --checkout")
        findings = []
        if args.checkout:
            folder = args.checkout / ".github" / "workflows"
            texts = {p.name: p.read_text() for p in sorted(folder.glob("*.y*ml"))}
            findings += workflow_findings(contract, texts)
        if not args.offline:
            findings += rule_findings(contract, observe(args.repository, get))
    except (GovernanceError, OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    out = report(args.repository, findings)
    print(json.dumps(out, indent=2))
    return {"MET": 0, "NOT_MET": 1, "UNKNOWN": 3}[out["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
