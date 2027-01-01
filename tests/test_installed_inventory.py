#!/usr/bin/env python3
"""Read-only installed-application inventory (#384) against a scripted Docker."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import inventory_installed_applications as inventory  # noqa: E402

DIGEST = "n8nio/n8n@" + inventory.PRODUCTION_IMAGES["n8n"]


# Stands in for node:sqlite, which older Node versions lack; the query itself runs in SQLite.
SQLITE_SHIM = """
const Module = require('node:module'), {execFileSync} = require('node:child_process'), load = Module._load;
const query = `import json, sqlite3, sys
db = sqlite3.connect('file:' + sys.argv[1] + '?mode=ro', uri=True)
db.row_factory = sqlite3.Row
print(json.dumps([dict(row) for row in db.execute(sys.argv[2])]))`;
class DatabaseSync {
  constructor(path, options) { if (!options.readOnly) throw new Error('not read-only'); this.path = path; }
  prepare(sql) { return {all: () => JSON.parse(execFileSync('python3', ['-c', query, this.path, sql]))}; }
}
Module._load = (id, ...rest) => id === 'node:sqlite' ? {DatabaseSync} : load(id, ...rest);
"""


def runner(calls, broken=None):
    def run(command, **_):
        calls.append(command)
        arguments, output, code = command[1:], "", 0
        if arguments[0] == "inspect":
            output = "n8nio/n8n:latest|sha256:abc|true"
        elif arguments[0] == "ps":
            output = "web|nginx:1|running|Up 2 days|127.0.0.1:80->80/tcp\napi|api:1|exited|Exited (0)|"
        elif arguments[:2] == ["image", "inspect"]:
            output = json.dumps([DIGEST])
        elif arguments[-1] == "--version":
            output = "2.16.1\n"
        elif arguments[2] == "node":
            output = json.dumps({"db_type": "sqlite", "workflows": []})
        elif arguments[2] == "cat":
            output = json.dumps({"version": "v2.5.0"})
        else:
            output = json.dumps({"server_version": "16.13 (Debian)", "roles": []})
        if broken and broken in arguments:
            code = 1
        return subprocess.CompletedProcess(command, code, output, "synthetic failure")
    return run


class Inventory(unittest.TestCase):
    def collect(self, calls, broken=None):
        targets = {"n8n": ("n8n", "n8n", None), "appsmith": ("appsmith", "appsmith", None),
                   "database": ("postgres", "db", "signaturegate")}
        return inventory.collect(inventory.Docker(["docker"], runner(calls, broken)), targets)

    def test_versions_and_identities_are_compared_with_what_ci_qualifies(self):
        calls = []
        report = self.collect(calls)
        apps = report["applications"]
        self.assertTrue(report["ok"])
        self.assertEqual((apps["n8n"]["version_qualified"], apps["n8n"]["image_is_the_qualified_one"]), (True, True))
        self.assertEqual(apps["appsmith"]["version_qualified"], False)
        self.assertEqual(apps["database"]["version_qualified"], True)
        # Nothing that could change state or reveal configuration is ever run.
        self.assertEqual({c[1] for c in calls}, {"inspect", "image", "exec", "ps"})
        self.assertFalse(any("Env" in part for c in calls for part in c))

    def test_an_unreadable_container_is_reported_and_the_others_still_collected(self):
        report = self.collect([], broken="appsmith")
        self.assertFalse(report["ok"])
        self.assertIn("synthetic failure", report["applications"]["appsmith"]["problem"])
        self.assertEqual(report["applications"]["n8n"]["version"], "2.16.1")

    def test_containers_are_listed_and_a_failure_is_reported(self):
        report = self.collect([])
        self.assertEqual([c["name"] for c in report["containers"]], ["api", "web"])
        self.assertEqual(report["containers"][1]["ports"], "127.0.0.1:80->80/tcp")
        report = self.collect([], broken="ps")
        self.assertFalse(report["ok"])
        self.assertIn("synthetic failure", report["containers_problem"])

    def test_the_query_reports_published_authentication_without_other_content(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")

        def hook(name, credential=False, kind="webhook", **parameters):
            return {"name": name, "type": f"n8n-nodes-base.{kind}", "parameters": {"path": "PRIVATE-PATH", **parameters},
                    "credentials": {"httpHeaderAuth": {"id": "PRIVATE-ID"}} if credential else {}}
        closed = [hook("In", True, authentication="headerAuth")]
        workflows = (
            ("a", "Open", "v1", closed, [hook("In"), hook("Form", kind="formTrigger"), {**hook("Off"), "disabled": True}]),
            ("b", "Unbound", "v2", closed, [hook("In", authentication="headerAuth")]),
            ("c", "Closed", "v3", [hook("In")], closed),
            ("d", "Draft", None, [hook("In")], None),
            ("e", "Lost", "v5", closed, None),
            ("f", "Scheduled", "v6", [], [{"name": "Every", "type": "n8n-nodes-base.scheduleTrigger"}]),
        )
        with tempfile.TemporaryDirectory() as directory:
            db = sqlite3.connect(Path(directory) / "database.sqlite")
            db.execute("CREATE TABLE workflow_entity(id, name, active, activeVersionId, nodes)")
            db.execute("CREATE TABLE workflow_history(versionId, nodes)")
            db.execute("CREATE TABLE execution_entity(status, deletedAt)")
            for key, name, version, draft, published in workflows:
                db.execute("INSERT INTO workflow_entity VALUES (?,?,?,?,?)",
                           (key, name, int(bool(version)), version, json.dumps(draft)))
                if published is not None:
                    db.execute("INSERT INTO workflow_history VALUES (?,?)", (version, json.dumps(published)))
            db.commit()
            db.close()
            shim = Path(directory) / "shim.js"
            shim.write_text(SQLITE_SHIM)
            result = subprocess.run([node, "-r", str(shim), "-e", inventory.N8N_WORKFLOWS], capture_output=True, text=True, check=True,
                                    env={"PATH": os.environ["PATH"], "N8N_USER_FOLDER": directory})
        self.assertNotIn("PRIVATE", result.stdout)
        self.assertEqual(inventory.unauthenticated(json.loads(result.stdout)), [
            "Lost [e]: published version could not be read",
            "Open [a] In: no authentication",
            "Open [a] Form: no authentication",
            "Unbound [b] In: no credential selected",
        ])

    def test_the_report_is_private(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "inventory.json"
            with mock.patch.object(inventory, "collect", lambda *_: {"ok": True, "applications": {}}):
                self.assertEqual(inventory.main(["--output", str(output)]), 0)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
