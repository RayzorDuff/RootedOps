"""Comprehensive deterministic tests for the shared v1 deployment component interface and orchestrator."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from deployment_component import (  # noqa: E402
    COMPONENT_INTERFACE_VERSION,
    CliComponentAdapter,
    ComponentContractError,
    ComponentDescriptor,
    ComponentResult,
    DeploymentComponent,
    ExecutionContext,
    UnavailableRequiredComponent,
    assert_sanitized,
    canonical_digest,
)
from deployment_orchestrator import (  # noqa: E402
    DeploymentOrchestrator,
    OrchestratorError,
    probe_target_identity,
)


class SyntheticComponent(DeploymentComponent):
    """Deterministic in-memory component fixture for testing all orchestration invariants."""

    def __init__(
        self,
        descriptor: ComponentDescriptor,
        *,
        shared_state: dict,
        fail_apply_once: bool = False,
        rotate_env_key: str | None = None,
        stop_unrelated_service: str | None = None,
        mutate_after_complete: bool = False,
        partial_corrupt_on_fail: bool = False,
    ):
        descriptor.validate()
        self.descriptor = descriptor
        self.shared_state = shared_state
        self.fail_apply_once = fail_apply_once
        self.rotate_env_key = rotate_env_key
        self.stop_unrelated_service = stop_unrelated_service
        self.mutate_after_complete = mutate_after_complete
        self.partial_corrupt_on_fail = partial_corrupt_on_fail
        self.apply_calls = 0
        self.verify_calls = 0
        self.activate_calls = 0
        self.fence_calls = 0

    def _key(self) -> str:
        return self.descriptor.component_id

    def preflight(self, ctx: ExecutionContext) -> ComponentResult:
        applied = self.shared_state.get("applied", {}).get(self._key(), False)
        return ComponentResult(
            ok=True,
            status="unchanged" if applied else "new",
            state_digest=canonical_digest({"id": self._key(), "applied": applied}),
            changes=[] if applied else [f"apply:{self._key()}"],
            readback={"applied": applied, "mode": ctx.mode},
        )

    def apply(self, ctx: ExecutionContext) -> ComponentResult:
        self.apply_calls += 1
        if self.fail_apply_once:
            self.fail_apply_once = False
            if self.partial_corrupt_on_fail:
                self.shared_state.setdefault("corrupt", set()).add(self._key())
            return ComponentResult(ok=False, status="failed", error="simulated interruption")
        if self.rotate_env_key:
            env_path = ctx.deployment_dir / ".env"
            lines = []
            for line in env_path.read_text(encoding="utf-8").splitlines():
                if line.startswith(self.rotate_env_key + "="):
                    lines.append(f"{self.rotate_env_key}=ROTATED_UNEXPECTEDLY")
                else:
                    lines.append(line)
            env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if self.stop_unrelated_service:
            self.shared_state.setdefault("unrelated", set()).discard(self.stop_unrelated_service)
        self.shared_state.setdefault("applied", {})[self._key()] = True
        self.shared_state.setdefault("apply_order", []).append(self._key())
        return ComponentResult(
            ok=True,
            status="applied",
            changes=[f"apply:{self._key()}"],
            readback={"applied": True},
        )

    def verify(self, ctx: ExecutionContext) -> ComponentResult:
        self.verify_calls += 1
        if self._key() in self.shared_state.get("corrupt", set()):
            return ComponentResult(ok=False, status="partial_or_unknown", error="corrupt partial state")
        applied = self.shared_state.get("applied", {}).get(self._key(), False)
        drift_salt = self.shared_state.get("drift", {}).get(self._key(), 0)
        return ComponentResult(
            ok=bool(applied),
            status="verified" if applied else "pending",
            state_digest=canonical_digest({"id": self._key(), "applied": applied, "drift": drift_salt}),
            readback={"applied": applied, "drift": drift_salt},
        )

    def activate(self, ctx: ExecutionContext, authorization: dict) -> ComponentResult:
        self.activate_calls += 1
        self.shared_state.setdefault("activated", {})[self._key()] = authorization["policy_sha256"]
        return ComponentResult(ok=True, status="activated", readback={"active": True})

    def rollback_or_fence(self, ctx: ExecutionContext, reason: str) -> ComponentResult:
        self.fence_calls += 1
        self.shared_state.setdefault("activated", {}).pop(self._key(), None)
        self.shared_state.setdefault("fence_order", []).append(self._key())
        return ComponentResult(ok=True, status="fenced", readback={"fenced": True, "reason": reason})


class DeploymentOrchestratorTests(unittest.TestCase):
    def _init_git_repo(self, path: Path, name: str) -> str:
        path.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        subprocess.run(["git", "-C", str(path), "config", "user.name", "Test"], check=True)
        subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.invalid"], check=True)
        (path / "README.md").write_text(f"{name}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(path), "commit", "-qm", "init"], check=True)
        return subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()

    def _setup_workspace(self, root: Path, *, mode: str = "fresh-install"):
        repos = {}
        for name in ("RootedOps", "MushroomProcess", "SignatureGate"):
            rpath = root / "repos" / name
            self._init_git_repo(rpath, name)
            repos[name] = rpath
        dep = root / "deploy"
        dep.mkdir(mode=0o700)
        (dep / "TEST_ENVIRONMENT").write_text("rootedops-full-test\n", encoding="utf-8")
        (dep / "receipt.json").write_text(json.dumps({"mode": "isolated-full-test", "hostname_suffix": "-test3"}) + "\n", encoding="utf-8")
        override = dep / "override.yml"
        override.write_text("services: {}\n", encoding="utf-8")
        env_lines = [
            "MP_BRIDGE_DB_PASSWORD=local-generated-mp-pw",
            "SIG_DB_PASSWORD=local-generated-sg-pw",
            "N8N_ENCRYPTION_KEY=local-n8n-key",
        ]
        if mode == "in-place-upgrade":
            env_lines.extend([
                "ERPNEXT_API_KEY=existing-prod-key",
                "ERPNEXT_API_SECRET=existing-prod-secret",
                "WOO_CATALOG_CONSUMER_KEY=existing-woo-key",
            ])
        (dep / ".env").write_text("\n".join(env_lines) + "\n", encoding="utf-8")
        os.chmod(dep / ".env", 0o600)

        backup_receipt = root / "backup-receipt.json"
        backup_receipt.write_text(json.dumps({"ok": True, "snapshot": "2026-12-23"}) + "\n", encoding="utf-8")

        bundle_dir = root / "recovery-bundle"
        (bundle_dir / "meta").mkdir(parents=True)
        (bundle_dir / "SHA256SUMS").write_text("0" * 64 + "  meta/recovery-inventory.json\n", encoding="utf-8")
        (bundle_dir / "meta/recovery-inventory.json").write_text(json.dumps({"format": 2}) + "\n", encoding="utf-8")

        return {
            "repos": repos,
            "deploy": dep,
            "override": override,
            "state": root / "state",
            "backup_receipt": backup_receipt,
            "bundle_dir": bundle_dir,
            "sg_prov": {"export_sha256": "e" * 64, "repo_sha": "3" * 40},
        }

    def _standard_components(self, shared: dict, **overrides):
        c_core = SyntheticComponent(
            ComponentDescriptor(
                component_id="core-compose",
                component_version="1.0.0",
                owner="recovery",
                required_repos={"RootedOps": "pinned"},
                supported_modes=("fresh-install", "in-place-upgrade", "full-data-recovery"),
                is_synthetic_fixture=True,
            ),
            shared_state=shared,
        )
        c_mp = SyntheticComponent(
            ComponentDescriptor(
                component_id="mushroomprocess-db",
                component_version="1.0.0",
                owner="recovery",
                required_repos={"MushroomProcess": "pinned"},
                supported_modes=("fresh-install", "in-place-upgrade", "full-data-recovery"),
                prerequisites=("core-compose",),
                is_synthetic_fixture=True,
            ),
            shared_state=shared,
            fail_apply_once=overrides.get("fail_mp_once", False),
            partial_corrupt_on_fail=overrides.get("corrupt_mp", False),
        )
        c_sg = SyntheticComponent(
            ComponentDescriptor(
                component_id="signaturegate-db",
                component_version="1.0.0",
                owner="recovery",
                required_repos={"SignatureGate": "pinned", "SignatureGate-Appsmith": "provenance"},
                supported_modes=("fresh-install", "in-place-upgrade", "full-data-recovery"),
                prerequisites=("core-compose",),
                manual_interventions=({"action": "Appsmith CE browser double-import", "location": "browser"},),
                is_synthetic_fixture=True,
            ),
            shared_state=shared,
        )
        c_stock = SyntheticComponent(
            ComponentDescriptor(
                component_id="commerce-stock-publisher",
                component_version="1.0.0",
                owner="c6-commerce",
                required_repos={"RootedOps": "pinned", "MushroomProcess": "pinned"},
                supported_modes=("fresh-install", "in-place-upgrade", "full-data-recovery"),
                prerequisites=("mushroomprocess-db",),
                quiescence_required=("legacy-stock-timer",),
                external_credentials=("WOO_CATALOG_CONSUMER_KEY", "ERP_AUTHORIZATION"),
                authorization_required=True,
                exclusive_ownership_group="stock-publisher",
                exclusive_owner_id="scoped:rootedops-stock-publisher",
                is_synthetic_fixture=True,
            ),
            shared_state=shared,
            rotate_env_key=overrides.get("rotate_env_key"),
            stop_unrelated_service=overrides.get("stop_unrelated_service"),
        )
        return [c_stock, c_sg, c_mp, c_core]  # Intentionally unsorted to verify topological ordering.

    def test_fresh_install_plan_apply_repeat_noop_and_disabled_external_integrations(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._setup_workspace(Path(d), mode="fresh-install")
            shared = {"unrelated": {"omnigent-test3.service"}}
            comps = self._standard_components(shared)
            orch = DeploymentOrchestrator(
                components=comps,
                state_dir=ws["state"],
                unrelated_services_probe=lambda: sorted(shared["unrelated"]),
            )
            plan = orch.plan(
                mode="fresh-install",
                deployment_dir=ws["deploy"],
                environment_id="test3-clean",
                hostname_suffix="-test3",
                repos=ws["repos"],
                sg_appsmith_provenance=ws["sg_prov"],
                compose_projects=["rootedops-full-test"],
                approved_overrides=[ws["override"]],
                persistent_volumes=["rootedops_erpnext_sites"],
                db_identities={"mp": "mushroomprocess_test", "sg": "signaturegate"},
                exclusive_stock_owner="scoped:rootedops-stock-publisher",
                allow_synthetic_fixtures=True,
            )
            self.assertEqual(plan["mode"], "fresh-install")
            self.assertEqual(plan["external_credentials"]["policy"], "absent-disabled")
            self.assertFalse(plan["activation_policy"]["auto_activate"])
            self.assertTrue(plan["activation_policy"]["isolation_required"])
            self.assertEqual(
                [s["component"]["component_id"] for s in plan["stages"]],
                ["core-compose", "mushroomprocess-db", "commerce-stock-publisher", "signaturegate-db"],
            )

            res1 = orch.apply(plan, repos=ws["repos"])
            self.assertTrue(res1["ok"])
            self.assertFalse(res1["auto_activated"])
            self.assertEqual(shared.get("activated", {}), {})
            self.assertEqual(shared["apply_order"][0], "core-compose")
            self.assertLess(shared["apply_order"].index("mushroomprocess-db"), shared["apply_order"].index("commerce-stock-publisher"))

            # Repeat apply must skip all verified stages without calling apply() again.
            res2 = orch.apply(plan, repos=ws["repos"])
            self.assertTrue(res2["ok"])
            self.assertTrue(all(s["action"] == "skipped_verified" for s in res2["stages"]))
            for c in comps:
                self.assertEqual(c.apply_calls, 1)

    def test_in_place_upgrade_preserves_credentials_and_unrelated_services(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._setup_workspace(Path(d), mode="in-place-upgrade")
            shared = {"unrelated": {"rootedops-order-operator.service", "omnigent.service"}}
            comps = self._standard_components(shared)
            orch = DeploymentOrchestrator(
                components=comps,
                state_dir=ws["state"],
                unrelated_services_probe=lambda: sorted(shared["unrelated"]),
            )
            plan = orch.plan(
                mode="in-place-upgrade",
                deployment_dir=ws["deploy"],
                environment_id="prod-upgrade",
                hostname_suffix="",
                repos=ws["repos"],
                sg_appsmith_provenance=ws["sg_prov"],
                backup_receipt=ws["backup_receipt"],
                exclusive_stock_owner="scoped:rootedops-stock-publisher",
                allow_synthetic_fixtures=True,
            )
            self.assertTrue(plan["existing_identities"]["preserve_without_rotation"])
            self.assertIn("ERPNEXT_API_KEY", plan["existing_identities"]["credential_fingerprints"])
            self.assertNotIn("existing-prod-key", json.dumps(plan))

            res = orch.apply(plan, repos=ws["repos"])
            self.assertTrue(res["ok"])
            self.assertEqual(res["unrelated_services_preserved"], ["omnigent.service", "rootedops-order-operator.service"])

            # Verify rotation detection fails closed.
            ws2 = self._setup_workspace(Path(d) / "rot", mode="in-place-upgrade")
            shared2 = {"unrelated": {"rootedops-order-operator.service"}}
            orch_rot = DeploymentOrchestrator(
                components=self._standard_components(shared2, rotate_env_key="ERPNEXT_API_KEY"),
                state_dir=ws2["state"],
                unrelated_services_probe=lambda: sorted(shared2["unrelated"]),
            )
            plan2 = orch_rot.plan(
                mode="in-place-upgrade",
                deployment_dir=ws2["deploy"],
                environment_id="prod-rot",
                hostname_suffix="",
                repos=ws2["repos"],
                sg_appsmith_provenance=ws2["sg_prov"],
                backup_receipt=ws2["backup_receipt"],
                allow_synthetic_fixtures=True,
            )
            with self.assertRaises(OrchestratorError) as cm:
                orch_rot.apply(plan2, repos=ws2["repos"])
            self.assertEqual(cm.exception.category, "unexpected_credential_rotation")

            # Verify unrelated service disruption fails closed.
            ws3 = self._setup_workspace(Path(d) / "unrel", mode="in-place-upgrade")
            shared3 = {"unrelated": {"rootedops-order-operator.service"}}
            orch_unrel = DeploymentOrchestrator(
                components=self._standard_components(shared3, stop_unrelated_service="rootedops-order-operator.service"),
                state_dir=ws3["state"],
                unrelated_services_probe=lambda: sorted(shared3["unrelated"]),
            )
            plan3 = orch_unrel.plan(
                mode="in-place-upgrade",
                deployment_dir=ws3["deploy"],
                environment_id="prod-unrel",
                hostname_suffix="",
                repos=ws3["repos"],
                sg_appsmith_provenance=ws3["sg_prov"],
                backup_receipt=ws3["backup_receipt"],
                allow_synthetic_fixtures=True,
            )
            with self.assertRaises(OrchestratorError) as cm3:
                orch_unrel.apply(plan3, repos=ws3["repos"])
            self.assertEqual(cm3.exception.category, "unrelated_services_disrupted")

    def test_full_data_recovery_plan_requires_bundle_and_denies_default_activation(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._setup_workspace(Path(d), mode="full-data-recovery")
            shared = {}
            orch = DeploymentOrchestrator(components=self._standard_components(shared), state_dir=ws["state"])
            # Missing bundle fails closed.
            with self.assertRaises(OrchestratorError) as missing:
                orch.plan(
                    mode="full-data-recovery",
                    deployment_dir=ws["deploy"],
                    environment_id="dr-target",
                    hostname_suffix="-test3",
                    repos=ws["repos"],
                    sg_appsmith_provenance=ws["sg_prov"],
                    allow_synthetic_fixtures=True,
                )
            self.assertEqual(missing.exception.category, "missing_required_evidence")

            plan = orch.plan(
                mode="full-data-recovery",
                deployment_dir=ws["deploy"],
                environment_id="dr-target",
                hostname_suffix="-test3",
                repos=ws["repos"],
                sg_appsmith_provenance=ws["sg_prov"],
                recovery_bundle=ws["bundle_dir"],
                exclusive_stock_owner="scoped:rootedops-stock-publisher",
                allow_synthetic_fixtures=True,
            )
            res = orch.apply(plan, repos=ws["repos"])
            self.assertTrue(res["ok"])
            self.assertEqual(shared.get("activated", {}), {})
            # Activation denied on isolated recovery target unless explicit isolated policy override is supplied.
            with self.assertRaises(OrchestratorError) as denied:
                orch.activate(
                    plan,
                    component_id="commerce-stock-publisher",
                    policy_sha256="a" * 64,
                    authorize=True,
                    repos=ws["repos"],
                )
            self.assertEqual(denied.exception.category, "activation_denied_on_isolated_target")

    def test_interrupted_execution_reconciles_safely_and_refuses_corrupt_or_drifted_state(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._setup_workspace(Path(d))
            shared = {}
            comps = self._standard_components(shared, fail_mp_once=True)
            orch = DeploymentOrchestrator(components=comps, state_dir=ws["state"])
            plan = orch.plan(
                mode="fresh-install",
                deployment_dir=ws["deploy"],
                environment_id="test3-int",
                hostname_suffix="-test3",
                repos=ws["repos"],
                sg_appsmith_provenance=ws["sg_prov"],
                allow_synthetic_fixtures=True,
            )
            with self.assertRaises(OrchestratorError) as cm:
                orch.apply(plan, repos=ws["repos"])
            self.assertEqual(cm.exception.category, "stage_apply_failed")
            # core-compose completed; mushroomprocess-db recorded failed (not completed!).
            self.assertEqual(json.loads((ws["state"] / "stages/core-compose.json").read_text())["status"], "completed")
            self.assertEqual(json.loads((ws["state"] / "stages/mushroomprocess-db.json").read_text())["status"], "failed")

            # Resume skips core-compose via verified readback and finishes remaining stages.
            res = orch.apply(plan, repos=ws["repos"])
            self.assertTrue(res["ok"])
            by_stage = {s["component_id"]: s["action"] for s in res["stages"]}
            self.assertEqual(by_stage["core-compose"], "skipped_verified")
            self.assertEqual(by_stage["mushroomprocess-db"], "applied")

            # Deliberate live state drift after completion must refuse silent skip!
            shared.setdefault("drift", {})["core-compose"] = 1
            with self.assertRaises(OrchestratorError) as drifted:
                orch.apply(plan, repos=ws["repos"])
            self.assertEqual(drifted.exception.category, "stage_reconciliation_failed")

            # Corrupt partial failure refuses blind resume.
            ws2 = self._setup_workspace(Path(d) / "corrupt")
            shared2 = {}
            orch2 = DeploymentOrchestrator(
                components=self._standard_components(shared2, fail_mp_once=True, corrupt_mp=True),
                state_dir=ws2["state"],
            )
            plan2 = orch2.plan(
                mode="fresh-install",
                deployment_dir=ws2["deploy"],
                environment_id="test3-corrupt",
                hostname_suffix="-test3",
                repos=ws2["repos"],
                sg_appsmith_provenance=ws2["sg_prov"],
                allow_synthetic_fixtures=True,
            )
            with self.assertRaises(OrchestratorError):
                orch2.apply(plan2, repos=ws2["repos"])
            with self.assertRaises(OrchestratorError) as blocked:
                orch2.apply(plan2, repos=ws2["repos"])
            self.assertEqual(blocked.exception.category, "stage_reconciliation_failed")

    def test_refuses_revision_change_target_drift_and_missing_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._setup_workspace(Path(d), mode="in-place-upgrade")
            shared = {}
            orch = DeploymentOrchestrator(components=self._standard_components(shared), state_dir=ws["state"])
            plan = orch.plan(
                mode="in-place-upgrade",
                deployment_dir=ws["deploy"],
                environment_id="test3-drift",
                hostname_suffix="-test3",
                repos=ws["repos"],
                sg_appsmith_provenance=ws["sg_prov"],
                approved_overrides=[ws["override"]],
                backup_receipt=ws["backup_receipt"],
                allow_synthetic_fixtures=True,
            )

            # 1. Tampering with approved override fails closed.
            ws["override"].write_text("services: {rogue: {}}\n", encoding="utf-8")
            with self.assertRaises(OrchestratorError) as cm_ovr:
                orch.apply(plan, repos=ws["repos"])
            self.assertEqual(cm_ovr.exception.category, "target_or_config_drift")
            ws["override"].write_text("services: {}\n", encoding="utf-8")

            # 2. Removing required pre-upgrade backup receipt fails closed.
            saved_receipt = ws["backup_receipt"].read_bytes()
            ws["backup_receipt"].unlink()
            with self.assertRaises(OrchestratorError) as cm_ev:
                orch.apply(plan, repos=ws["repos"])
            self.assertEqual(cm_ev.exception.category, "missing_required_evidence")
            ws["backup_receipt"].write_bytes(saved_receipt)

            # 3. Changing target identity (machine_id) fails closed.
            wrong_target = dict(plan["target"], machine_id="f" * 32)
            with self.assertRaises(OrchestratorError) as cm_tgt:
                orch.apply(plan, repos=ws["repos"], target_override=wrong_target)
            self.assertEqual(cm_tgt.exception.category, "target_or_config_drift")

            # 4. Advancing repository HEAD after planning fails closed.
            mp = ws["repos"]["MushroomProcess"]
            (mp / "new.sql").write_text("-- change\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(mp), "add", "new.sql"], check=True)
            subprocess.run(["git", "-C", str(mp), "commit", "-qm", "drift"], check=True)
            with self.assertRaises(OrchestratorError) as cm_rev:
                orch.apply(plan, repos=ws["repos"])
            self.assertEqual(cm_rev.exception.category, "repository_revision_changed")

    def test_exclusive_stock_ownership_activation_and_reverse_fence_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._setup_workspace(Path(d), mode="in-place-upgrade")
            shared = {}
            comps = self._standard_components(shared)
            legacy_stock = SyntheticComponent(
                ComponentDescriptor(
                    component_id="legacy-stock-publisher",
                    component_version="0.9.0",
                    owner="c6-commerce",
                    required_repos={"RootedOps": "pinned"},
                    supported_modes=("in-place-upgrade",),
                    prerequisites=("core-compose",),
                    authorization_required=True,
                    exclusive_ownership_group="stock-publisher",
                    exclusive_owner_id="legacy:dank-woo-stock",
                    is_synthetic_fixture=True,
                ),
                shared_state=shared,
            )
            comps.append(legacy_stock)
            orch = DeploymentOrchestrator(components=comps, state_dir=ws["state"])
            plan = orch.plan(
                mode="in-place-upgrade",
                deployment_dir=ws["deploy"],
                environment_id="prod-stock",
                hostname_suffix="",
                repos=ws["repos"],
                sg_appsmith_provenance=ws["sg_prov"],
                backup_receipt=ws["backup_receipt"],
                exclusive_stock_owner="scoped:rootedops-stock-publisher",
                allow_synthetic_fixtures=True,
            )
            orch.apply(plan, repos=ws["repos"])

            # Explicit authorize=False fails closed.
            with self.assertRaises(OrchestratorError) as cm_auth:
                orch.activate(plan, component_id="commerce-stock-publisher", policy_sha256="b" * 64, authorize=False, repos=ws["repos"])
            self.assertEqual(cm_auth.exception.category, "explicit_authorization_required")

            # Activating legacy writer when plan designates scoped writer fails closed.
            with self.assertRaises(OrchestratorError) as cm_owner:
                orch.activate(plan, component_id="legacy-stock-publisher", policy_sha256="b" * 64, authorize=True, repos=ws["repos"])
            self.assertEqual(cm_owner.exception.category, "exclusive_ownership_policy_mismatch")

            # Activating the designated scoped stock publisher succeeds and records exclusive owner.
            act = orch.activate(plan, component_id="commerce-stock-publisher", policy_sha256="b" * 64, authorize=True, repos=ws["repos"])
            self.assertEqual(act["exclusive_owner_id"], "scoped:rootedops-stock-publisher")
            self.assertEqual(json.loads((ws["state"] / "exclusive-owners.json").read_text())["stock-publisher"], "scoped:rootedops-stock-publisher")

            # Safe backup fencing/rollback runs in reverse topological order and clears active ownership.
            fence = orch.fence_or_rollback(plan, reason="pre-backup-fence", repos=ws["repos"])
            self.assertTrue(fence["ok"])
            self.assertEqual(shared.get("activated", {}), {})
            self.assertEqual(json.loads((ws["state"] / "exclusive-owners.json").read_text()), {})
            self.assertLess(
                shared["fence_order"].index("commerce-stock-publisher"),
                shared["fence_order"].index("core-compose"),
            )

    def test_unavailable_required_c6_component_and_lock_and_cli_adapter_guards(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._setup_workspace(Path(d))
            unavail = UnavailableRequiredComponent(
                ComponentDescriptor(
                    component_id="commerce-c6-suite",
                    component_version="0.0.0-pending",
                    owner="c6-commerce",
                    required_repos={"RootedOps": "pinned"},
                    supported_modes=("fresh-install",),
                    available=False,
                ),
                reason="Awaiting C.6 adapter",
            )
            orch = DeploymentOrchestrator(components=[unavail], state_dir=ws["state"])
            with self.assertRaises(OrchestratorError) as cm:
                orch.plan(
                    mode="fresh-install",
                    deployment_dir=ws["deploy"],
                    environment_id="test3-c6",
                    hostname_suffix="-test3",
                    repos=ws["repos"],
                    allow_synthetic_fixtures=True,
                )
            self.assertEqual(cm.exception.category, "unavailable_required_component")

            # Synthetic fixture rejected when allow_synthetic_fixtures=False.
            shared = {}
            orch_syn = DeploymentOrchestrator(components=self._standard_components(shared), state_dir=ws["state"] / "s2")
            with self.assertRaises(OrchestratorError) as cm_syn:
                orch_syn.plan(
                    mode="fresh-install",
                    deployment_dir=ws["deploy"],
                    environment_id="test3-syn",
                    hostname_suffix="-test3",
                    repos=ws["repos"],
                    sg_appsmith_provenance=ws["sg_prov"],
                    allow_synthetic_fixtures=False,
                )
            self.assertEqual(cm_syn.exception.category, "synthetic_fixture_not_permitted")

            # Exclusive target lock blocks concurrent apply.
            plan = orch_syn.plan(
                mode="fresh-install",
                deployment_dir=ws["deploy"],
                environment_id="test3-lock",
                hostname_suffix="-test3",
                repos=ws["repos"],
                sg_appsmith_provenance=ws["sg_prov"],
                allow_synthetic_fixtures=True,
            )
            lock_file = (ws["state"] / "s2") / "target.lock"
            fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaises(OrchestratorError) as cm_lock:
                    orch_syn.apply(plan, repos=ws["repos"])
                self.assertEqual(cm_lock.exception.category, "target_busy")
            finally:
                os.close(fd)

            # CliComponentAdapter exchanges sanitized JSON and rejects plaintext secrets.
            def fake_cli(cmd, *, input=None, capture_output=False, check=False):
                op = cmd[-1]
                if op == "preflight":
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "status": "new", "changes": ["c"]}).encode(), stderr=b"")
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "status": "ok", "readback": {"api_password": "leaked-secret"}}).encode(), stderr=b"")

            adapter = CliComponentAdapter(
                ComponentDescriptor(
                    component_id="c6-cli-probe",
                    component_version="1.0.0",
                    owner="c6-commerce",
                    supported_modes=("fresh-install",),
                ),
                command_prefix=["python3", "scripts/fake_c6.py"],
                runner=fake_cli,
            )
            ctx = ExecutionContext(
                mode="fresh-install",
                plan_sha256="0" * 64,
                target=plan["target"],
                revisions=plan["revisions"],
                deployment_dir=ws["deploy"],
                state_dir=ws["state"],
            )
            self.assertTrue(adapter.preflight(ctx).ok)
            with self.assertRaises(ComponentContractError):
                adapter.verify(ctx)
            with self.assertRaises(ComponentContractError):
                assert_sanitized({"nested": {"secret_value": "plaintext-leak"}})


if __name__ == "__main__":
    unittest.main()
