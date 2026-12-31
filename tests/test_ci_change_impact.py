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
                        {"agentworks"}),
    "payroll only": (["erpnext/apps/rootedops_payroll/rootedops_payroll/services/payroll_engine.py",
                      "scripts/payroll_acceptance_ci.sh"], {"payroll", "erpnext_image"}),
    "commerce only": (["integrations/commerce/cash_orders.py",
                       "erpnext/apps/rootedops_commerce/rootedops_commerce/routine_cash.py"],
                      {"commerce", "erpnext_image", "host_recovery"}),
    "SignatureGate only": (["scripts/signaturegate_deploy.py", "tests/test_signaturegate_deploy.py"], set()),
    "SignatureGate cash deposit flow": (["n8n/SignatureGate - Cash Deposit to ERPNext.json"], {"payroll"}),
    "documentation only": (["README.md", "docs/operations/payroll-tax-rules.md", "CHANGELOG.md"], set()),
    "main compose file": (["docker/docker-compose.yml"], ALL),
    "environment template": ([".env.example"], ALL),
    "backup tooling": (["backup/backup-stack.sh"], ALL),
    "shared image": (["docker/erpnext-custom.Dockerfile"], ALL),
    "a path no rule knows": (["scripts/something_new.py"], ALL),
    "documentation with one shared file": (["README.md", "Makefile"], ALL),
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

    def test_no_suite_reads_a_file_whose_change_would_not_select_it(self):
        tracked = set(subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True,
                                     check=True).stdout.splitlines())
        readers = {"agentworks": ("tests/test_agentworks_*", "tests/test_ai_*", "tests/test_omnigent*",
                                  "tests/test_*authz*", "scripts/agentworks_*"),
                   "payroll": ("scripts/payroll_*", "tests/browser/payroll_*"),
                   "commerce": ("tests/test_commerce*", "scripts/commerce*")}
        missed = []
        for suite, patterns in readers.items():
            for source in sorted(p for p in tracked if any(impact.fnmatchcase(p, q) for q in patterns)):
                text = (ROOT / source).read_text(encoding="utf-8", errors="replace")
                for found in re.findall(r"[\"'(/ ]((?:docker|config|integrations|erpnext|n8n|scripts|wordpress|backup)"
                                        r"/[A-Za-z0-9_./-]+\.[a-z]+)", text):
                    # A file no suite owns by rule affects them all, so only narrowed files can be missed.
                    if found in tracked and suite not in impact.affected(found):
                        missed.append(f"{suite}: {source} reads {found}")
        self.assertEqual(missed, [])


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
            shown = names if len(names) < 3 else names[:2]  # the others stay successful or skipped
            for selected, detector in itertools.product(("true", "false", ""), outcomes):
                usual = "success" if selected == "true" else "skipped"
                for results in itertools.product(outcomes, repeat=len(shown)):
                    values = dict.fromkeys(names, usual) | dict(zip(shown, results))
                    text = script.replace("${{ needs.impact.result }}", detector)
                    text = re.sub(r"\$\{\{ needs\.impact\.outputs\.\w+ \}\}", selected, text)
                    for job, result in values.items():
                        text = text.replace("${{ needs.%s.result }}" % job, result)
                    self.assertNotIn("${{", text)
                    passed = subprocess.run(["bash", "-e", "-c", text], capture_output=True).returncode == 0
                    want = (detector == "success" and selected in ("true", "false")
                            and all(v == usual for v in values.values()))
                    self.assertEqual(passed, want, (name, selected, detector, values))


if __name__ == "__main__":
    unittest.main()
