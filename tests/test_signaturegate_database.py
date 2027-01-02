#!/usr/bin/env python3
"""SignatureGate forward deployment in the coordinated orchestrator (#384). No Docker or database."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import deployment_component as dc  # noqa: E402
import deployment_orchestrator as orchestrator  # noqa: E402
import signaturegate_database as sg  # noqa: E402
import signaturegate_fence as fencing  # noqa: E402

MIGRATION = {"id": "one", "path": "db/migrations/one.sql", "sha256": "a" * 64, "check_sha256": "b" * 64}


class Host:
    """A fake database host: the project runner, the drain probe and pg_dump."""

    def __init__(self):
        self.applied = False
        self.busy = 0
        self.blockers = []
        self.fail_apply = False
        self.extra_migration = False
        self.commands = []
        self.hba = "local all all trust\nhost all all all scram-sha-256\n"

    def report(self, mode):
        states = [dict(MIGRATION, state="applied" if self.applied else "pending")]
        if self.extra_migration:
            states.append(dict(MIGRATION, id="two", path="db/migrations/two.sql", state="pending"))
        waiting = sum(m["state"] == "pending" for m in states)
        blockers = list(self.blockers) or (["VERIFY FAILED: one is pending"] if mode == "verify" and waiting else [])
        report = {
            "format": sg.REPORT_FORMAT, "ok": not blockers,
            "status": "blocked" if blockers else "pending" if waiting else "current",
            "source_release": "1.4.0", "target_release": "1.5.0", "registry_sha256": "c" * 64,
            "database": {"name": "signaturegate", "system_identifier": "1", "server_version_num": 160000},
            "migrations": states, "pending_count": waiting, "deferred_count": 0,
            "pending_is_complete": True, "blockers": blockers,
        }
        if mode == "apply":
            report.update(applied=["one"], backup_sha256="d" * 64, revision="e" * 40)
        return report

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        self.commands.append(argv)
        done = lambda code=0, out=b"": subprocess.CompletedProcess(argv, code, out, b"")
        if any(a.endswith("upgrade_database.py") for a in argv):
            mode = "plan" if "--dry-run" in argv else "verify" if "--verify" in argv else "apply"
            if mode == "apply":
                if self.fail_apply:
                    self.fail_apply = False
                    return done(1, json.dumps(dict(self.report("plan"), ok=False, status="blocked",
                                                   blockers=["connection lost"])).encode())
                self.applied = True
            report = self.report(mode)
            return done(0 if report["ok"] else 1, json.dumps(report).encode())
        if "pg_restore" in argv:
            return done()
        if any("pg_dump" in a for a in argv):
            kwargs["stdout"].write(b"PGDMP synthetic")
            return done()
        if sg.BUSY_SESSIONS in argv:
            return done(0, str(self.busy).encode())
        if "cat" in argv:
            return done(0, self.hba.encode())
        if any('mv "$1.rootedops"' in a for a in argv):
            self.hba = kwargs["input"].decode()
            return done()
        if fencing.PROBE in argv:
            line = "pg_hba.conf rejects connection" if fencing.BEGIN in self.hba else "1"
            return done(0, f"{line}\n{line}\n".encode())
        if "SHOW hba_file;" in argv:
            return done(0, b"/data/pg_hba.conf")
        if fencing.NETWORK_SESSIONS in argv or any("pg_hba_file_rules" in a for a in argv):
            return done(0, b"0")
        if fencing.END_SESSIONS in argv or any("pg_reload_conf" in a for a in argv):
            return done()
        raise AssertionError(f"unexpected command: {argv}")


class SignatureGateDeployment(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / "SignatureGate"
        (self.repo / "db/operations").mkdir(parents=True)
        (self.repo / "db/operations/schema_contract.sql").write_text("SELECT 1;\n")
        self.deployment = self.root / "deploy"
        self.deployment.mkdir()
        (self.deployment / ".env").write_text("SIG_DB_NAME=signaturegate\nSIG_DB_USER=signaturegate\n")
        self.host = Host()
        self.component = dc.SignatureGateDbComponent(docker_cmd=["docker"], runner=self.host)
        state = {"state": "initialized", "state_digest": "f" * 64, "reason": "tables present"}
        patch = mock.patch.object(dc.SignatureGateDbComponent, "_inspect", lambda *_: dict(state))
        patch.start()
        self.addCleanup(patch.stop)
        self.state = state

    def context(self, mode="in-place-upgrade", plan="1" * 64, **options):
        return dc.ExecutionContext(
            mode=mode, plan_sha256=plan, target={}, revisions={}, deployment_dir=self.deployment,
            state_dir=self.root / "state", repos={"SignatureGate": self.repo},
            options={"sg_n8n_container": "none", "sg_drain_seconds": 0.01, **options})

    def reviewed(self, **options):
        result = self.component.preflight(self.context(sg_maintenance_window="window-1", **options))
        self.assertTrue(result.ok, result.error)
        return dict(sg_maintenance_window="window-1", reviewed_preflight=result.evidence, **options)

    def dumps(self):
        return sorted((self.root / "state/signaturegate-backups").glob("*.dump"))

    def test_pending_schema_is_reported_although_every_table_exists(self):
        refused = self.component.preflight(self.context())
        self.assertEqual((refused.ok, refused.status), (False, "maintenance_window_required"))
        self.assertIn("db/migrations/one.sql", refused.error)
        planned = self.component.preflight(self.context(sg_maintenance_window="window-1"))
        self.assertEqual((planned.ok, planned.status, planned.changes),
                         (True, "needs_forward_migration", ["db/migrations/one.sql"]))
        planned.to_dict()
        self.assertFalse(self.host.applied)

    def test_apply_backs_up_migrates_verifies_and_repeats_as_noop(self):
        options = self.reviewed()
        result = self.component.apply(self.context(**options))
        self.assertEqual((result.ok, result.status, result.changes), (True, "migrated", ["one"]))
        self.assertEqual(len(self.dumps()), 1)
        self.assertEqual(self.dumps()[0].stat().st_mode & 0o777, 0o600)
        applies = [c for c in self.host.commands if "--backup-evidence" in c]
        self.assertIn(str(self.dumps()[0]), applies[0])
        self.assertIn("--from", applies[0])
        self.assertTrue(self.component.verify(self.context(**options)).ok)
        again = self.component.apply(self.context(**options))
        self.assertEqual((again.status, len(self.dumps())), ("unchanged", 1))

    def test_interrupted_apply_resumes_and_keeps_the_first_backup(self):
        options = self.reviewed()
        self.host.fail_apply = True
        failed = self.component.apply(self.context(**options))
        self.assertFalse(failed.ok)
        first = self.dumps()[0]
        receipt = {"status": "failed", "plan_sha256": "1" * 64}
        self.assertEqual(self.component.reconcile(self.context(**options), receipt).status, "partial-resumable")
        self.assertTrue(self.component.apply(self.context(**options)).ok)
        self.assertEqual(len(self.dumps()), 2)
        self.assertTrue(first.is_file())

    def test_drift_unfenced_or_busy_writers_and_blockers_refuse_before_any_change(self):
        options = self.reviewed()
        self.host.busy = 1
        self.assertEqual(self.component.apply(self.context(**options)).status, "writers_not_drained")
        # Once engaged the fence holds until a verified success or an explicit release.
        self.assertIn(fencing.BEGIN, self.host.hba)
        self.host.busy = 0
        self.host.extra_migration = True
        drifted = self.component.apply(self.context(**options))
        self.assertEqual(drifted.status, "plan_drift")
        self.assertIn("two", drifted.error)
        self.host.extra_migration = False
        self.host.blockers = ["SCHEMA CONTRACT MISMATCH"]
        self.assertEqual(self.component.apply(self.context(**options)).status, "blocked")
        self.assertEqual(self.component.preflight(self.context(sg_maintenance_window="w")).status, "blocked")
        self.assertEqual(self.component.apply(self.context()).status, "unreviewed")
        self.assertFalse(self.host.applied)
        self.assertEqual(self.dumps(), [])

    def test_writers_are_fenced_around_the_migration_and_resumed_after_verification(self):
        original = self.host.hba
        options = self.reviewed()
        seen = []
        real = self.host.report
        self.host.report = lambda mode: (seen.append((mode, fencing.BEGIN in self.host.hba)), real(mode))[1]
        result = self.component.apply(self.context(during_apply=True, **options))
        self.assertTrue(result.ok, result.error)
        self.assertIn(("apply", True), seen)
        self.assertEqual(self.host.hba, original)
        self.assertEqual(result.evidence["writers"]["hba_restored_exactly"], True)

    def test_held_writers_are_reported_until_released_and_a_failure_keeps_them_stopped(self):
        original = self.host.hba
        options = self.reviewed(sg_resume="hold")
        self.host.fail_apply = True
        self.assertFalse(self.component.apply(self.context(during_apply=True, **options)).ok)
        self.assertIn(fencing.BEGIN, self.host.hba)
        held = self.component.apply(self.context(during_apply=True, **options))
        self.assertTrue(held.ok and held.manual_actions)
        self.assertIn(fencing.BEGIN, self.host.hba)
        self.assertEqual(self.component.verify(self.context(during_apply=True, **options)).ok, True)
        independent = self.component.verify(self.context(**options))
        self.assertEqual((independent.ok, independent.status), (False, "writers_fenced"))
        # A later automatic plan resumes writers although the schema is already current.
        later = dict(options, sg_resume="auto")
        self.assertEqual(self.component.reconcile(self.context(**later), None).status, "pending")
        self.assertTrue(self.component.apply(self.context(during_apply=True, **later)).ok)
        self.assertEqual(self.host.hba, original)

    def test_an_n8n_that_needs_a_restart_is_refused_without_permission(self):
        import signaturegate_fence as fencing

        writers = {"fenced": False, "published_workflows": ["A" * 16], "n8n_restart_required": True, "network_sessions": 0}
        with mock.patch.object(fencing.Fence, "inspect", lambda _: dict(writers)):
            options = dict(sg_maintenance_window="window-1", sg_n8n_container="n8n")
            refused = self.component.preflight(self.context(**options))
            self.assertEqual((refused.ok, refused.status), (False, "n8n_restart_required"))
            self.assertTrue(self.component.preflight(self.context(sg_n8n_restart=True, **options)).ok)

    def test_a_completed_stage_of_an_older_plan_is_not_drift(self):
        options = self.reviewed()
        older = {"status": "completed", "plan_sha256": "0" * 64, "state_digest": "9" * 64}
        self.assertEqual(self.component.reconcile(self.context(**options), older).status, "pending")
        same = dict(older, plan_sha256="1" * 64)
        self.assertEqual(self.component.reconcile(self.context(**options), same).status, "drifted")

    def test_empty_or_foreign_database_and_old_revisions(self):
        self.state.update(state="empty")
        self.assertFalse(self.component.preflight(self.context()).ok)
        self.state.update(state="partial_or_unknown", reason="not SignatureGate")
        self.assertFalse(self.component.preflight(self.context()).ok)
        (self.repo / "db/operations/schema_contract.sql").unlink()
        self.state.update(state="initialized")
        self.assertEqual(self.component.preflight(self.context()).status, "unchanged")
        self.state.update(state="needs_forward_migration", reason="tables missing")
        self.assertFalse(self.component.preflight(self.context()).ok)
        self.assertEqual(self.host.commands, [])

    def test_in_place_upgrade_asks_for_git_deploy_not_import(self):
        actions = [{"id": "appsmith-ce-sg-import", "action": "import"}]
        fresh = dc.AppsmithArtifactsComponent._manual_actions(self.context("fresh-install"), actions)
        self.assertEqual(fresh, actions)
        upgrade = dc.AppsmithArtifactsComponent._manual_actions(self.context(), actions)
        self.assertEqual(upgrade[0]["id"], "appsmith-ce-sg-git-deploy")


class Selection(unittest.TestCase):
    def components(self):
        class Fake(dc.DeploymentComponent):
            def __init__(self, cid, *prerequisites):
                self.descriptor = dc.ComponentDescriptor(
                    component_id=cid, component_version="1", owner="recovery",
                    supported_modes=("in-place-upgrade",), prerequisites=prerequisites)

        return [Fake("core-compose"), Fake("mushroomprocess-db", "core-compose"),
                Fake("signaturegate-db", "core-compose"),
                Fake("appsmith-artifacts", "mushroomprocess-db", "signaturegate-db")]

    def test_blocked_full_plan_reports_independent_components_and_writes_no_plan(self):
        components = self.components()
        ran = []

        def behaviour(cid, outcome):
            def preflight(ctx):
                ran.append(cid)
                if outcome == "raise":
                    raise RuntimeError("database unreachable")
                return dc.ComponentResult(ok=outcome == "ok", status=outcome, error=None if outcome == "ok" else "drift")
            return preflight

        for blocker in ("blocked", "raise"):
            ran.clear()
            for component, outcome in zip(components, ("ok", "ok", blocker, "ok")):
                component.preflight = behaviour(component.descriptor.component_id, outcome)
            with tempfile.TemporaryDirectory() as directory:
                state = Path(directory) / "state"
                coordinator = orchestrator.DeploymentOrchestrator(components=components, state_dir=state)
                arguments = dict(mode="in-place-upgrade", deployment_dir=Path(directory), environment_id="ci",
                                 hostname_suffix="-test3", repos={}, target_override={"deployment_dir": directory},
                                 backup_receipt=Path(__file__))
                with self.assertRaises(orchestrator.OrchestratorError) as caught:
                    coordinator.plan(**arguments)
                self.assertIn("--only-component core-compose --only-component mushroomprocess-db", str(caught.exception))
                self.assertFalse((state / "deployment-plan.json").exists())
                report = json.loads((state / "discovery-report.json").read_text())
                statuses = {c["component_id"]: c["status"] for c in report["components"]}
                self.assertEqual(statuses, {"core-compose": "ready", "mushroomprocess-db": "ready",
                                            "signaturegate-db": "blocked", "appsmith-artifacts": "blocked_by_dependency"})
                self.assertNotIn("appsmith-artifacts", ran)
                # The independent selection plans; selecting the blocked component still refuses.
                self.assertTrue(coordinator.plan(**arguments, only_components=["mushroomprocess-db"])["plan_sha256"])
                for selected in ("signaturegate-db", "appsmith-artifacts"):
                    with self.assertRaisesRegex(orchestrator.OrchestratorError, "signaturegate-db"):
                        coordinator.plan(**arguments, only_components=[selected])

    def test_selection_includes_prerequisites_and_reports_the_rest(self):
        with tempfile.TemporaryDirectory() as directory:
            coordinator = orchestrator.DeploymentOrchestrator(components=self.components(), state_dir=Path(directory))
            active = coordinator.components
            included, selection = coordinator._select(active, ["signaturegate-db"])
            self.assertEqual(selection["included"], ["core-compose", "signaturegate-db"])
            self.assertEqual(selection["excluded"], ["appsmith-artifacts", "mushroomprocess-db"])
            self.assertEqual(len(included), 2)
            self.assertEqual(coordinator._select(active, ["appsmith-artifacts"])[1]["excluded"], [])
            with self.assertRaisesRegex(orchestrator.OrchestratorError, "Not a component"):
                coordinator._select(active, ["payroll"])


if __name__ == "__main__":
    unittest.main()
