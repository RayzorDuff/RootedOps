"""Deterministic tests for recovery artifact ownership, sizing, and guarded cleanup."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import recovery_artifact_cleanup as cleanup


class RecoveryArtifactCleanupTests(unittest.TestCase):
    def test_sparse_file_reports_allocated_and_apparent_sizes_separately(self):
        with tempfile.TemporaryDirectory() as d:
            sparse = Path(d) / "guest.qcow2"
            with sparse.open("wb") as stream:
                stream.truncate(16 * 1024 * 1024)  # 16 MiB apparent, 0 allocated blocks
                stream.seek(0)
                stream.write(b"QFI\xfb")
            stats = cleanup.disk_usage_stats(sparse)
            self.assertTrue(stats["exists"])
            self.assertEqual(stats["apparent_bytes"], 16 * 1024 * 1024)
            self.assertLess(stats["allocated_bytes"], stats["apparent_bytes"])
            self.assertEqual(stats["files"], 1)

    def test_retention_protects_active_interrupted_rollback_shared_unpublished_and_held(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            reg = root / "registry.json"
            cases = [
                ("res-active", "active", True, True, False, False, "retain_active"),
                ("res-interrupted", "interrupted", True, True, False, False, "retain_interrupted"),
                ("res-failed", "failed", True, True, False, False, "retain_failed"),
                ("res-held", "held", True, True, False, False, "retain_held"),
                ("res-rollback", "completed", True, True, True, False, "retain_rollback"),
                ("res-shared", "completed", True, True, False, True, "retain_shared"),
                ("res-unpub", "completed", False, True, False, False, "retain_unpublished"),
                ("res-unacc", "completed", True, False, False, False, "retain_unpublished"),
                ("res-eligible", "completed", True, True, False, False, "eligible_for_cleanup"),
            ]
            for rid, state, pub, acc, rb, shared, _ in cases:
                target = root / rid
                target.mkdir()
                (target / "payload.bin").write_bytes(b"synthetic")
                cleanup.register_resource(reg, {
                    "resource_id": rid,
                    "owner_run_id": "run-20261221",
                    "kind": "recovery_dir",
                    "state": state,
                    "paths": [str(target)],
                    "published": pub,
                    "accepted": acc,
                    "is_rollback_point": rb,
                    "is_shared": shared,
                })
            inv = cleanup.build_inventory(reg, mounts=[], process_checker=lambda _: [])
            by_id = {r["resource_id"]: r for r in inv["resources"]}
            for rid, _, _, _, _, _, expected in cases:
                self.assertEqual(by_id[rid]["disposition"], expected, rid)

            # A RESTORE_STARTED marker overrides completed/published state into retain_interrupted.
            (root / "res-eligible" / "RESTORE_STARTED").write_text("partial\n")
            inv2 = cleanup.build_inventory(reg, mounts=[], process_checker=lambda _: [])
            self.assertEqual(
                {r["resource_id"]: r for r in inv2["resources"]}["res-eligible"]["disposition"],
                "retain_interrupted",
            )

    def test_mount_and_active_process_block_cleanup(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            reg = root / "registry.json"
            target = root / "guest-dir"
            target.mkdir()
            cleanup.register_resource(reg, {
                "resource_id": "res-mounted",
                "owner_run_id": "run-1",
                "kind": "qemu_disk",
                "state": "completed",
                "paths": [str(target)],
                "published": True,
                "accepted": True,
            })
            mounted = cleanup.build_inventory(reg, mounts=[str(target)], process_checker=lambda _: [])
            self.assertEqual(mounted["resources"][0]["disposition"], "retain_active")
            busy = cleanup.build_inventory(reg, mounts=[], process_checker=lambda _: [4242])
            self.assertEqual(busy["resources"][0]["disposition"], "retain_active")

    def test_plan_approval_evidence_preservation_live_revalidation_and_idempotency(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            reg = root / "registry.json"
            disposable = root / "old-recovery-run"
            disposable.mkdir()
            (disposable / "disk.qcow2").write_bytes(b"disposable-image")
            evidence = disposable / "acceptance.json"
            evidence.write_text('{"status":"passed"}\n')

            cleanup.register_resource(reg, {
                "resource_id": "run-dec03-disk",
                "owner_run_id": "run-dec03",
                "kind": "qemu_disk",
                "state": "archived",
                "paths": [str(disposable)],
                "evidence_paths": [str(evidence)],
                "published": True,
                "accepted": True,
            })
            plan = cleanup.create_plan(reg, mounts=[], process_checker=lambda _: [])
            self.assertEqual(len(plan["items"]), 1)
            plan_file = root / "plan.json"
            cleanup.private_write_json(plan_file, plan)

            # Refused without --confirm-delete.
            with self.assertRaisesRegex(cleanup.LifecycleError, "confirm-delete"):
                cleanup.execute_plan(reg, plan_file, approve_plan_sha256=plan["plan_sha256"], confirm_delete=False)
            self.assertTrue(disposable.exists())

            # Refused with wrong hash.
            with self.assertRaisesRegex(cleanup.LifecycleError, "SHA-256 mismatch"):
                cleanup.execute_plan(reg, plan_file, approve_plan_sha256="0" * 64, confirm_delete=True)
            self.assertTrue(disposable.exists())

            # Refused if live revalidation detects a new hold marker after plan creation.
            hold = disposable / ".rootedops-hold"
            hold.write_text("operator hold\n")
            with self.assertRaisesRegex(cleanup.LifecycleError, "Live revalidation refused"):
                cleanup.execute_plan(
                    reg, plan_file,
                    approve_plan_sha256=plan["plan_sha256"],
                    confirm_delete=True,
                    evidence_archive=root / "evidence",
                    mounts=[], process_checker=lambda _: [],
                )
            hold.unlink()
            self.assertTrue(disposable.exists())

            # Refused without evidence archive when evidence_paths declared.
            with self.assertRaisesRegex(cleanup.LifecycleError, "evidence-archive"):
                cleanup.execute_plan(
                    reg, plan_file,
                    approve_plan_sha256=plan["plan_sha256"],
                    confirm_delete=True,
                    mounts=[], process_checker=lambda _: [],
                )
            self.assertTrue(disposable.exists())

            # Approved execution preserves evidence first, deletes target, and writes mode-0600 receipt.
            receipt_file = root / "receipt.json"
            receipt = cleanup.execute_plan(
                reg, plan_file,
                approve_plan_sha256=plan["plan_sha256"],
                confirm_delete=True,
                evidence_archive=root / "evidence",
                receipt_path=receipt_file,
                mounts=[], process_checker=lambda _: [],
            )
            self.assertFalse(disposable.exists())
            preserved = root / "evidence/run-dec03-disk/acceptance.json"
            self.assertTrue(preserved.is_file())
            self.assertEqual(preserved.read_text(), '{"status":"passed"}\n')
            self.assertEqual(receipt_file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(receipt["results"][0]["status"], "cleaned")

            # Idempotent re-execution succeeds safely without error.
            second = cleanup.execute_plan(
                reg, plan_file,
                approve_plan_sha256=plan["plan_sha256"],
                confirm_delete=True,
                evidence_archive=root / "evidence",
                mounts=[], process_checker=lambda _: [],
            )
            self.assertEqual(second["results"][0]["status"], "already_cleaned")

    def test_legacy_discovery_skips_ai_workspaces_and_marks_unowned_for_review(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "test3-clean-guests").mkdir()
            (root / "test3-clean-guests/disk.qcow2").write_bytes(b"legacy")
            (root / "omnigent-workspaces").mkdir()
            (root / ".omnigent").mkdir()
            inv = cleanup.build_inventory(root / "registry.json", scan_root=root, mounts=[])
            names = [item["name"] for item in inv["legacy_unowned"]]
            self.assertEqual(names, ["test3-clean-guests"])
            self.assertEqual(inv["legacy_unowned"][0]["disposition"], "retain_unowned_review")


if __name__ == "__main__":
    unittest.main()
