"""Deterministic tests for recovery artifact ownership, sizing, and guarded cleanup."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import recovery_artifact_cleanup as cleanup

CLEAN_PROCS = lambda _p: ([], [])


class RecoveryArtifactCleanupTests(unittest.TestCase):
    def test_sparse_file_reports_allocated_and_apparent_sizes_separately(self):
        with tempfile.TemporaryDirectory() as d:
            sparse = Path(d) / "guest.qcow2"
            with sparse.open("wb") as stream:
                stream.truncate(16 * 1024 * 1024)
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
            managed = root / "managed"
            managed.mkdir()
            reg = root / "registry.json"
            cleanup.register_managed_root(reg, managed)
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
                target = managed / rid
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
            inv = cleanup.build_inventory(reg, mounts=[], process_checker=CLEAN_PROCS)
            by_id = {r["resource_id"]: r for r in inv["resources"]}
            for rid, _, _, _, _, _, expected in cases:
                self.assertEqual(by_id[rid]["disposition"], expected, rid)

            (managed / "res-eligible" / "RESTORE_STARTED").write_text("partial\n")
            inv2 = cleanup.build_inventory(reg, mounts=[], process_checker=CLEAN_PROCS)
            self.assertEqual(
                {r["resource_id"]: r for r in inv2["resources"]}["res-eligible"]["disposition"],
                "retain_interrupted",
            )

    def test_stale_plan_after_reregistration_never_deletes_old_held_path(self):
        """Regression for PR #306 review Blocker 2: re-register same ID to new path + hold old path."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            managed = root / "managed"
            managed.mkdir()
            reg = root / "registry.json"
            cleanup.register_managed_root(reg, managed)
            old_dir = managed / "old-run"
            new_dir = managed / "new-run"
            old_dir.mkdir()
            new_dir.mkdir()
            (old_dir / "disk.qcow2").write_bytes(b"old-data")
            (new_dir / "disk.qcow2").write_bytes(b"new-data")

            cleanup.register_resource(reg, {
                "resource_id": "shared-id",
                "owner_run_id": "run-1",
                "kind": "qemu_disk",
                "state": "completed",
                "paths": [str(old_dir)],
                "published": True,
                "accepted": True,
            })
            plan = cleanup.create_plan(reg, mounts=[], process_checker=CLEAN_PROCS)
            plan_file = root / "stale-plan.json"
            cleanup.private_write_json(plan_file, plan)

            # Mutate registry to point same ID at new_dir and put hold marker on old_dir.
            cleanup.register_resource(reg, {
                "resource_id": "shared-id",
                "owner_run_id": "run-1",
                "kind": "qemu_disk",
                "state": "completed",
                "paths": [str(new_dir)],
                "published": True,
                "accepted": True,
            })
            (old_dir / ".rootedops-hold").write_text("do not delete\n")

            with self.assertRaisesRegex(cleanup.LifecycleError, "Stale cleanup plan"):
                cleanup.execute_plan(
                    reg, plan_file,
                    approve_plan_sha256=plan["plan_sha256"],
                    confirm_delete=True,
                    mounts=[], process_checker=CLEAN_PROCS,
                )
            self.assertTrue((old_dir / "disk.qcow2").is_file())
            self.assertTrue((new_dir / "disk.qcow2").is_file())

    def test_parent_child_path_overlap_blocks_deletion(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            managed = root / "managed"
            managed.mkdir()
            reg = root / "registry.json"
            cleanup.register_managed_root(reg, managed)
            parent = managed / "run-parent"
            child = parent / "rollback-child"
            child.mkdir(parents=True)
            cleanup.register_resource(reg, {
                "resource_id": "parent-res",
                "owner_run_id": "run-1",
                "kind": "recovery_dir",
                "state": "completed",
                "paths": [str(parent)],
                "published": True,
                "accepted": True,
            })
            cleanup.register_resource(reg, {
                "resource_id": "child-res",
                "owner_run_id": "run-2",
                "kind": "recovery_dir",
                "state": "completed",
                "paths": [str(child)],
                "published": True,
                "accepted": True,
                "is_rollback_point": True,
            })
            inv = cleanup.build_inventory(reg, mounts=[], process_checker=CLEAN_PROCS)
            by_id = {r["resource_id"]: r for r in inv["resources"]}
            self.assertEqual(by_id["parent-res"]["disposition"], "retain_shared")
            self.assertEqual(by_id["child-res"]["disposition"], "retain_shared")

    def test_symlink_swap_after_plan_and_unmanaged_roots_fail_closed(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            managed = root / "managed"
            outside = root / "outside-precious"
            managed.mkdir()
            outside.mkdir()
            (outside / "keep.txt").write_text("precious\n")
            reg = root / "registry.json"

            # Unmanaged path without registered root is refused.
            target = managed / "run-target"
            target.mkdir()
            cleanup.register_resource(reg, {
                "resource_id": "run-x",
                "owner_run_id": "run-x",
                "kind": "recovery_dir",
                "state": "completed",
                "paths": [str(target)],
                "published": True,
                "accepted": True,
            })
            with self.assertRaisesRegex(cleanup.LifecycleError, "managed root"):
                cleanup.create_plan(reg, mounts=[], process_checker=CLEAN_PROCS)

            cleanup.register_managed_root(reg, managed)
            plan = cleanup.create_plan(reg, mounts=[], process_checker=CLEAN_PROCS)
            plan_file = root / "plan.json"
            cleanup.private_write_json(plan_file, plan)

            # Swap directory for symlink pointing outside managed root.
            target.rmdir()
            target.symlink_to(outside)
            with self.assertRaisesRegex(cleanup.LifecycleError, "Live revalidation refused"):
                cleanup.execute_plan(
                    reg, plan_file,
                    approve_plan_sha256=plan["plan_sha256"],
                    confirm_delete=True,
                    mounts=[], process_checker=CLEAN_PROCS,
                )
            self.assertTrue((outside / "keep.txt").is_file())

    def test_mount_active_process_and_inaccessible_state_fail_closed(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            managed = root / "managed"
            managed.mkdir()
            reg = root / "registry.json"
            cleanup.register_managed_root(reg, managed)
            target = managed / "guest-dir"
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
            mounted = cleanup.build_inventory(reg, mounts=[str(target)], process_checker=CLEAN_PROCS)
            self.assertEqual(mounted["resources"][0]["disposition"], "retain_active")
            busy = cleanup.build_inventory(reg, mounts=[], process_checker=lambda _: ([4242], []))
            self.assertEqual(busy["resources"][0]["disposition"], "retain_active")
            denied = cleanup.build_inventory(reg, mounts=[], process_checker=lambda _: ([], ["proc_permission_denied:pid=1"]))
            self.assertEqual(denied["resources"][0]["disposition"], "retain_active")
            with self.assertRaisesRegex(cleanup.LifecycleError, "Cannot read mount table"):
                cleanup.read_system_mounts(root / "missing-mounts")

    def test_evidence_basename_collision_preserved_without_overwrite_and_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            managed = root / "managed"
            managed.mkdir()
            reg = root / "registry.json"
            cleanup.register_managed_root(reg, managed)
            disposable = managed / "old-recovery-run"
            (disposable / "sub1").mkdir(parents=True)
            (disposable / "sub2").mkdir(parents=True)
            ev1 = disposable / "sub1/receipt.json"
            ev2 = disposable / "sub2/receipt.json"
            ev1.write_text('{"stage":1}\n')
            ev2.write_text('{"stage":2}\n')

            cleanup.register_resource(reg, {
                "resource_id": "run-dec03-disk",
                "owner_run_id": "run-dec03",
                "kind": "qemu_disk",
                "state": "archived",
                "paths": [str(disposable)],
                "evidence_paths": [str(ev1), str(ev2)],
                "published": True,
                "accepted": True,
            })
            plan = cleanup.create_plan(reg, mounts=[], process_checker=CLEAN_PROCS)
            self.assertEqual(len(plan["items"]), 1)
            plan_file = root / "plan.json"
            cleanup.private_write_json(plan_file, plan)

            receipt_file = root / "receipt.json"
            receipt = cleanup.execute_plan(
                reg, plan_file,
                approve_plan_sha256=plan["plan_sha256"],
                confirm_delete=True,
                evidence_archive=root / "evidence",
                receipt_path=receipt_file,
                mounts=[], process_checker=CLEAN_PROCS,
            )
            self.assertFalse(disposable.exists())
            preserved = receipt["results"][0]["preserved_evidence"]
            self.assertEqual(len(preserved), 2)
            self.assertNotEqual(preserved[0]["preserved_path"], preserved[1]["preserved_path"])
            self.assertEqual(Path(preserved[0]["preserved_path"]).read_text(), '{"stage":1}\n')
            self.assertEqual(Path(preserved[1]["preserved_path"]).read_text(), '{"stage":2}\n')
            self.assertEqual(receipt_file.stat().st_mode & 0o777, 0o600)

            second = cleanup.execute_plan(
                reg, plan_file,
                approve_plan_sha256=plan["plan_sha256"],
                confirm_delete=True,
                evidence_archive=root / "evidence",
                mounts=[], process_checker=CLEAN_PROCS,
            )
            self.assertEqual(second["results"][0]["status"], "already_cleaned")

    def test_legacy_discovery_skips_ai_workspaces_and_marks_unowned_for_review(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "test3-clean-guests").mkdir()
            (root / "test3-clean-guests/disk.qcow2").write_bytes(b"legacy")
            (root / "omnigent-workspaces").mkdir()
            (root / ".omnigent").mkdir()
            inv = cleanup.build_inventory(root / "registry.json", scan_root=root, mounts=[], process_checker=CLEAN_PROCS)
            names = [item["name"] for item in inv["legacy_unowned"]]
            self.assertEqual(names, ["test3-clean-guests"])
            self.assertEqual(inv["legacy_unowned"][0]["disposition"], "retain_unowned_review")


if __name__ == "__main__":
    unittest.main()
