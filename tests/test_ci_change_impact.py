"""Selection of CI suites, and the gates that keep a selected suite from being skipped silently."""
import importlib.util
import itertools
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ci_change_impact", ROOT / "scripts/ci_change_impact.py")
impact = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(impact)

ALL = set(impact.SUITES)
CASES = {
    "AgentWorks only": (["scripts/agentworks_chat.py", "tests/test_agentworks_chat.py",
                         "docker/omnigent/enforcement/rootedops_authz.py", "docs/agentworks/CHANGELOG.md"],
                        {"agentworks", "agentworks_unit"}),
    "payroll only": (["erpnext/apps/rootedops_payroll/rootedops_payroll/services/payroll_engine.py",
                      "scripts/payroll_acceptance_ci.sh"], {"payroll", "erpnext_image"}),
    "commerce only": (["integrations/commerce/cash_orders.py",
                       "erpnext/apps/rootedops_commerce/rootedops_commerce/routine_cash.py"],
                      {"commerce", "commerce_foundation", "erpnext_image", "host_recovery", "agentworks_unit"}),
    "SignatureGate only": (["scripts/signaturegate_deploy.py", "config/signaturegate/flows.json",
                            ".github/workflows/signaturegate-deployment.yml"], set()),
    "coordinated deployment tooling": (["scripts/deployment_orchestrator.py", "tests/signaturegate_acceptance.py"],
                                       {"agentworks", "agentworks_unit", "commerce_foundation", "host_recovery"}),
    "a new workflow": ([".github/workflows/appsmith-git-qualification.yml"], set()),
    "ChatGPT migration": (["integrations/omnigent_migration/planner.py"], {"agentworks", "agentworks_unit"}),
    "SignatureGate cash deposit flow": (["n8n/SignatureGate - Cash Deposit to ERPNext.json"], {"payroll"}),
    "documentation only": (["README.md", "docs/operations/payroll-tax-rules.md", "CHANGELOG.md"], set()),
    "main compose file": (["docker/docker-compose.yml"], ALL),
    "environment template": ([".env.example"], ALL),
    "backup tooling": (["backup/backup-stack.sh"], ALL),
    "shared image": (["docker/erpnext-custom.Dockerfile"], ALL),
    "a path no rule knows": (["scripts/something_new.py"], ALL),
    "documentation with one shared file": (["README.md", "linode_bootstrap.sh"], ALL),
    "the selection itself": (["scripts/ci_change_impact.py"], ALL),
    "a release version": (["VERSION"], ALL),
}


class SelectionTests(unittest.TestCase):
    def test_representative_changes(self):
        for name, (paths, expected) in CASES.items():
            with self.subTest(name):
                self.assertEqual(set(impact.select(paths)), expected)

    def test_anything_but_an_ordinary_pull_request_runs_everything(self):
        for event in ("push", "schedule", "workflow_dispatch", "merge_group", ""):
            self.assertEqual(set(impact.decide(event, "")[0]), ALL, event)
        self.assertEqual(set(impact.decide("pull_request", "release/agentworks-0.1.3")[0]), ALL)
        self.assertEqual(set(impact.decide("pull_request", "topic", "no-such-revision", "HEAD")[0]), ALL)
        self.assertEqual(set(impact.select([])), ALL)

    def test_every_file_a_workflow_reaches_selects_its_suite(self):
        tracked = set(subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True,
                                     check=True).stdout.splitlines())
        for suite, (workflow, jobs) in SELECTORS.items():
            with self.subTest(suite):
                missed = sorted(p for p in closure(workflow, jobs, tracked)
                                if suite not in impact.affected(p) and not p.endswith(".md"))
                self.assertEqual(missed, [])

    def test_a_moved_file_counts_at_both_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            def git(*args):
                subprocess.run(["git", "-C", folder, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                               check=True, capture_output=True)
            git("init", "-q")
            (Path(folder) / "shared.py").write_text("x = 1\n")
            git("add", "-A"), git("commit", "-qm", "one")
            (Path(folder) / "docs").mkdir()
            (Path(folder) / "shared.py").rename(Path(folder) / "docs/shared.py")
            git("add", "-A"), git("commit", "-qm", "two")
            run = subprocess.run(["git", "-C", folder, "diff", "--name-only", "--no-renames", "HEAD^1", "HEAD"],
                                 capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(sorted(run), ["docs/shared.py", "shared.py"])
        self.assertEqual(set(impact.select(run)), ALL)


# Each selector, its workflow and the job it starts (None: every job of the workflow).
SELECTORS = {"payroll": ("erpnext-payroll-acceptance.yml", None), "commerce": ("commerce-integration.yml", None),
             "commerce_foundation": ("commerce-foundation.yml", None), "erpnext_image": ("erpnext-image.yml", None),
             "agentworks_unit": ("agentworks.yml", ("agentworks",)),
             "agentworks": ("agentworks.yml", ("worker-isolation", "deployment", "omnigent-integration")),
             "host_recovery": ("host-recovery.yml", None)}


def references(path, tracked, text=None):
    """What running a workflow, script or test executes: a heuristic over commands, imports and test patterns.

    Workflows, shell scripts and tests name what they run by path. In other Python only imports count, because
    scripts also list paths they merely record. The Makefile is not followed: its recipes compile many files."""
    text = (ROOT / path).read_text(encoding="utf-8", errors="replace") if text is None else text
    found = set()
    if not path.endswith(".py") or path.startswith("tests/"):
        found |= set(re.findall(r"(?:scripts|tests)/[A-Za-z0-9_./-]+\.(?:py|sh)", text)) & tracked
    for match in re.finditer(r"^\s*(?:from|import)\s+([a-z_][a-z0-9_]*)", text, re.M):
        found |= {p for p in (f"scripts/{match[1]}.py", f"tests/{match[1]}.py") if p in tracked}
    for pattern in re.findall(r"-p[ =]+[\"']?(test_[A-Za-z0-9_*]+\.py)", text):
        found |= {p for p in tracked if impact.fnmatchcase(p, f"tests/{pattern}")}
    make = re.findall(r"\bmake ([a-z][a-z-]+)", text) if path.startswith(".github/") else []
    for target in make:
        found.add("Makefile")
        recipe = re.search(rf"^{target}:.*\n((?:\t.*\n)+)", (ROOT / "Makefile").read_text(), re.M)
        for pattern in re.findall(r"-p [\"']?(test_[A-Za-z0-9_*]+\.py)", recipe[1] if recipe else ""):
            found |= {p for p in tracked if impact.fnmatchcase(p, f"tests/{pattern}")}
    return found


def closure(workflow, jobs, tracked):
    """Everything the workflow, or just the named jobs of it, runs."""
    start = f".github/workflows/{workflow}"
    if jobs:
        document = yaml.safe_load((ROOT / start).read_text())
        text = "\n".join(step.get("run", "") for job in jobs for step in document["jobs"][job]["steps"])
        first = references(start, tracked, text)
    else:
        first = references(start, tracked)
    seen, waiting = {start}, [(start, path) for path in first]
    while waiting:
        parent, path = waiting.pop()
        if path in seen or (parent, path) in LAZY:
            continue
        seen.add(path)
        if path.endswith((".py", ".sh")):
            waiting += [(path, found) for found in references(path, tracked)]
    return seen


# An import that runs only for commands no selected suite uses: host_recovery loads the orchestrator for
# "deploy-*" only, while the suites read its version pins.
LAZY = {("scripts/host_recovery.py", "scripts/deployment_orchestrator.py")}


GATED = {"erpnext-payroll-acceptance.yml": "ERPNext Payroll Lifecycle Acceptance",
         "agentworks.yml": "AgentWorks Acceptance", "commerce-integration.yml": "Commerce Integration Acceptance",
         "commerce-foundation.yml": "Commerce Foundation Acceptance",
         "erpnext-image.yml": "ERPNext Image Acceptance", "host-recovery.yml": "Fresh Host Recovery Acceptance"}


class GateTests(unittest.TestCase):
    def workflow(self, name):
        document = yaml.safe_load((ROOT / ".github/workflows" / name).read_text())
        return document.get("on", document.get(True)), document["jobs"]

    def test_every_gated_workflow_always_reports_and_covers_all_its_jobs(self):
        for name, label in GATED.items():
            with self.subTest(name):
                on, jobs = self.workflow(name)
                self.assertFalse((on["pull_request"] or {}).get("paths"), "a filtered workflow never reports")
                self.assertTrue({"schedule", "workflow_dispatch", "push"} <= set(on))
                [gate] = [j for j in jobs.values() if j.get("name") == label]
                self.assertEqual(gate["if"], "always()")
                self.assertEqual(set(gate["needs"]), {k for k, j in jobs.items() if j is not gate})
                for key, job in jobs.items():
                    if job is not gate and key != "impact":
                        self.assertIn("needs.impact.outputs.", job["if"], key)

    def test_a_gate_passes_only_when_jobs_match_the_selection(self):
        outcomes = ("success", "failure", "cancelled", "skipped")
        for name, label in GATED.items():
            _on, jobs = self.workflow(name)
            [gate] = [j for j in jobs.values() if j.get("name") == label]
            names = [n for n in gate["needs"] if n != "impact"]
            script = gate["steps"][0]["run"]
            selector = {n: re.search(r"needs\.impact\.outputs\.(\w+)", jobs[n]["if"])[1] for n in names}
            shown = names if len(names) < 3 else names[:2]  # the others end as wanted
            outputs = sorted(set(selector.values()))
            for detector, *choice in itertools.product(outcomes, *[("true", "false", "")] * len(outputs)):
                selected = dict(zip(outputs, choice))
                usual = {n: "success" if selected[selector[n]] == "true" else "skipped" for n in names}
                for results in itertools.product(outcomes, repeat=len(shown)):
                    values = usual | dict(zip(shown, results))
                    text = script.replace("${{ needs.impact.result }}", detector)
                    for output, value in selected.items():
                        text = text.replace("${{ needs.impact.outputs.%s }}" % output, value)
                    for job, result in values.items():
                        text = text.replace("${{ needs.%s.result }}" % job, result)
                    self.assertNotIn("${{", text)
                    passed = subprocess.run(["bash", "-e", "-c", text], capture_output=True).returncode == 0
                    want = detector == "success" and "" not in choice and values == usual
                    self.assertEqual(passed, want, (name, detector, selected, values))


if __name__ == "__main__":
    unittest.main()
