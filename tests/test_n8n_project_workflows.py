#!/usr/bin/env python3
"""Project-mode workflow updates (#303) against an in-memory n8n."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import install_n8n_workflows as base  # noqa: E402
import n8n_project_workflows as managed  # noqa: E402

WID, OTHER = "AAAAAAAAAAAAAAAA", "BBBBBBBBBBBBBBBB"
LIVE = {"postgres": {"id": "live1", "name": "Live database"}}


def workflow(query="SELECT 1", wid=WID, name="Project - Query", credentials=None, **extra):
    node = {"name": "PG", "type": "n8n-nodes-base.postgres", "typeVersion": 2,
            "parameters": {"query": query}, "position": [0, 0], "webhookId": "repo-hook"}
    if credentials is not None:
        node["credentials"] = credentials
    return {"id": wid, "name": name, "active": True, "nodes": [node], "connections": {},
            "settings": {"executionOrder": "v1"}, **extra}


class Fake:
    def __init__(self):
        self.installed, self.published, self.log = {}, {}, []
        self.fail_publish = False
        self.needs_restart, self.fail_restart = False, False

    def version(self):
        return "2.0.0"

    def publication_needs_restart(self, version=None):
        return self.needs_restart

    def restart(self):
        if self.fail_restart:
            raise RuntimeError("synthetic restart failure")
        self.log.append(("restart",))

    def names(self):
        return {wid: w["name"] for wid, w in self.installed.items()}

    def export(self, wid):
        if wid not in self.installed:
            return None
        return dict(json.loads(json.dumps(self.installed[wid])), activeVersionId=self.published.get(wid))

    state = export

    def import_workflow(self, wid, raw):
        self.installed[wid] = json.loads(raw)
        self.published.pop(wid, None)
        self.log.append(("import", wid))

    def publish(self, wid, version=None):
        if self.fail_publish:
            raise RuntimeError("n8n publish failed")
        self.published[wid] = version or "v-new"
        self.log.append(("publish", wid))


class ProjectWorkflows(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / "workflows"
        self.repo.mkdir()
        self.n8n = Fake()
        self.write(workflow("SELECT 2", credentials={"postgres": {"id": "repo9", "name": "Repo database"}}))
        live = workflow("SELECT 1", credentials=LIVE)
        live["nodes"][0]["webhookId"] = "live-hook"
        self.n8n.installed[WID] = live
        self.n8n.published[WID] = "v-old"

    def write(self, value, name="one.json"):
        (self.repo / name).write_text(json.dumps(value))

    def install(self, **options):
        return managed.install(self.repo, self.n8n, state_file=self.root / "state/republish.json",
                               backup_dir=self.root / "backup/run", **options)

    def test_update_keeps_identity_bindings_and_publication_then_is_a_no_op(self):
        report, _ = managed.plan(self.repo, self.n8n)
        self.assertEqual([(w["action"], w["changed_nodes"]) for w in report["workflows"]], [("update", ["PG"])])
        result = self.install()
        self.assertTrue(result["ok"], result)
        node = self.n8n.installed[WID]["nodes"][0]
        self.assertEqual((node["parameters"]["query"], node["credentials"], node["webhookId"]),
                         ("SELECT 2", LIVE, "live-hook"))
        self.assertIn(WID, self.n8n.published)
        self.assertEqual(json.loads(Path(result["workflows"][0]["rollback_export"]).read_text())
                         ["nodes"][0]["parameters"]["query"], "SELECT 1")
        self.n8n.log.clear()
        self.assertEqual(self.install()["workflows"][0]["action"], "unchanged")
        self.assertEqual(self.n8n.log, [])

    def test_unpublished_stays_unpublished(self):
        self.n8n.published.clear()
        self.assertTrue(self.install()["ok"])
        self.assertEqual(self.n8n.published, {})

    def test_interrupted_publication_is_completed_by_the_next_run(self):
        self.n8n.fail_publish = True
        with self.assertRaises(RuntimeError):
            self.install()
        self.assertNotIn(WID, self.n8n.published)
        self.n8n.fail_publish = False
        self.assertTrue(self.install()["ok"])
        self.assertIn(WID, self.n8n.published)
        self.assertFalse((self.root / "state/republish.json").exists())

    def test_an_instance_that_needs_a_restart_is_refused_without_permission(self):
        self.n8n.needs_restart = True
        report, _ = managed.plan(self.repo, self.n8n, restart=False)
        self.assertEqual((report["ok"], report["n8n_restart_required"]), (False, True))
        self.assertTrue(managed.plan(self.repo, self.n8n)[0]["ok"])  # read-only inspection is not gated
        refused = self.install()
        self.assertFalse(refused["ok"])
        self.assertEqual((self.n8n.log, self.n8n.published), ([], {WID: "v-old"}))

    def test_permitted_restart_follows_publication_and_survives_interruption(self):
        self.n8n.needs_restart, self.n8n.fail_restart = True, True
        with self.assertRaises(RuntimeError):
            self.install(restart=True)
        self.assertTrue((self.root / "state/republish.json").is_file())
        self.n8n.fail_restart = False
        self.n8n.log.clear()
        self.assertTrue(self.install(restart=True)["ok"])
        self.assertEqual(self.n8n.log, [("publish", WID), ("restart",)])
        self.assertFalse((self.root / "state/republish.json").exists())

    def test_installed_workflows_without_metadata_have_no_digest(self):
        self.assertIsNone(base.installed_digest({"id": WID, "meta": None}))
        self.assertIsNone(base.installed_digest(None))

    def test_restart_requirement_follows_the_n8n_version(self):
        client = base.N8n("n8n")
        self.assertEqual([client.publication_needs_restart(v) for v in ("1.90.0", "2.16.1", "3.7.9")],
                         [True, True, False])
        with self.assertRaises(RuntimeError):
            client.publication_needs_restart("unknown")

    def test_absent_families_conflicts_and_unbound_credentials(self):
        self.write(workflow(wid=OTHER, name="Project - Alternative",
                            credentials={"postgres": {"id": "repo9", "name": "Repo database"}}), "two.json")
        report, _ = managed.plan(self.repo, self.n8n)
        self.assertEqual([w["action"] for w in report["workflows"]], ["update", "absent"])
        self.assertTrue(report["ok"])
        blocked, _ = managed.plan(self.repo, self.n8n, create=[OTHER])
        self.assertIn("private mapping", " ".join(blocked["workflows"][1]["problems"]))
        mapping = self.root / "mapping.json"
        mapping.write_text(json.dumps({"credentials": {"postgres": {"Repo database": LIVE["postgres"]}}}))
        self.assertTrue(self.install(create=[OTHER], mapping_path=mapping)["ok"])
        self.assertEqual(self.n8n.installed[OTHER]["nodes"][0]["credentials"], LIVE)
        self.assertNotIn(OTHER, self.n8n.published)
        # The same name under another ID is never duplicated.
        self.n8n.installed["CCCCCCCCCCCCCCCC"] = self.n8n.installed.pop(WID)
        conflict, _ = managed.plan(self.repo, self.n8n)
        self.assertEqual((conflict["ok"], conflict["workflows"][0]["action"]), (False, "conflict"))
        mapping.write_text(json.dumps({"workflow_ids": {WID: "CCCCCCCCCCCCCCCC"}}))
        self.assertTrue(managed.plan(self.repo, self.n8n, mapping_path=mapping)[0]["ok"])

    def test_strict_catalog_validation_is_unchanged(self):
        path = self.root / "strict.json"
        path.write_text(json.dumps(workflow(credentials=LIVE)))
        self.assertTrue(base.validate(path)[1])


if __name__ == "__main__":
    unittest.main()
