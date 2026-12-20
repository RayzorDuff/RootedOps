"""Offline checks of the version-controlled catalog n8n workflows and their importer."""
import importlib.util
import json
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("install_n8n_workflows", ROOT / "scripts/install_n8n_workflows.py")
inst = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inst)

FILES = {name: json.loads((ROOT / name).read_text()) for name in inst.CATALOG_WORKFLOWS}


def by_type(workflow, suffix):
    return [n for n in workflow["nodes"] if n["type"].endswith("." + suffix)]


class CatalogWorkflowStructureTests(unittest.TestCase):
    def test_exports_are_inactive_fixed_and_free_of_shell_and_credentials(self):
        ids = set()
        for name, workflow in FILES.items():
            _, problems = inst.validate(ROOT / name)
            self.assertEqual([], problems, name)
            ids.add(workflow["id"])
            text = json.dumps(workflow)
            for forbidden in ("executeCommand", "Bearer ey", "Basic ", "password", "docker.sock", "/bin/sh"):
                self.assertNotIn(forbidden, text, name)
            self.assertEqual("v1", workflow["settings"]["executionOrder"])
        self.assertEqual(3, len(ids))

    def test_dispatchers_call_only_the_configured_endpoint_with_env_secrets(self):
        for name, env in (("n8n/RootedOps - Catalog Requests.json", "COMMERCE_CATALOG_REQUESTS"),
                          ("n8n/RootedOps - Catalog Item Groups.json", "COMMERCE_CATALOG_METADATA")):
            workflow = FILES[name]
            [http] = by_type(workflow, "httpRequest")
            params = http["parameters"]
            self.assertEqual("POST", params["method"])
            self.assertEqual(f"={{{{ `${{$env.{env}_URL}}/v1/run` }}}}", params["url"])
            headers = {h["name"]: h["value"] for h in params["headerParameters"]["parameters"]}
            self.assertEqual(f"={{{{ `Bearer ${{$env.{env}_TOKEN}}` }}}}", headers["Authorization"])
            self.assertIn("$execution.id", headers["X-Correlation-Id"])
            self.assertTrue(params["options"]["response"]["response"]["neverError"])
            self.assertLess(params["options"]["timeout"], 290000)  # below the unit's RuntimeMaxSec
            body = json.loads(params["jsonBody"])
            self.assertLessEqual(set(body), {"interval_seconds", "limit", "max_age_hours"})
            [schedule] = by_type(workflow, "scheduleTrigger")
            minutes = schedule["parameters"]["rule"]["interval"][0]["minutesInterval"]
            self.assertEqual(body["interval_seconds"], minutes * 60)
            [call] = by_type(workflow, "executeWorkflow")
            self.assertEqual(FILES["n8n/RootedOps - Catalog Run Outcomes.json"]["id"], call["parameters"]["workflowId"])
            self.assertEqual("none", workflow["settings"]["saveDataSuccessExecution"])

    def test_item_group_cadence_meets_the_freshness_rule(self):
        workflow = FILES["n8n/RootedOps - Catalog Item Groups.json"]
        body = json.loads(by_type(workflow, "httpRequest")[0]["parameters"]["jsonBody"])
        self.assertLessEqual(body["max_age_hours"], 12)  # refreshed well inside the 24-hour freshness window

    def test_classifier_quiet_on_idle_busy_disabled_and_loud_otherwise(self):
        workflow = FILES["n8n/RootedOps - Catalog Requests.json"]
        code = by_type(workflow, "code")[0]["parameters"]["jsCode"]
        harness = """
const code = %s;
function run(json) {
  const fn = new Function('$input', '$execution', code);
  try { return {ok: fn({first: () => ({json})}, {id: '42'})}; } catch (e) { return {error: e.message}; }
}
const cases = {
  idle: run({statusCode: 200, body: {status: 'idle'}}),
  busy: run({statusCode: 409, body: {status: 'busy'}}),
  disabled: run({statusCode: 503, body: {status: 'disabled'}}),
  work: run({statusCode: 200, body: {status: 'attention', processed: [{request_id: 'r'}]}}),
  unauthorized: run({statusCode: 401, body: {status: 'unauthorized'}}),
  failed: run({statusCode: 502, body: {status: 'error', error: 'OperationalError'}}),
  unreachable: run({error: {message: 'connect ECONNREFUSED'}}),
};
console.log(JSON.stringify(cases));
""" % json.dumps(code)
        try:
            out = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True, timeout=30)
        except FileNotFoundError:
            self.skipTest("node is not installed")
        cases = json.loads(out.stdout)
        for quiet in ("idle", "busy", "disabled"):
            self.assertEqual([], cases[quiet]["ok"], quiet)
        self.assertEqual("n8n-42", cases["work"]["ok"][0]["json"]["correlation_id"])
        self.assertIn("HTTP 401", cases["unauthorized"]["error"])
        self.assertIn("OperationalError", cases["failed"]["error"])
        self.assertIn("unreachable", cases["unreachable"]["error"])


class FakeN8n:
    def __init__(self, installed=None):
        self.installed = dict(installed or {})
        self.imported = []

    def state(self, workflow_id):
        return self.installed.get(workflow_id)

    def import_workflow(self, workflow_id, raw):
        self.imported.append(workflow_id)
        self.installed[workflow_id] = {"id": workflow_id, "active": False}


class InstallerTests(unittest.TestCase):
    def paths(self):
        return [ROOT / p for p in inst.CATALOG_WORKFLOWS]

    def test_dry_run_reports_without_importing(self):
        n8n = FakeN8n()
        report = inst.install(self.paths(), n8n, dry_run=True)
        self.assertTrue(report["ok"])
        self.assertEqual([], n8n.imported)

    def test_import_order_and_reactivation_report(self):
        n8n = FakeN8n({"RoCatRequests001": {"id": "RoCatRequests001", "active": True}})
        report = inst.install(self.paths(), n8n)
        self.assertEqual(["RoCatOutcomes001", "RoCatRequests001", "RoCatMetadata001"], n8n.imported)
        flagged = [w["id"] for w in report["workflows"] if w["reactivate_in_editor"]]
        self.assertEqual(["RoCatRequests001"], flagged)

    def test_missing_sub_workflow_and_unsafe_export_block_import(self):
        n8n = FakeN8n()
        report = inst.install(self.paths()[1:2], n8n)
        self.assertFalse(report["ok"])
        self.assertEqual([], n8n.imported)
        bad = Path(self.id().replace(".", "_") + ".json")
        tmp = ROOT / "tests" / bad
        try:
            workflow = dict(FILES[inst.CATALOG_WORKFLOWS[0]], active=True)
            workflow["nodes"] = workflow["nodes"] + [{"name": "Shell", "type": "n8n-nodes-base.executeCommand",
                                                      "parameters": {}}]
            tmp.write_text(json.dumps(workflow))
            _, problems = inst.validate(tmp)
        finally:
            tmp.unlink(missing_ok=True)
        self.assertEqual(2, len(problems))

    def test_cli_uses_fixed_argument_vectors(self):
        calls = []

        def run(command, input=None, capture_output=True, check=False):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, b"[]", b"")
        n8n = inst.N8n("n8n", run=run)
        n8n.import_workflow("RoCatRequests001", b"{}")
        self.assertEqual(["docker", "exec", "-i", "n8n", "sh", "-c",
                          "umask 077 && cat > /tmp/rootedops-workflow-RoCatRequests001.json"], calls[0])
        self.assertEqual(["docker", "exec", "n8n", "rm", "-f", "/tmp/rootedops-workflow-RoCatRequests001.json"],
                         calls[-1])
        with self.assertRaises(ValueError):
            inst.N8n("n8n; rm -rf /")


if __name__ == "__main__":
    unittest.main()
