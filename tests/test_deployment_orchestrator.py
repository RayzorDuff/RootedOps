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
    CoreComposeComponent,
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

    def test_default_registry_binds_real_c6_commerce_release_and_seals_profile_and_artifacts(self):
        from deployment_orchestrator import _prepare_runtime_binding, build_default_components

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            ws = self._setup_workspace(root, mode="fresh-install")
            # Put a receipt with isolated -test3 hosts so build_commerce_profile derives isolated hostnames.
            (ws["deploy"] / "receipt.json").write_text(json.dumps({
                "mode": "isolated-full-test",
                "hostname_suffix": "-test3",
                "hosts": {
                    "erpnext": "erp-test3.dankmushrooms.net",
                    "dank-wordpress": "shop-test3.dankmushrooms.net",
                },
            }) + "\n", encoding="utf-8")
            woo_zip = root / "woocommerce.9.8.5.zip"
            woo_zip.write_bytes(b"PK\x03\x04woo-test")
            woo_sha = hashlib.sha256(woo_zip.read_bytes()).hexdigest()

            # Use real RootedOps checkout (which contains scripts/commerce_release.py).
            repos_with_c6 = dict(ws["repos"], RootedOps=ROOT)
            binding, opts = _prepare_runtime_binding(
                mode="fresh-install",
                deployment_dir=ws["deploy"],
                state_dir=ws["state"],
                repos=repos_with_c6,
                commerce_python=root / "venv/bin/python",
                runtime_user="rootedops",
                systemd_dir=root / "systemd",
                run_dir=root / "run",
                woo_zip=woo_zip,
                woo_sha256=woo_sha,
            )
            profile_data = json.loads(Path(binding["commerce_profile_path"]).read_text(encoding="utf-8"))
            self.assertEqual(profile_data["erp_site"], "erp-test3.dankmushrooms.net")
            self.assertEqual(profile_data["wordpress_url"], "https://shop-test3.dankmushrooms.net/")
            self.assertEqual(profile_data["receiver_config"], "")

            comps = build_default_components(
                repos=repos_with_c6,
                deployment_dir=ws["deploy"],
                state_dir=ws["state"],
                mode="fresh-install",
                runtime_binding=binding,
            )
            ids = [c.descriptor.component_id for c in comps]
            self.assertIn("commerce-release", ids)
            self.assertNotIn("n8n-workflows", ids)  # Consolidated into commerce-release; no duplicate n8n stage.
            c6 = next(c for c in comps if c.descriptor.component_id == "commerce-release")
            self.assertTrue(c6.descriptor.available)
            self.assertIn("--component-interface", c6.command_prefix)
            self.assertIn(str(Path(binding["commerce_profile_path"]).resolve()), c6.command_prefix)
            self.assertIn("rootedops", c6.command_prefix)

            # Missing scripts/commerce_release.py in repo must fail closed via UnavailableRequiredComponent.
            missing_comps = build_default_components(
                repos=ws["repos"],  # Fake repo without scripts/commerce_release.py
                deployment_dir=ws["deploy"],
                state_dir=ws["state"],
                mode="fresh-install",
                runtime_binding=binding,
            )
            c6_missing = next(c for c in missing_comps if c.descriptor.component_id == "commerce-release")
            self.assertFalse(c6_missing.descriptor.available)

            # Tampering with sealed commerce profile or woo ZIP after planning fails closed on apply.
            shared = {}
            orch = DeploymentOrchestrator(components=self._standard_components(shared), state_dir=ws["state"] / "p")
            plan = orch.plan(
                mode="fresh-install",
                deployment_dir=ws["deploy"],
                environment_id="test3-seal",
                hostname_suffix="-test3",
                repos=ws["repos"],
                sg_appsmith_provenance=ws["sg_prov"],
                runtime_binding=binding,
                allow_synthetic_fixtures=True,
            )
            prof_file = Path(binding["commerce_profile_path"])
            orig_prof = prof_file.read_text(encoding="utf-8")
            prof_file.write_text(json.dumps({**profile_data, "erp_site": "erp.danks.store"}), encoding="utf-8")
            with self.assertRaises(OrchestratorError) as cm_prof:
                orch.apply(plan, repos=ws["repos"])
            self.assertEqual(cm_prof.exception.category, "target_or_config_drift")
            prof_file.write_text(orig_prof, encoding="utf-8")

            woo_zip.write_bytes(b"TAMPERED")
            with self.assertRaises(OrchestratorError) as cm_woo:
                orch.apply(plan, repos=ws["repos"])
            self.assertEqual(cm_woo.exception.category, "target_or_config_drift")

    def test_real_c6_component_outer_plan_binding_live_readback_and_quiescent_fence(self):
        import commerce_release as crel
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo = root / "ro"
            mp_repo = root / "mp"
            (repo / "config/systemd").mkdir(parents=True)
            (repo / "erpnext/apps/rootedops_commerce").mkdir(parents=True)
            (repo / "erpnext/apps/rootedops_commerce/hooks.py").write_text("new")
            (mp_repo / "appsmith").mkdir(parents=True)
            (mp_repo / "appsmith/MushroomProcess.json").write_text('{"app":"mp"}')
            (mp_repo / "schema/pgsql/ops").mkdir(parents=True)
            (mp_repo / "schema/pgsql/ops/commerce_completion_grants.sql").write_text("GRANTS")
            env_file = root / ".env"
            env_file.write_text("MP_BRIDGE_DB_PASSWORD=pw\n")
            os.chmod(env_file, 0o600)
            systemd_dir = root / "systemd"
            systemd_dir.mkdir()
            run_dir = root / "run"
            run_dir.mkdir()
            prof_file = root / "profile.json"
            prof_data = {
                "mp_container": "mp-pg",
                "mp_database": "mp_test",
                "mp_owner": "mp_test",
                "mp_shipping_worker_login": "reviewed_direct_login",
                "erp_backend": "erp-be",
                "erp_site": "erp-test3.dankmushrooms.net",
                "wordpress_container": "wp-dank",
                "wordpress_url": "https://shop-test3.dankmushrooms.net/",
                "inbox_container": "",
                "inbox_database": "",
                "receiver_config": "",
                "n8n_container": "n8n-test",
                "isolated_target": "",
                "mp_host": "",
            }
            prof_file.write_text(json.dumps(prof_data))
            p_sha = crel.profile_sha256(prof_data)

            host = {
                "running": True,
                "migrations": 0,
                "app": "new",
                "plugins": True,
                "n8n_action": "unchanged",
                "n8n_published": False,
                "n8n_running_execs": [],
                "n8n_exec_error": False,
                "stock_writers": [],
                "operating_defaults_fail": False,
                "active_timers": {},
                "svc_active": "inactive",
                "systemctl_fail": False,
                "n8n_unpublished_called": False,
            }

            def fake_run(argv, text=True, capture_output=True, input=None, stdout=None, **kw):
                cmd = " ".join(str(x) for x in argv)
                ok = lambda out="", code=0, err="": SimpleNamespace(returncode=code, stdout=out, stderr=err)
                if argv[0] == "git":
                    return ok({"rev-parse": "a" * 40, "branch": "main", "status": "", "ls-files": crel.APP + "/hooks.py"}[argv[4]] + "\n")
                if "inspect" in argv:
                    return ok("true\n" if host["running"] and "State" in cmd else "sha256:img\n", 0 if host["running"] else 1)
                if "deploy_latest_migrations.sh" in cmd:
                    if "--dry-run" in argv:
                        return ok(f"DEPLOY_LATEST_MIGRATIONS_PLAN_OK: pending_first={host['migrations']} (x)\n")
                    host["migrations"] = 0
                    return ok()
                if "pg_dump" in cmd:
                    stdout.write(b"dump")
                    return ok()
                if "pg_restore" in cmd:
                    return ok()
                if "sha256sum" in cmd:
                    return ok(hashlib.sha256(host["app"].encode()).hexdigest() + "  hooks.py\n")
                if "deploy_wordpress.sh" in cmd:
                    return ok() if host["plugins"] else ok("", 1, "DRY_RUN: bind-mount refresh would recreate only x")
                if "install_n8n_workflows.py" in cmd:
                    if "plan" in argv:
                        return ok(json.dumps({"ok": True, "workflows": [{"id": "RoCatRequests001", "action": host["n8n_action"], "published": host["n8n_published"]}]}))
                    if "unpublish" in argv:
                        host["n8n_unpublished_called"] = True
                        host["n8n_published"] = False
                        return ok(json.dumps({"ok": True}))
                    if "executions" in argv:
                        if host["n8n_exec_error"]:
                            return ok(json.dumps({"ok": False, "running": None, "error": "DB_NOT_FOUND"}), 1)
                        return ok(json.dumps({"ok": True, "running": host["n8n_running_execs"], "running_count": len(host["n8n_running_execs"])}))
                    host["n8n_action"] = "unchanged"
                    return ok(json.dumps({"ok": True}))
                if "commerce_operating_defaults.py" in cmd:
                    if host["operating_defaults_fail"]:
                        return ok("", 1, "boom")
                    return ok(json.dumps({
                        "stock_writers": host["stock_writers"],
                        "one_stock_writer": len(host["stock_writers"]) == 1,
                        "shipment_delivery_enabled": False,
                        "components": host["active_timers"],
                    }))
                if "deploy_commerce_release_b.py" in cmd:
                    return ok(json.dumps({"ok": True}))
                if argv[:2] == ["systemctl", "show"]:
                    if host["systemctl_fail"]:
                        return ok("", 1, "Failed to connect to bus")
                    unit = argv[-1]
                    if unit.endswith(".service"):
                        return ok(f"loaded\n{host['svc_active']}\n")
                    return ok("loaded\ninactive\n")
                if argv[:3] == ["sudo", "systemctl", "stop"]:
                    return ok()
                if argv[:2] == ["systemctl", "list-units"]:
                    if host["systemctl_fail"]:
                        return ok("", 1, "Failed to connect to bus")
                    return ok("")
                if argv[:3] == ["sudo", "test", "-f"]:
                    return ok("", 1)
                raise AssertionError(cmd)

            ns = SimpleNamespace(
                repo=repo, mp_repo=mp_repo, dotenv=env_file, python=Path(sys.executable),
                profile=prof_file, state_dir=root / "c6-state", systemd_dir=systemd_dir,
                run_dir=run_dir, runtime_user="rootedops",
            )
            (root / "c6-state").mkdir(mode=0o700)

            with patch.object(crel.deploy, "check_venv_psycopg", return_value={"ok": True, "version": "3.2"}):
                # 1. Wrong profile SHA-256 fails closed immediately.
                req_bad_prof = {
                    "interface_version": 1, "mode": "fresh-install", "plan_sha256": "c" * 64,
                    "revisions": {"RootedOps": "a" * 40, "MushroomProcess": "a" * 40},
                    "extra": {"profile_sha256": "0" * 64},
                }
                with self.assertRaisesRegex(crel.Stopped, "Host profile digest"):
                    crel.Component(crel.Release(ns, run=fake_run), req_bad_prof)

                # 2. Fresh-install preflight BEFORE containers start -> internal steps unconfigured;
                #    verify with require_internal_components=True MUST fail closed (never silently pass unconfigured!).
                host["running"] = False
                req_fresh = {
                    "interface_version": 1, "mode": "fresh-install", "plan_sha256": "c" * 64,
                    "revisions": {"RootedOps": "a" * 40, "MushroomProcess": "a" * 40},
                    "extra": {"profile_sha256": p_sha},
                }
                pre = crel.Component(crel.Release(ns, run=fake_run), req_fresh).preflight()
                self.assertTrue(pre["ok"])
                self.assertIn("mushroomprocess_migrations", pre["evidence"]["unconfigured"])
                self.assertFalse(pre["readback"]["full_acceptance_complete"])
                self.assertTrue(pre["readback"]["appsmith_browser_acceptance_required"])

                req_verify_strict = dict(req_fresh, extra={"profile_sha256": p_sha, "require_internal_components": True})
                ver_missing = crel.Component(crel.Release(ns, run=fake_run), req_verify_strict).verify()
                self.assertFalse(ver_missing["ok"])
                self.assertEqual(ver_missing["status"], "missing_required_internal")

                # 3. After fresh bootstrap starts containers, migrations legitimately transition unconfigured -> pending.
                host["running"] = True
                host["migrations"] = 3
                req_apply = dict(req_fresh, extra={
                    "profile_sha256": p_sha,
                    "require_reviewed_plan": True,
                    "reviewed_preflight": pre["evidence"],
                    "require_internal_components": True,
                })
                with open(os.devnull, "w") as quiet, patch.object(sys, "stderr", quiet):
                    applied = crel.Component(crel.Release(ns, run=fake_run), req_apply).apply()
                self.assertTrue(applied["ok"], applied)
                self.assertFalse(applied["readback"]["writers_enabled"])

                # 4. On in-place-upgrade, an unreviewed newly pending step MUST be refused!
                host["migrations"] = 1
                req_upg_drift = {
                    "interface_version": 1, "mode": "in-place-upgrade", "plan_sha256": "d" * 64,
                    "revisions": {"RootedOps": "a" * 40, "MushroomProcess": "a" * 40},
                    "extra": {
                        "profile_sha256": p_sha,
                        "require_reviewed_plan": True,
                        "reviewed_preflight": {**pre["evidence"], "pending": [], "unconfigured": []},
                    },
                }
                with self.assertRaisesRegex(crel.Stopped, "Unreviewed pending operations"):
                    crel.Component(crel.Release(ns, run=fake_run), req_upg_drift).apply()
                host["migrations"] = 0

                # 5. Live host-systemd readback must reflect real active writers (NEVER hardcoded False!)
                #    and refuse active stock on fresh-install.
                ns_host = SimpleNamespace(**{**ns.__dict__, "systemd_dir": Path("/etc/systemd/system")})
                host["stock_writers"] = ["scoped:rootedops-stock-publisher"]
                ver_active = crel.Component(crel.Release(ns_host, run=fake_run), req_verify_strict).verify()
                self.assertFalse(ver_active["ok"])
                self.assertTrue(ver_active["readback"]["writers_enabled"])
                self.assertEqual(ver_active["status"], "unexpected_active_stock_writer")
                # Isolated non-host systemd_dir must not pick up unrelated host systemd timers.
                ver_iso = crel.Component(crel.Release(ns, run=fake_run), req_verify_strict).verify()
                self.assertTrue(ver_iso["ok"])
                self.assertFalse(ver_iso["readback"]["writers_enabled"])
                host["stock_writers"] = []

                # 5b. Undetermined writer status MUST fail closed (never report verified isolation!).
                host["operating_defaults_fail"] = True
                ver_undet = crel.Component(crel.Release(ns, run=fake_run), req_verify_strict).verify()
                self.assertFalse(ver_undet["ok"])
                self.assertEqual(ver_undet["status"], "writer_state_undetermined")
                self.assertFalse(ver_undet["readback"]["writer_state_determined"])
                host["operating_defaults_fail"] = False

                # 5c. Unauthorized active timer/marker OR unauthorized published workflow on isolated fresh-install fails closed;
                #     explicitly authorized local synthetic workflow passes while keeping production_writers_enabled=False.
                host["active_timers"] = {"admission": {"timer": "active", "authorized": False, "last_result": None}}
                ver_timer = crel.Component(crel.Release(ns_host, run=fake_run), req_verify_strict).verify()
                self.assertFalse(ver_timer["ok"])
                self.assertEqual(ver_timer["status"], "unexpected_active_writers")
                host["active_timers"] = {}

                host["n8n_published"] = True
                ver_unauth_wf = crel.Component(crel.Release(ns, run=fake_run), req_verify_strict).verify()
                self.assertFalse(ver_unauth_wf["ok"])
                self.assertEqual(ver_unauth_wf["status"], "unexpected_published_workflows")
                req_verify_local_wf = dict(
                    req_fresh,
                    extra={"profile_sha256": p_sha, "require_internal_components": True, "authorized_local_workflows": ["RoCatRequests001"]},
                )
                ver_auth_wf = crel.Component(crel.Release(ns, run=fake_run), req_verify_local_wf).verify()
                self.assertTrue(ver_auth_wf["ok"], ver_auth_wf)
                self.assertFalse(ver_auth_wf["readback"]["production_writers_enabled"])
                self.assertEqual(ver_auth_wf["readback"]["writers_live"]["authorized_local_workflows"], ["RoCatRequests001"])
                host["n8n_published"] = False

                # 6. Fence unpublishes n8n workflows and proves BOTH systemd services AND in-flight n8n executions drained;
                #    fails closed on drain timeout, n8n execution read error, or systemctl read error!
                host["svc_active"] = "active"
                req_fence_timeout = dict(req_fresh, extra={"profile_sha256": p_sha, "drain_timeout_seconds": 0})
                f_fail = crel.Component(crel.Release(ns_host, run=fake_run), req_fence_timeout).rollback_or_fence()
                self.assertFalse(f_fail["ok"])
                self.assertEqual(f_fail["status"], "drain_timeout")
                self.assertTrue(host["n8n_unpublished_called"])
                host["svc_active"] = "inactive"

                host["n8n_running_execs"] = [{"id": 7, "workflowId": "RoCatRequests001", "status": "running"}]
                f_n8n_busy = crel.Component(crel.Release(ns, run=fake_run), req_fence_timeout).rollback_or_fence()
                self.assertFalse(f_n8n_busy["ok"])
                self.assertEqual(f_n8n_busy["status"], "drain_timeout")
                host["n8n_running_execs"] = []

                host["n8n_exec_error"] = True
                f_n8n_err = crel.Component(crel.Release(ns, run=fake_run), req_fence_timeout).rollback_or_fence()
                self.assertFalse(f_n8n_err["ok"])
                self.assertEqual(f_n8n_err["status"], "quiescence_uncertain")
                host["n8n_exec_error"] = False

                host["systemctl_fail"] = True
                f_sysd_err = crel.Component(crel.Release(ns_host, run=fake_run), req_fence_timeout).rollback_or_fence()
                self.assertFalse(f_sysd_err["ok"])
                self.assertEqual(f_sysd_err["status"], "quiescence_uncertain")
                host["systemctl_fail"] = False

                f_ok = crel.Component(crel.Release(ns_host, run=fake_run), req_fence_timeout).rollback_or_fence()
                self.assertTrue(f_ok["ok"], f_ok)
                self.assertTrue(f_ok["readback"]["drained"])
                self.assertTrue(f_ok["readback"]["n8n_fenced"])
                self.assertTrue(f_ok["readback"]["n8n_drained"])

                # 6b. Browser acceptance evidence binds to profile, revisions, and Appsmith export hash.
                self.assertFalse(crel.Component(crel.Release(ns, run=fake_run), req_verify_strict).verify()["readback"]["full_acceptance_complete"])
                rec_res = crel.record_browser_acceptance(crel.Release(ns, run=fake_run), operator="operator-test", notes="Stage 5 complete")
                self.assertTrue(rec_res["ok"])
                ver_full = crel.Component(crel.Release(ns, run=fake_run), req_verify_strict).verify()
                self.assertTrue(ver_full["readback"]["full_acceptance_complete"])
                self.assertFalse(ver_full["readback"]["appsmith_browser_acceptance_required"])
                # Changing the Appsmith export invalidates prior browser acceptance automatically.
                (mp_repo / "appsmith/MushroomProcess.json").write_text('{"app":"mp-v2"}')
                ver_stale = crel.Component(crel.Release(ns, run=fake_run), req_verify_strict).verify()
                self.assertFalse(ver_stale["readback"]["full_acceptance_complete"])
                self.assertTrue(ver_stale["readback"]["appsmith_browser_acceptance_required"])
                (mp_repo / "appsmith/MushroomProcess.json").write_text('{"app":"mp"}')

                # 7. Activation on isolated fresh-install refused without explicit isolated target & override.
                req_act = dict(req_fresh, extra={
                    "profile_sha256": p_sha,
                    "authorization": {"authorized": True, "policy_sha256": "b" * 64},
                })
                with self.assertRaisesRegex(crel.Stopped, "Refusing production stock publisher activation"):
                    crel.Component(crel.Release(ns, run=fake_run), req_act).activate()

    def test_mushroomprocess_delegated_upgrade_reconcile_accepts_initialized_and_rejects_drift(self):
        from deployment_component import ExecutionContext, MushroomProcessDbComponent
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            mp_repo = root / "mp"
            mp_repo.mkdir()
            comp = MushroomProcessDbComponent()
            ctx = ExecutionContext(
                mode="in-place-upgrade",
                plan_sha256="a" * 64,
                target={"deployment_dir": str(root)},
                revisions={"MushroomProcess": "b" * 40},
                deployment_dir=root,
                state_dir=root / "state",
                repos={"MushroomProcess": mp_repo},
            )
            delegated_prior = {
                "status": "completed",
                "state_digest": "pre-migration-digest",
                "readback": {"state": "needs_forward_migration", "delegated_to": "commerce-release"},
            }
            # After commerce-release applies forward migrations, live DB is "initialized":
            # repeat-apply reconciliation must accept it as complete-verified.
            with patch.object(
                comp,
                "_inspect",
                return_value={"state": "initialized", "state_digest": "post-migration-digest", "reason": "ok"},
            ):
                rec = comp.reconcile(ctx, delegated_prior)
            self.assertTrue(rec.ok)
            self.assertEqual(rec.status, "complete-verified")
            self.assertEqual(rec.state_digest, "post-migration-digest")

            # Unexpected partial/unknown state must still fail closed.
            with patch.object(
                comp,
                "_inspect",
                return_value={"state": "partial_or_unknown", "state_digest": "bad-digest", "reason": "broken"},
            ):
                rec_bad = comp.reconcile(ctx, delegated_prior)
            self.assertFalse(rec_bad.ok)
            self.assertEqual(rec_bad.status, "drifted")

    def test_outer_orchestrator_interrupted_migration_retains_original_dump_and_inner_plan(self):
        """Interrupted migration via outer DeploymentOrchestrator reuses the original stored inner plan
        and verified pre-migration dump on resume, and refuses unreviewed new pending steps."""
        import commerce_release as crel
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as d:
            ws = self._setup_workspace(Path(d), mode="in-place-upgrade")
            ro = ws["repos"]["RootedOps"]
            mp = ws["repos"]["MushroomProcess"]
            (ro / "config/systemd").mkdir(parents=True, exist_ok=True)
            (ro / "erpnext/apps/rootedops_commerce").mkdir(parents=True, exist_ok=True)
            (ro / "erpnext/apps/rootedops_commerce/hooks.py").write_text("new")
            (mp / "appsmith").mkdir(parents=True, exist_ok=True)
            (mp / "appsmith/MushroomProcess.json").write_text('{"app":"mp"}')
            (mp / "schema/pgsql/ops").mkdir(parents=True, exist_ok=True)
            (mp / "schema/pgsql/ops/commerce_completion_grants.sql").write_text("GRANTS")
            for name in crel.deploy.SYSTEMD_UNITS:
                (ro / "config/systemd" / name).write_text("[Unit]\n")
            subprocess.run(["git", "-C", str(ro), "add", "."], check=True)
            subprocess.run(["git", "-C", str(ro), "commit", "-q", "-m", "add commerce files"], check=True)
            subprocess.run(["git", "-C", str(mp), "add", "."], check=True)
            subprocess.run(["git", "-C", str(mp), "commit", "-q", "-m", "add grants"], check=True)

            env_file = ws["deploy"] / ".env"
            env_file.write_text(
                env_file.read_text()
                + 'COMMERCE_STOCK_MP_DSN="host=127.0.0.1 dbname=mp_test user=mp_stock_publisher password=KEEPME"\n'
            )
            os.chmod(env_file, 0o600)

            prof_data = {
                "mp_container": "mp-pg",
                "mp_database": "mp_test",
                "mp_owner": "mp_test",
                "mp_shipping_worker_login": "nologin",
                "erp_backend": "",
                "erp_site": "erp-test3.dankmushrooms.net",
                "wordpress_container": "",
                "wordpress_url": "https://shop-test3.dankmushrooms.net/",
                "inbox_container": "",
                "inbox_database": "",
                "receiver_config": "",
                "n8n_container": "",
                "isolated_target": "",
                "mp_host": "127.0.0.1",
            }
            ws["state"].mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(ws["state"], 0o700)
            prof_file = ws["state"] / "commerce-profile.json"
            prof_file.write_text(json.dumps(prof_data))
            p_sha = crel.profile_sha256(prof_data)
            sysd_dir = ws["state"] / "systemd"
            sysd_dir.mkdir(mode=0o700)
            run_dir = ws["state"] / "run"
            run_dir.mkdir(mode=0o700)
            c6_state = ws["state"] / "commerce-release"
            c6_state.mkdir(mode=0o700)

            ro_rev = subprocess.check_output(["git", "-C", str(ro), "rev-parse", "HEAD"], text=True).strip()
            mp_rev = subprocess.check_output(["git", "-C", str(mp), "rev-parse", "HEAD"], text=True).strip()

            host = {
                "migrations": 1,
                "identity": False,
                "fail_identity": True,
                "dump_count": 0,
                "extra_pending_wp": False,
            }

            def fake_run(argv, text=True, capture_output=True, input=None, stdout=None, **kw):
                cmd = " ".join(str(x) for x in argv)
                ok = lambda out="", code=0, err="": SimpleNamespace(returncode=code, stdout=out, stderr=err)
                if argv[0] == "git":
                    repo_path = Path(argv[3])
                    rev = ro_rev if repo_path.resolve() == ro.resolve() else mp_rev
                    return ok({"rev-parse": rev, "branch": "main", "status": "", "ls-files": crel.APP + "/hooks.py"}[argv[4]] + "\n")
                if "inspect" in argv:
                    return ok("true\n")
                if "pg_dump" in cmd:
                    host["dump_count"] += 1
                    stdout.write(f"ORIGINAL-PRE-MIGRATION-DUMP-{host['dump_count']}".encode())
                    return ok()
                if "pg_restore" in cmd:
                    return ok()
                if "deploy_latest_migrations.sh" in cmd:
                    if "--dry-run" in argv:
                        return ok(f"DEPLOY_LATEST_MIGRATIONS_PLAN_OK: pending_first={host['migrations']} (x)\n")
                    if "--skip-verify" in argv:
                        host["migrations"] = 0
                        return ok()
                    if not host["identity"]:
                        return ok("", 1, "ERROR: mp_stock_publisher cannot use its interface")
                    return ok()
                if "provision_stock_publisher.py" in cmd:
                    if "check" in argv:
                        return ok(json.dumps({"ready": host["identity"], "credential": {"login": "mp_stock_publisher"}, "problems": []}), 0 if host["identity"] else 1)
                    if host["fail_identity"]:
                        return ok("", 1, "Refused: simulated interruption after schema migration")
                    host["identity"] = True
                    return ok(json.dumps({"ready": True}))
                if "deploy_wordpress.sh" in cmd:
                    return ok("", 1, "DRY_RUN: bind-mount refresh would recreate only x") if host["extra_pending_wp"] else ok()
                if "commerce_operating_defaults.py" in cmd:
                    return ok(json.dumps({"stock_writers": [], "one_stock_writer": True, "shipment_delivery_enabled": False, "components": {}}))
                if argv[:3] == ["sudo", "test", "-f"]:
                    return ok("", 1)
                raise AssertionError(cmd)

            ns = SimpleNamespace(
                repo=ro, mp_repo=mp, dotenv=env_file, python=Path(sys.executable),
                profile=prof_file, state_dir=c6_state, systemd_dir=sysd_dir,
                run_dir=run_dir, runtime_user="rootedops",
            )

            def cli_runner(argv, input=None, **kw):
                req = json.loads(input.decode() if isinstance(input, bytes) else input)
                op = argv[-1]
                try:
                    with open(os.devnull, "w") as quiet, patch.object(sys, "stderr", quiet):
                        ans = getattr(crel.Component(crel.Release(ns, run=fake_run), req), op)()
                    return SimpleNamespace(returncode=0, stdout=json.dumps(ans).encode(), stderr=b"")
                except crel.Stopped as exc:
                    return SimpleNamespace(returncode=1, stdout=b"", stderr=str(exc).encode())

            adapter = CliComponentAdapter(
                ComponentDescriptor(
                    component_id="commerce-release",
                    component_version="1.0.0",
                    owner="c6-commerce",
                    required_repos={"RootedOps": "pinned", "MushroomProcess": "pinned"},
                    supported_modes=("fresh-install", "in-place-upgrade", "full-data-recovery"),
                    authorization_required=True,
                ),
                command_prefix=["commerce_release.py", "--component-interface"],
                runner=cli_runner,
            )

            with patch.object(crel.deploy, "check_venv_psycopg", return_value={"ok": True, "version": "3.3.6"}):
                orch = DeploymentOrchestrator(components=[adapter], state_dir=ws["state"])
                opts = {"profile_sha256": p_sha}
                rb = {"commerce_profile_path": str(prof_file), "commerce_profile_sha256": p_sha}
                plan = orch.plan(
                    mode="in-place-upgrade",
                    deployment_dir=ws["deploy"],
                    environment_id="test3-outer-resume",
                    hostname_suffix="-test3",
                    repos=ws["repos"],
                    backup_receipt=ws["backup_receipt"],
                    options=opts,
                    runtime_binding=rb,
                )
                initial_inner_sha = plan["stages"][0]["preflight"]["evidence"]["inner_plan_sha256"]

                # Attempt 1: schema migration commits + verified dump created, then interrupts at stock_publisher_identity.
                with self.assertRaises(OrchestratorError) as cm_int:
                    orch.apply(plan, repos=ws["repos"], options=opts)
                self.assertEqual(cm_int.exception.category, "stage_apply_failed")
                self.assertEqual(host["dump_count"], 1)
                self.assertEqual(host["migrations"], 0)
                orig_ev_dir = c6_state / initial_inner_sha[:16]
                orig_dump = orig_ev_dir / "mushroomprocess.dump"
                self.assertTrue(orig_dump.is_file())
                orig_dump_sha = hashlib.sha256(orig_dump.read_bytes()).hexdigest()

                # If an unreviewed pending operation appears before resume (e.g. a newly pending step),
                # resuming the outer plan MUST fail closed rather than implicitly authorizing it.
                host["fail_identity"] = False
                prof_data_wp = dict(prof_data, wordpress_container="wp-dank")
                ns.profile.write_text(json.dumps(prof_data_wp))
                with self.assertRaises(OrchestratorError) as cm_drift:
                    orch.apply(plan, repos=ws["repos"], options=opts)
                self.assertEqual(cm_drift.exception.category, "target_or_config_drift")
                ns.profile.write_text(json.dumps(prof_data))

                # Attempt 2: Resume the EXACT SAME outer plan -> reuses original stored inner plan & original dump!
                res = orch.apply(plan, repos=ws["repos"], options=opts)
                self.assertTrue(res["ok"])
                self.assertEqual(host["dump_count"], 1)  # Never overwrote or recreated the pre-migration backup!
                stage_receipt = json.loads((ws["state"] / "stages/commerce-release.json").read_text())
                ev = stage_receipt["evidence"]
                self.assertEqual(ev["stored_inner_plan_sha256"], initial_inner_sha)
                self.assertEqual(ev["evidence_dir"], str(orig_ev_dir))
                self.assertTrue(ev["resumed_from_prior_attempt"])
                self.assertEqual(ev["pre_migration_dump"], str(orig_dump))
                self.assertEqual(ev["pre_migration_dump_sha256"], orig_dump_sha)
                # Verify only the single original inner plan folder exists under c6_state (no second folder minted!).
                plan_dirs = [p for p in c6_state.iterdir() if p.is_dir() and (p / "plan.json").is_file()]
                self.assertEqual(plan_dirs, [orig_ev_dir])

                # Independent verify also references the exact preserved inner plan & dump.
                ver = orch.verify(plan, repos=ws["repos"], options=opts)
                self.assertTrue(ver["ok"])
                self.assertEqual(ver["stages"][0]["evidence"]["stored_inner_plan_sha256"], initial_inner_sha)
                self.assertEqual(ver["stages"][0]["evidence"]["pre_migration_dump_sha256"], orig_dump_sha)


class ExistingInstallation(unittest.TestCase):
    """An installation that host_recovery.py did not prepare has no receipt.json."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.containers = {"db": {"Id": "a", "Image": "sha256:1", "State": {"Running": True},
                                  "Mounts": [{"Name": "data"}], "Config": {"Env": ["SECRET=x"]}}}
        self.calls = []

        def runner(command, **_):
            self.calls.append(command)
            info = self.containers.get(command[-1])
            return subprocess.CompletedProcess(command, 0 if info else 1, json.dumps([info]), "")

        self.component = CoreComposeComponent(docker_cmd=["docker"], runner=runner)

    def context(self, **options):
        path = Path(self.directory.name)
        return ExecutionContext(
            mode="in-place-upgrade", plan_sha256="0" * 64, target={}, revisions={},
            deployment_dir=path, state_dir=path, options=options)

    def test_refused_without_the_explicit_option(self):
        self.assertEqual(self.component.preflight(self.context()).status, "missing_receipt")
        self.assertEqual(self.calls, [])

    def test_identifies_containers_read_only_and_keeps_no_secrets(self):
        result = self.component.preflight(self.context(existing_installation=True, sg_container="db"))
        self.assertTrue(result.ok)
        self.assertNotIn("SECRET", json.dumps(result.to_dict()))
        self.assertEqual({c[1] for c in self.calls}, {"inspect"})
        self.assertEqual(list(Path(self.directory.name).iterdir()), [])

    def test_a_recreated_or_stopped_container_is_refused(self):
        options = {"existing_installation": True, "sg_container": "db"}
        reviewed = self.component.preflight(self.context(**options)).evidence
        self.assertTrue(self.component.verify(self.context(reviewed_preflight=reviewed, **options)).ok)
        self.containers["db"]["Id"] = "b"
        self.assertEqual(self.component.verify(self.context(reviewed_preflight=reviewed, **options)).status,
                         "installation_changed")
        self.containers["db"]["State"]["Running"] = False
        self.assertEqual(self.component.preflight(self.context(**options)).status, "container_not_running")

    def test_needs_the_database_container_named(self):
        self.assertEqual(self.component.preflight(self.context(existing_installation=True)).status,
                         "missing_container")


if __name__ == "__main__":
    unittest.main()
