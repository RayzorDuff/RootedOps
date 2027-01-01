import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ci_governance", ROOT / "scripts" / "agentworks_ci_governance.py")
gov = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gov)

REPO = "example/project"
ENTRY = {"default_branch": "main", "enforcement": "ruleset", "rules": ["deletion", "pull_request"],
         "required": [{"context": "Acceptance", "app_id": 15368}]}
GATE = """
on: {pull_request: }
jobs:
  select: {runs-on: x, steps: [{run: 'true'}]}
  suite: {needs: select, if: "needs.select.outputs.run == 'true'", strategy: {matrix: {v: [1, 2]}}, steps: []}
  gate:
    name: Acceptance
    needs: [select, suite]
    if: always()
    steps:
      - run: test '${{ needs.select.result }}' = success && test '${{ needs.suite.result }}' = success
"""


def rules(checks=({"context": "Acceptance", "integration_id": 15368},), strict=True):
    return [{"type": "deletion", "ruleset_id": 1}, {"type": "pull_request", "ruleset_id": 1},
            {"type": "required_status_checks", "ruleset_id": 1, "parameters": {
                "strict_required_status_checks_policy": strict, "required_status_checks": list(checks)}}]


def github(**replies):
    """A stand-in for gh: reply by the last part of the path, as (data, refusal)."""
    replies = {"project": ({"default_branch": "main"}, None), "main": (rules(), None),
               "1": ({"id": 1, "bypass_actors": []}, None), **replies}
    return lambda path: replies[path.split("?")[0].rsplit("/", 1)[1]]


class Case(unittest.TestCase):
    def codes(self, findings, severity=None):
        return [f["code"] for f in findings if severity in (None, f["severity"])]

    def rule_codes(self, entry=ENTRY, severity=None, **replies):
        return self.codes(gov.rule_findings(entry, gov.observe(REPO, github(**replies))), severity)

    def workflow_codes(self, text=GATE, entry=ENTRY, **more):
        return self.codes(gov.workflow_findings(entry, {"ci.yml": text, **more}))


class WorkflowTests(Case):
    def test_an_aggregate_gate_over_a_skipped_matrix_is_sound(self):
        self.assertEqual(self.workflow_codes(), [])

    def test_each_way_a_required_check_can_hang_or_pass_wrongly(self):
        trigger = "on: {pull_request: }"
        cases = {
            "path_filtered": (trigger, "on: {pull_request: {paths: ['src/**']}}"),
            "branch_filtered": (trigger, "on: {pull_request: {branches: ['release/*']}}"),
            "events_filtered": (trigger, "on: {pull_request: {types: [opened]}}"),
            "not_run_on_pull_requests": (trigger, "on: push"),
            "skip_counts_as_success": ("    if: always()\n", ""),
            "result_not_checked": (" && test '${{ needs.suite.result }}' = success", ""),
            "failure_tolerated": ("suite: {", "suite: {continue-on-error: true, "),
            "job_not_aggregated": ("  gate:\n", "  extra: {steps: []}\n  gate:\n"),
            "check_not_produced": ("name: Acceptance", "name: Renamed"),
        }
        for code, (old, new) in cases.items():
            with self.subTest(code):
                self.assertIn(old, GATE)
                self.assertEqual(self.workflow_codes(GATE.replace(old, new)), [code])

    def test_always_combined_with_a_condition_can_still_skip(self):
        self.assertEqual(self.workflow_codes(GATE.replace("if: always()", "if: always() && github.actor != 'x'")),
                         ["skip_counts_as_success"])
        self.assertEqual(self.workflow_codes(GATE.replace("if: always()", "if: ${{ always() }}")), [])

    def test_the_same_name_in_two_workflows_is_ambiguous(self):
        self.assertEqual(self.workflow_codes(**{"other.yml": GATE}), ["check_name_duplicated"])

    def test_a_matrix_job_never_reports_its_bare_name(self):
        text = "on: pull_request\njobs: {a: {name: Acceptance, strategy: {matrix: {v: [1]}}, steps: []}}"
        self.assertEqual(self.workflow_codes(text), ["check_not_produced"])

    def test_an_unreadable_workflow_is_unknown(self):
        found = gov.workflow_findings(ENTRY, {"ci.yml": GATE, "bad.yml": "jobs: ["})
        self.assertEqual([(f["severity"], f["workflow"]) for f in found], [("unknown", "bad.yml")])


class RuleTests(Case):
    def test_matching_rules_have_no_findings(self):
        self.assertEqual(self.rule_codes(), [])

    def test_checks_from_the_wrong_or_any_source(self):
        def with_source(ident):
            return {"main": (rules([{"context": "Acceptance", "integration_id": ident}]), None)}
        self.assertEqual(self.rule_codes(**with_source(99)), ["check_wrong_source"])
        self.assertEqual(self.rule_codes(**with_source(None)), ["check_source_unpinned"])

    def test_drift_in_both_directions(self):
        other = rules([{"context": "Unreviewed", "integration_id": 15368}])[1:]
        self.assertEqual(self.rule_codes(main=(other, None)),
                         ["rule_missing", "check_not_enforced", "check_not_reviewed"])
        self.assertEqual(self.rule_codes(project=({"default_branch": "master"}, None), master=(rules(), None)),
                         ["default_branch_changed"])

    def test_proposed_checks_are_information(self):
        entry = dict(ENTRY, proposed=[{"context": "Next", "app_id": 15368}])
        self.assertEqual(self.rule_codes(entry), ["proposed_check_not_enforced"])
        self.assertEqual(self.rule_codes(entry, main=(rules(strict=False), None)),
                         ["proposed_check_not_enforced", "stale_base_allowed"])

    def test_bypass_is_reported_or_unknown_never_assumed_absent(self):
        self.assertEqual(self.rule_codes(**{"1": ({"bypass_actors": [{"actor_id": 5}]}, None)}), ["bypass_allowed"])
        for reply in (({"id": 1}, None), (None, "not_permitted_or_absent")):
            self.assertEqual(self.rule_codes(severity="unknown", **{"1": reply}), ["bypass_not_visible"])

    def test_unreadable_rules_are_unknown(self):
        self.assertEqual(self.rule_codes(severity="unknown", main=(None, "unsupported_by_plan")), ["rules_unreadable"])
        self.assertEqual(self.rule_codes(project=(None, "not_permitted_or_absent")), ["repository_unreadable"])

    def test_a_private_repository_without_rulesets_claims_no_enforcement(self):
        entry = dict(ENTRY, enforcement="operator-review")
        self.assertEqual(self.rule_codes(entry, main=(None, "unsupported_by_plan")), ["not_enforced_by_github"])


class CommandTests(Case):
    def test_only_get_requests_and_no_refusal_text(self):
        calls = []

        def runner(argv, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 1, "", "gh: Not Found (HTTP 404) ghs_secret private-name")
        self.assertEqual(gov.gh_get("repos/x/y", runner), (None, "not_permitted_or_absent"))
        self.assertEqual(calls[0][:4], ["gh", "api", "--method", "GET"])
        self.assertEqual(gov.classify_refusal("Upgrade to GitHub Pro (HTTP 403)"), "unsupported_by_plan")

    def test_verdicts_and_exit_codes(self):
        def run(get):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = gov.main(["RayzorDuff/RootedOps"], get=get)
            return code, json.loads(out.getvalue())["verdict"]
        payroll = {"context": "ERPNext Payroll Lifecycle Acceptance", "integration_id": 15368}
        good = [*rules([payroll]), {"type": "non_fast_forward", "ruleset_id": 1}]
        ready = github(RootedOps=({"default_branch": "main"}, None), main=(good, None))
        self.assertEqual(run(ready), (0, "MET"))
        hidden = github(RootedOps=({"default_branch": "main"}, None), main=(good, None), **{"1": ({}, None)})
        self.assertEqual(run(hidden), (3, "UNKNOWN"))
        self.assertEqual(run(github(RootedOps=({"default_branch": "main"}, None))), (1, "NOT_MET"))

    def test_a_proposed_check_that_is_not_ready_does_not_fail_the_contract(self):
        found = [gov.finding("block", "check_not_produced", "", state="proposed")]
        self.assertEqual(gov.report(REPO, found)["verdict"], "MET")
        self.assertEqual(gov.report(REPO, [dict(found[0], state="required")])["verdict"], "NOT_MET")

    def test_a_malformed_contract_is_refused(self):
        good = {"kind": gov.KIND, "schema_version": 1, "repositories": {REPO: ENTRY}}
        gov.validate_contract(good)
        for change in ({"enforcement": "trust"}, {"required": [{"context": "A"}]}, {"required": ENTRY["required"] * 2}):
            bad = copy.deepcopy(good)
            bad["repositories"][REPO].update(change)
            with self.assertRaises(gov.GovernanceError):
                gov.validate_contract(bad)


class ThisRepositoryTests(Case):
    def test_required_and_proposed_checks_are_sound_here(self):
        contract = gov.validate_contract(json.loads(gov.CONTRACT.read_text()))["repositories"]["RayzorDuff/RootedOps"]
        texts = {p.name: p.read_text() for p in (ROOT / ".github" / "workflows").glob("*.yml")}
        self.assertEqual(gov.workflow_findings(contract, texts), [])


if __name__ == "__main__":
    unittest.main()
