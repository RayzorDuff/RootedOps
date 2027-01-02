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
        self.assertEqual(4, len(ids))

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
            # Successful (including idle) and manual executions are retained so operators can see runs.
            self.assertEqual("all", workflow["settings"]["saveDataSuccessExecution"])
            self.assertEqual("all", workflow["settings"]["saveDataErrorExecution"])
            self.assertTrue(workflow["settings"]["saveManualExecutions"])
            [switch] = by_type(workflow, "switch")
            outputs = workflow["connections"][switch["name"]]["main"]
            routed = {rule["value2"]: outputs[rule["output"]][0]["node"]
                      for rule in switch["parameters"]["rules"]["rules"]}
            self.assertEqual("Execute - Record Run Outcome", routed["processed"])
            self.assertTrue(routed["idle"].startswith("Idle"))
            self.assertTrue(routed["busy"].startswith("Busy"))

    def test_item_group_cadence_meets_the_freshness_rule(self):
        workflow = FILES["n8n/RootedOps - Catalog Item Groups.json"]
        body = json.loads(by_type(workflow, "httpRequest")[0]["parameters"]["jsonBody"])
        self.assertLessEqual(body["max_age_hours"], 12)  # refreshed well inside the 24-hour freshness window

    def test_exports_match_their_generator(self):
        result = subprocess.run(["python3", str(ROOT / "scripts/render_catalog_n8n_workflows.py"), "--check"],
                                capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_classifier_names_every_outcome(self):
        workflow = FILES["n8n/RootedOps - Catalog Requests.json"]
        code = by_type(workflow, "code")[0]["parameters"]["jsCode"]
        harness = """
const code = %s;
function run(json) {
  const custom = {};
  const fn = new Function('$input', '$execution', code);
  const execution = {id: '42', customData: {set: (k, v) => { custom[k] = v; }}};
  try { return {ok: fn({first: () => ({json})}, execution), custom}; } catch (e) { return {error: e.message, custom}; }
}
const cases = {
  idle: run({statusCode: 200, body: {status: 'idle'}}),
  busy: run({statusCode: 409, body: {status: 'busy'}}),
  backoff: run({statusCode: 200, body: {status: 'backoff', observed_at: 't'}}),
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
        for outcome in ("idle", "busy", "backoff"):
            self.assertEqual(outcome, cases[outcome]["ok"][0]["json"]["outcome"], outcome)
            self.assertEqual(outcome, cases[outcome]["custom"]["outcome"], outcome)
        self.assertIn("disabled", cases["disabled"]["error"])
        self.assertEqual("disabled", cases["disabled"]["custom"]["outcome"])
        self.assertEqual("processed", cases["work"]["ok"][0]["json"]["outcome"])
        self.assertEqual("n8n-42", cases["work"]["ok"][0]["json"]["correlation_id"])
        self.assertEqual("1", cases["work"]["custom"]["settled"])
        self.assertIn("HTTP 401", cases["unauthorized"]["error"])
        self.assertIn("OperationalError", cases["failed"]["error"])
        self.assertIn("unreachable", cases["unreachable"]["error"])


class CatalogLookupWorkflowTests(unittest.TestCase):
    PATH = ROOT / "n8n/RootedOps - Catalog Lookup.json"

    def setUp(self):
        self.workflow = json.loads(self.PATH.read_text())

    def test_webhook_needs_a_credential_and_stores_no_execution_data(self):
        self.assertEqual([], inst.validate(self.PATH)[1])
        [hook] = by_type(self.workflow, "webhook")
        self.assertEqual(("headerAuth", "POST", "responseNode"), tuple(
            hook["parameters"][k] for k in ("authentication", "httpMethod", "responseMode")))
        settings = self.workflow["settings"]
        self.assertEqual(("none", "none", False, False), tuple(settings[k] for k in (
            "saveDataSuccessExecution", "saveDataErrorExecution", "saveManualExecutions", "saveExecutionProgress")))
        # The default installation does not include it: it needs a credential chosen by an administrator.
        self.assertNotIn("n8n/RootedOps - Catalog Lookup.json", inst.CATALOG_WORKFLOWS)

    def test_calls_are_fixed_and_take_nothing_from_the_caller(self):
        calls = by_type(self.workflow, "httpRequest")
        self.assertEqual(["={{ `${$env.COMMERCE_CATALOG_METADATA_URL}/v1/run` }}",
                          "={{ `${$env.COMMERCE_CATALOG_REQUESTS_URL}/v1/categories` }}"],
                         [c["parameters"]["url"] for c in calls])
        for call in calls:
            text = json.dumps(call)
            for source in ("$json", "$input", "$(", "$node"):
                self.assertNotIn(source, text)
            self.assertFalse(call["retryOnFail"])
        self.assertLess(sum(c["parameters"]["options"]["timeout"] for c in calls), 60000)

    def test_every_answer_becomes_one_state_per_list(self):
        [code] = by_type(self.workflow, "code")
        harness = """
const code = %s;
const run = (groups, categories) => new Function('$', '$execution', code)(
  name => ({first: () => ({json: name.includes('ERPNext') ? groups : categories})}), {id: '42'})[0].json;
const ok = {statusCode: 200, body: {status: 'ok', refreshed: true}};
console.log(JSON.stringify([
  run(ok, {statusCode: 200, body: {status: 'idle', refreshed: false}}),
  run({statusCode: 200, body: {status: 'ok', refreshed: true, warning: 'Tax classifications were not refreshed: HTTP 403'}}, ok),
  run({statusCode: 200, body: {status: 'backoff'}}, {statusCode: 503, body: {status: 'disabled'}}),
  run({statusCode: 409, body: {status: 'busy'}}, {error: {message: 'connect ECONNREFUSED 10.0.0.1'}}),
  run({statusCode: 502, body: {status: 'error', error: 'HTTP 500'}}, {statusCode: 401, body: {}}),
]));
""" % json.dumps(code["parameters"]["jsCode"])
        try:
            out = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True, timeout=30)
        except FileNotFoundError:
            self.skipTest("node is not installed")
        results = json.loads(out.stdout)
        states = [tuple(r["lists"][k]["state"] for k in ("item_groups", "tax_classifications", "categories"))
                  for r in results]
        self.assertEqual([("refreshed", "refreshed", "current"), ("refreshed", "failed", "refreshed"),
                          ("retry_later", "retry_later", "disabled"), ("running", "running", "failed"),
                          ("failed", "failed", "failed")], states)
        self.assertEqual(["ok", "partial", "partial", "partial", "partial"], [r["status"] for r in results])
        self.assertNotIn("10.0.0.1", out.stdout)
        self.assertEqual("n8n-42", results[0]["correlation_id"])


class FakeN8n:
    def __init__(self, installed=None, version="3.6.8"):
        self.installed = dict(installed or {})
        self.imported, self.published, self.unpublished = [], [], []
        self._version = version

    def version(self):
        return self._version

    def export(self, workflow_id):
        return self.installed.get(workflow_id)

    state = export

    def import_workflow(self, workflow_id, raw):
        self.imported.append(workflow_id)
        data = json.loads(raw)
        self.installed[workflow_id] = dict(data, active=False, activeVersionId=None, versionId="v-" + workflow_id)

    def publish(self, workflow_id):
        self.published.append(workflow_id)
        self.installed[workflow_id] = dict(self.installed[workflow_id], active=True,
                                          activeVersionId=self.installed[workflow_id]["versionId"])

    def unpublish(self, workflow_id):
        self.unpublished.append(workflow_id)
        self.installed[workflow_id] = dict(self.installed[workflow_id], active=False, activeVersionId=None)


class InstallerTests(unittest.TestCase):
    def paths(self):
        return [ROOT / p for p in inst.CATALOG_WORKFLOWS]

    def test_dry_run_reports_without_importing(self):
        n8n = FakeN8n()
        report = inst.install(self.paths(), n8n, dry_run=True)
        self.assertTrue(report["ok"])
        self.assertEqual("3.6.8", report["n8n_version"])
        self.assertEqual({"create"}, {w["action"] for w in report["workflows"]})
        self.assertEqual([], n8n.imported)

    def test_dependency_order_and_unpublished_import(self):
        n8n = FakeN8n()
        report = inst.install(self.paths(), n8n)
        self.assertTrue(report["ok"])
        self.assertEqual("RoCatOutcomes001", n8n.imported[0])
        self.assertEqual({"RoCatRequests001", "RoCatMetadata001", "RoTaxMeta0000001"}, set(n8n.imported[1:]))
        self.assertFalse(any(w["published_now"] for w in report["workflows"]))
        self.assertEqual([], n8n.published)

    def test_repeat_install_is_a_no_op(self):
        n8n = FakeN8n()
        inst.install(self.paths(), n8n)
        inst.publish(["RoCatOutcomes001", "RoCatMetadata001"], n8n)
        n8n.imported.clear()
        report = inst.install(self.paths(), n8n)
        self.assertEqual([], n8n.imported)  # n8n unpublishes on import, so unchanged exports are skipped
        self.assertEqual({"unchanged"}, {w["action"] for w in report["workflows"]})
        self.assertTrue(n8n.installed["RoCatMetadata001"]["activeVersionId"])

    def test_changed_export_is_backed_up_and_requires_explicit_republication(self):
        import tempfile
        n8n = FakeN8n()
        inst.install(self.paths(), n8n)
        inst.publish(["RoCatOutcomes001"], n8n)
        old = dict(n8n.installed["RoCatOutcomes001"])
        old["meta"] = dict(old["meta"], rootedops_source_sha256="0" * 64)
        n8n.installed["RoCatOutcomes001"] = old
        with tempfile.TemporaryDirectory() as tmp:
            report = inst.install(self.paths(), n8n, backup_dir=Path(tmp))
            entry = next(w for w in report["workflows"] if w["id"] == "RoCatOutcomes001")
            self.assertEqual("update", entry["action"])
            backup = Path(entry["rollback_export"])
            self.assertEqual(0o600, backup.stat().st_mode & 0o777)
            self.assertEqual("0" * 64, json.loads(backup.read_text())["meta"]["rootedops_source_sha256"])
        self.assertTrue(entry["republish_required"])
        self.assertEqual([], [w for w in n8n.published if w != "RoCatOutcomes001"])

    def test_publish_refuses_caller_before_its_sub_workflow(self):
        n8n = FakeN8n()
        inst.install(self.paths(), n8n)
        report = inst.publish(["RoCatMetadata001"], n8n)
        self.assertFalse(report["ok"])
        self.assertIn("publish sub-workflow RoCatOutcomes001 first", report["workflows"][0]["problems"])
        self.assertEqual([], n8n.published)
        report = inst.publish(["RoCatMetadata001", "RoCatOutcomes001"], n8n)
        self.assertTrue(report["ok"])
        self.assertEqual(["RoCatOutcomes001", "RoCatMetadata001"], n8n.published)
        report = inst.publish(["RoCatMetadata001", "RoCatOutcomes001"], n8n, unpublish=True)
        self.assertEqual(["RoCatMetadata001", "RoCatOutcomes001"], n8n.unpublished)

    def test_missing_sub_workflow_tampered_digest_and_unsafe_export_block_import(self):
        n8n = FakeN8n()
        report = inst.install(self.paths()[1:2], n8n)
        self.assertFalse(report["ok"])
        self.assertEqual([], n8n.imported)
        tmp = ROOT / "tests" / (self.id().replace(".", "_") + ".json")
        try:
            workflow = dict(FILES[inst.CATALOG_WORKFLOWS[0]], active=True)
            workflow["nodes"] = workflow["nodes"] + [{"name": "Shell", "type": "n8n-nodes-base.executeCommand",
                                                      "parameters": {}}]
            tmp.write_text(json.dumps(workflow))
            _, problems = inst.validate(tmp)
        finally:
            tmp.unlink(missing_ok=True)
        self.assertEqual(3, len(problems))  # inactive, forbidden node, digest no longer matches

    def test_cli_sudo_docker_preserves_stdin_and_covers_all_operations(self):
        calls = []

        def run(command, input=None, capture_output=True, check=False):
            calls.append((command, input))
            if command[:2] != ["sudo", "docker"]:
                return subprocess.CompletedProcess(command, 1, b"", b"permission denied")
            output = b"2.16.1\n" if "--version" in command else b"[]"
            return subprocess.CompletedProcess(command, 0, output, b"")

        n8n = inst.N8n("n8n", run=run, sudo_docker=True)
        self.assertEqual("2.16.1", n8n.version())
        self.assertIsNone(n8n.export("RoCatRequests001"))
        n8n.import_workflow("RoCatRequests001", b"{}")
        n8n.publish("RoCatRequests001")
        n8n.unpublish("RoCatRequests001")
        self.assertEqual(7, len(calls))
        self.assertTrue(all(command[:3] == ["sudo", "docker", "exec"] for command, _ in calls))
        self.assertEqual((["sudo", "docker", "exec", "-i", "n8n", "sh", "-c",
                           "umask 077 && cat > /tmp/rootedops-workflow-RoCatRequests001.json"], b"{}"), calls[2])
        self.assertEqual(["sudo", "docker", "exec", "n8n", "rm", "-f",
                          "/tmp/rootedops-workflow-RoCatRequests001.json"], calls[4][0])

    def test_docker_denial_is_not_a_missing_workflow(self):
        def run(command, **kwargs):
            return subprocess.CompletedProcess(command, 1, b"", b"permission denied")

        report = inst.install(self.paths(), inst.N8n("n8n", run=run))
        self.assertFalse(report["ok"])
        self.assertIsNone(report["n8n_version"])
        self.assertIn("--sudo-docker", report["problems"][0])
        self.assertEqual({"unknown"}, {w["action"] for w in report["workflows"]})
        self.assertTrue(all(w["installed"] is None and w["published"] is None for w in report["workflows"]))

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
        n8n.publish("RoCatRequests001")
        self.assertEqual(["docker", "exec", "n8n", "n8n", "publish:workflow", "--id=RoCatRequests001"], calls[-1])
        with self.assertRaises(ValueError):
            inst.N8n("n8n; rm -rf /")
        with self.assertRaises(ValueError):
            inst.publish(["bad id; rm"], FakeN8n())

    def test_backup_owner_and_running_executions_inspection(self):
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "n8n"
            chowned = []
            with patch("os.geteuid", return_value=0), \
                 patch("pwd.getpwnam", return_value=type("PW", (), {"pw_uid": 1001, "pw_gid": 1001})()), \
                 patch("os.chown", side_effect=lambda p, u, g: chowned.append((Path(p), u, g))):
                target = Path(inst.backup({"id": "RoCatOutcomes001"}, base / "20261223T000000Z", "RoCatOutcomes001", backup_owner="rootedops"))
                self.assertEqual(0o600, target.stat().st_mode & 0o777)
            self.assertEqual([(target, 1001, 1001), (base / "20261223T000000Z", 1001, 1001), (base, 1001, 1001)], chowned)

        # In-flight execution check succeeds on empty or active rows and fails closed on non-zero exit.
        n8n_ok = inst.N8n("n8n", run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, b'[{"id":42,"workflowId":"RoCatRequests001","status":"running"}]', b""))
        rep_ok = inst.executions(["RoCatRequests001"], n8n_ok)
        self.assertTrue(rep_ok["ok"])
        self.assertEqual(1, rep_ok["running_count"])

        n8n_err = inst.N8n("n8n", run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 2, b"", b"UNSUPPORTED_DB_TYPE:postgresdb"))
        rep_err = inst.executions(["RoCatRequests001"], n8n_err)
        self.assertFalse(rep_err["ok"])
        self.assertIsNone(rep_err["running"])
        self.assertIn("UNSUPPORTED_DB_TYPE", rep_err["error"])


if __name__ == "__main__":
    unittest.main()
