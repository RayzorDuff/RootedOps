#!/usr/bin/env python3
"""Recovery-side artifact ownership, disk accounting, and guarded cleanup.

Implements the recovery artifact lifecycle contract (RootedOps #175, #210, #212,
#216, #299) without duplicating AI worker workspace management owned by
``scripts/ai_workspace_cleanup.py``.

Default operation is strictly read-only. Completion, issue closure, PR merge,
and archival trigger eligibility evaluation only; they are never sufficient
authorization for deletion. Execution requires a hashed plan, explicit operator
approval, an exclusive lock, preserved compact evidence, and immediate live
revalidation before any removal.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_REGISTRY = Path.home() / ".config/rootedops/recovery-artifact-registry.json"

ARTIFACT_KINDS = frozenset({
    "qemu_disk",
    "recovery_dir",
    "docker_project",
    "docker_image",
    "docker_volume",
    "test_database",
    "image_cache",
    "install_artifact",
    "failure_diagnostic",
    "backup_staging",
    "acceptance_evidence",
})

ARTIFACT_STATES = frozenset({
    "active",
    "interrupted",
    "failed",
    "held",
    "completed",
    "archived",
    "cleaned",
})

HOLD_MARKERS = (
    ".rootedops-hold",
    "C5-CATALOG-ACCEPTANCE-IN-USE.txt",
)

INTERRUPTED_MARKERS = (
    "RESTORE_STARTED",
    "startup-failure.json",
)

PROTECTED_EXACT_PATHS = frozenset({
    "/",
    "/home",
    "/root",
    "/etc",
    "/var",
    "/var/lib",
    "/var/lib/docker",
    "/usr",
    "/opt",
    "/srv",
    "/home/dankmushrooms",
    "/home/dankmushrooms/RootedOps",
})

AI_WORKSPACE_PREFIXES = (
    ".omnigent",
    "omnigent-workspaces",
    "omnigent-recovery",
)

LEGACY_DISCOVERY_PATTERNS = (
    re.compile(r"^test3-clean-guests$"),
    re.compile(r"^test3-backups$"),
    re.compile(r"^backups$"),
    re.compile(r"^test3-orchestration-"),
    re.compile(r"^test3-evidence-"),
    re.compile(r"^test3-woo-browser-e2e$"),
    re.compile(r"^test3-relay-"),
    re.compile(r"^test3-tools$"),
    re.compile(r"^mailflow-dev$"),
    re.compile(r"^commerce-(release|phase5|upgrade|mp|woo|payroll|routine|final)"),
)

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class LifecycleError(RuntimeError):
    """Raised when ownership, safety, policy, or approval checks fail closed."""


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_json(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def private_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + ".new")
    if tmp.exists():
        tmp.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(payload, stream, indent=2, sort_keys=True)
        stream.write("\n")
    tmp.replace(path)


@contextlib.contextmanager
def exclusive_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a+", encoding="utf-8") as stream:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LifecycleError(f"Another cleanup or registry operation holds lock: {lock_path}") from exc
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def disk_usage_stats(path: Path) -> dict[str, int | bool]:
    """Return both allocated bytes (st_blocks * 512) and apparent bytes (st_size).

    Hardlinks are deduplicated by (st_dev, st_ino). Symlinks are never followed.
    """
    if not path.exists() and not path.is_symlink():
        return {"exists": False, "allocated_bytes": 0, "apparent_bytes": 0, "files": 0}
    seen: set[tuple[int, int]] = set()
    allocated = 0
    apparent = 0
    files = 0

    def account(target: Path) -> None:
        nonlocal allocated, apparent, files
        try:
            st = target.lstat()
        except OSError:
            return
        key = (st.st_dev, st.st_ino)
        if key in seen:
            return
        seen.add(key)
        allocated += int(getattr(st, "st_blocks", 0)) * 512
        apparent += int(st.st_size)
        if stat.S_ISREG(st.st_mode):
            files += 1

    account(path)
    if path.is_dir() and not path.is_symlink():
        for root, dirs, filenames in os.walk(path, followlinks=False):
            root_path = Path(root)
            for name in dirs:
                account(root_path / name)
            for name in filenames:
                account(root_path / name)
    return {
        "exists": True,
        "allocated_bytes": allocated,
        "apparent_bytes": apparent,
        "files": files,
    }


def read_system_mounts(mounts_file: Path = Path("/proc/mounts")) -> list[str]:
    if not mounts_file.is_file():
        return []
    mounts = []
    for line in mounts_file.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            mounts.append(parts[1].replace("\\040", " "))
    return mounts


def path_has_active_mount(target: Path, mounts: list[str]) -> list[str]:
    resolved = str(target.resolve(strict=False))
    hits = []
    for mountpoint in mounts:
        if mountpoint == "/":
            continue
        if resolved == mountpoint or mountpoint.startswith(resolved.rstrip("/") + "/"):
            hits.append(mountpoint)
    return sorted(set(hits))


def find_active_processes(target: Path, proc_root: Path = Path("/proc")) -> list[int]:
    """Best-effort detection of processes whose cwd or open fds live under target."""
    resolved = str(target.resolve(strict=False))
    prefix = resolved.rstrip("/") + "/"
    pids: set[int] = set()
    if not proc_root.is_dir():
        return []
    my_pid = os.getpid()
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == my_pid:
            continue
        candidates = [entry / "cwd"]
        fd_dir = entry / "fd"
        try:
            if fd_dir.is_dir():
                candidates.extend(fd_dir.iterdir())
        except OSError:
            pass
        for link in candidates:
            try:
                dest = os.readlink(link)
            except OSError:
                continue
            if dest == resolved or dest.startswith(prefix):
                pids.add(pid)
                break
    return sorted(pids)


def is_protected_path(target: Path) -> bool:
    raw = str(target)
    resolved = str(target.resolve(strict=False))
    if raw in PROTECTED_EXACT_PATHS or resolved in PROTECTED_EXACT_PATHS:
        return True
    if target.name in AI_WORKSPACE_PREFIXES:
        return True
    if any(part in AI_WORKSPACE_PREFIXES for part in target.parts):
        return True
    if resolved.startswith("/home/dankmushrooms/RootedOps"):
        return True
    return False


def detect_markers(target: Path, marker_names: tuple[str, ...]) -> list[str]:
    found = []
    if not target.exists() or target.is_symlink():
        return found
    for marker in marker_names:
        if target.is_dir() and (target / marker).exists():
            found.append(str(target / marker))
        if target.parent.is_dir() and (target.parent / marker).exists():
            # Sibling in-use marker only blocks targets sharing the marker prefix
            # or explicit directory hold files.
            if marker == ".rootedops-hold":
                found.append(str(target.parent / marker))
    return sorted(set(found))


def load_registry(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": SCHEMA_VERSION, "resources": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != SCHEMA_VERSION or not isinstance(data.get("resources"), list):
        raise LifecycleError(f"Unsupported recovery artifact registry format: {path}")
    return data


def validate_record(record: dict[str, Any]) -> None:
    for field in ("resource_id", "owner_run_id"):
        val = record.get(field, "")
        if not isinstance(val, str) or not SAFE_ID_RE.fullmatch(val):
            raise LifecycleError(f"Invalid {field}: {val!r}")
    if record.get("kind") not in ARTIFACT_KINDS:
        raise LifecycleError(f"Unsupported artifact kind: {record.get('kind')!r}")
    if record.get("state") not in ARTIFACT_STATES:
        raise LifecycleError(f"Unsupported artifact state: {record.get('state')!r}")
    paths = record.get("paths")
    if not isinstance(paths, list) or not paths or any(not isinstance(p, str) or not p.startswith("/") for p in paths):
        raise LifecycleError("Artifact paths must be a nonempty list of absolute paths")


def evaluate_resource(
    record: dict[str, Any],
    *,
    mounts: list[str] | None = None,
    process_checker=find_active_processes,
) -> dict[str, Any]:
    validate_record(record)
    active_mounts = mounts if mounts is not None else read_system_mounts()
    path_reports = []
    total_alloc = 0
    total_apparent = 0
    total_files = 0
    any_exists = False
    reasons: list[str] = []

    if record.get("state") == "cleaned":
        disposition = "already_cleaned"
    else:
        disposition = None

    for raw_path in record["paths"]:
        p = Path(raw_path)
        stats = disk_usage_stats(p)
        any_exists = any_exists or bool(stats["exists"])
        total_alloc += int(stats["allocated_bytes"])
        total_apparent += int(stats["apparent_bytes"])
        total_files += int(stats["files"])
        mount_hits = path_has_active_mount(p, active_mounts)
        proc_hits = process_checker(p) if stats["exists"] else []
        hold_hits = detect_markers(p, HOLD_MARKERS)
        interrupted_hits = detect_markers(p, INTERRUPTED_MARKERS)
        protected = is_protected_path(p)
        if protected:
            reasons.append(f"protected_path:{raw_path}")
        if mount_hits:
            reasons.append(f"active_mount:{mount_hits[0]}")
        if proc_hits:
            reasons.append(f"active_process:{proc_hits[0]}")
        if hold_hits:
            reasons.append(f"hold_marker:{hold_hits[0]}")
        if interrupted_hits:
            reasons.append(f"interrupted_marker:{interrupted_hits[0]}")
        path_reports.append({
            "path": raw_path,
            **stats,
            "protected": protected,
            "active_mounts": mount_hits,
            "active_pids": proc_hits,
            "hold_markers": hold_hits,
            "interrupted_markers": interrupted_hits,
        })

    evidence_paths = list(record.get("evidence_paths") or [])
    missing_evidence = [ep for ep in evidence_paths if not Path(ep).is_file()]

    state = record["state"]
    if disposition is None:
        if any(r.startswith(("protected_path:", "active_mount:", "active_process:")) for r in reasons):
            disposition = "retain_active"
        elif record.get("is_shared"):
            disposition = "retain_shared"
            reasons.append("shared_resource")
        elif record.get("is_rollback_point"):
            disposition = "retain_rollback"
            reasons.append("rollback_point")
        elif state == "held" or any(r.startswith("hold_marker:") for r in reasons):
            disposition = "retain_held"
            if state == "held":
                reasons.append("explicit_hold")
        elif state == "active":
            disposition = "retain_active"
            reasons.append("state_active")
        elif state == "interrupted" or any(r.startswith("interrupted_marker:") for r in reasons):
            disposition = "retain_interrupted"
            if state == "interrupted":
                reasons.append("state_interrupted")
        elif state == "failed":
            disposition = "retain_failed"
            reasons.append("state_failed")
        elif record["kind"] == "acceptance_evidence":
            disposition = "retain_evidence"
            reasons.append("compact_evidence_retained")
        elif not record.get("published", False) or not record.get("accepted", False):
            disposition = "retain_unpublished"
            if not record.get("published", False):
                reasons.append("not_published")
            if not record.get("accepted", False):
                reasons.append("not_accepted")
        elif missing_evidence:
            disposition = "retain_evidence_missing"
            reasons.extend(f"missing_evidence:{ep}" for ep in missing_evidence)
        else:
            disposition = "eligible_for_cleanup"

    return {
        "resource_id": record["resource_id"],
        "owner_run_id": record["owner_run_id"],
        "session_id": record.get("session_id"),
        "kind": record["kind"],
        "state": state,
        "disposition": disposition,
        "reasons": sorted(set(reasons)),
        "exists": any_exists,
        "allocated_bytes": total_alloc,
        "apparent_bytes": total_apparent,
        "files": total_files,
        "evidence_paths": evidence_paths,
        "paths": path_reports,
    }


def discover_legacy_artifacts(scan_root: Path, registered_paths: set[str], mounts: list[str]) -> list[dict[str, Any]]:
    """Read-only discovery of unowned legacy recovery artifacts under scan_root."""
    discovered = []
    if not scan_root.is_dir():
        return discovered
    for entry in sorted(scan_root.iterdir(), key=lambda p: p.name):
        if entry.name in AI_WORKSPACE_PREFIXES:
            continue
        if not any(pat.search(entry.name) for pat in LEGACY_DISCOVERY_PATTERNS):
            continue
        resolved = str(entry.resolve(strict=False))
        if resolved in registered_paths or str(entry) in registered_paths:
            continue
        stats = disk_usage_stats(entry)
        discovered.append({
            "path": str(entry),
            "name": entry.name,
            "disposition": "retain_unowned_review",
            "reasons": ["unowned_legacy_artifact_requires_registration_and_review"],
            "active_mounts": path_has_active_mount(entry, mounts),
            **stats,
        })
    return discovered


def build_inventory(
    registry_path: Path,
    *,
    scan_root: Path | None = None,
    mounts: list[str] | None = None,
    process_checker=find_active_processes,
) -> dict[str, Any]:
    reg = load_registry(registry_path)
    active_mounts = mounts if mounts is not None else read_system_mounts()
    evaluated = [
        evaluate_resource(rec, mounts=active_mounts, process_checker=process_checker)
        for rec in reg["resources"]
    ]
    registered_paths = {
        str(Path(p).resolve(strict=False))
        for rec in reg["resources"]
        for p in rec.get("paths", [])
    }
    legacy = discover_legacy_artifacts(scan_root, registered_paths, active_mounts) if scan_root else []
    summary_by_disposition: dict[str, dict[str, int]] = {}
    for item in [*evaluated, *legacy]:
        bucket = summary_by_disposition.setdefault(
            item["disposition"], {"count": 0, "allocated_bytes": 0, "apparent_bytes": 0}
        )
        bucket["count"] += 1
        bucket["allocated_bytes"] += int(item["allocated_bytes"])
        bucket["apparent_bytes"] += int(item["apparent_bytes"])
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": utc_now(),
        "registry": str(registry_path),
        "read_only": True,
        "summary_by_disposition": summary_by_disposition,
        "resources": evaluated,
        "legacy_unowned": legacy,
    }


def create_plan(
    registry_path: Path,
    *,
    resource_ids: list[str] | None = None,
    mounts: list[str] | None = None,
    process_checker=find_active_processes,
) -> dict[str, Any]:
    inventory = build_inventory(registry_path, mounts=mounts, process_checker=process_checker)
    selected_ids = set(resource_ids) if resource_ids else None
    items = []
    skipped = []
    for item in inventory["resources"]:
        if selected_ids is not None and item["resource_id"] not in selected_ids:
            continue
        if item["disposition"] == "eligible_for_cleanup":
            items.append({
                "resource_id": item["resource_id"],
                "owner_run_id": item["owner_run_id"],
                "kind": item["kind"],
                "paths": [p["path"] for p in item["paths"]],
                "evidence_paths": item["evidence_paths"],
                "allocated_bytes": item["allocated_bytes"],
                "apparent_bytes": item["apparent_bytes"],
            })
        else:
            skipped.append({
                "resource_id": item["resource_id"],
                "disposition": item["disposition"],
                "reasons": item["reasons"],
            })
    if selected_ids is not None:
        known = {r["resource_id"] for r in inventory["resources"]}
        unknown = sorted(selected_ids - known)
        if unknown:
            raise LifecycleError("Unknown resource IDs requested: " + ", ".join(unknown))
    body = {
        "schema_version": SCHEMA_VERSION,
        "registry": str(registry_path.resolve(strict=False)),
        "items": items,
        "total_reclaimable_allocated_bytes": sum(i["allocated_bytes"] for i in items),
        "total_reclaimable_apparent_bytes": sum(i["apparent_bytes"] for i in items),
    }
    return {
        **body,
        "generated_at": utc_now(),
        "plan_sha256": sha256_json(body),
        "skipped": skipped,
        "authorization_note": (
            "Completion, issue closure, PR merge, and archival trigger eligibility evaluation only. "
            "Deletion requires explicit operator approval of plan_sha256 and live revalidation."
        ),
    }


def _preserve_evidence(evidence_paths: list[str], archive_dir: Path, resource_id: str) -> list[dict[str, str]]:
    preserved = []
    if not evidence_paths:
        return preserved
    dest_dir = archive_dir / resource_id
    dest_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    for raw in evidence_paths:
        src = Path(raw)
        if not src.is_file() or src.is_symlink():
            raise LifecycleError(f"Evidence file missing or unsafe before deletion: {raw}")
        src_hash = sha256_file(src)
        dest = dest_dir / src.name
        shutil.copy2(src, dest)
        dest.chmod(0o600)
        if sha256_file(dest) != src_hash:
            raise LifecycleError(f"Preserved evidence checksum mismatch for {raw}")
        preserved.append({"source": raw, "preserved_path": str(dest), "sha256": src_hash})
    return preserved


def execute_plan(
    registry_path: Path,
    plan_path: Path,
    *,
    approve_plan_sha256: str,
    confirm_delete: bool,
    evidence_archive: Path | None = None,
    receipt_path: Path | None = None,
    mounts: list[str] | None = None,
    process_checker=find_active_processes,
) -> dict[str, Any]:
    if not confirm_delete:
        raise LifecycleError("Deletion refused: --confirm-delete is required after reviewing the plan")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    body = {
        "schema_version": plan["schema_version"],
        "registry": plan["registry"],
        "items": plan["items"],
        "total_reclaimable_allocated_bytes": plan["total_reclaimable_allocated_bytes"],
        "total_reclaimable_apparent_bytes": plan["total_reclaimable_apparent_bytes"],
    }
    actual_sha = sha256_json(body)
    if actual_sha != plan.get("plan_sha256") or actual_sha != approve_plan_sha256:
        raise LifecycleError("Plan SHA-256 mismatch; regenerate and re-approve the cleanup plan")
    if Path(plan["registry"]).resolve(strict=False) != registry_path.resolve(strict=False):
        raise LifecycleError("Plan registry path does not match target registry")

    lock_path = registry_path.with_suffix(".lock")
    results = []
    with exclusive_lock(lock_path):
        reg = load_registry(registry_path)
        by_id = {rec["resource_id"]: rec for rec in reg["resources"]}
        for item in plan["items"]:
            rid = item["resource_id"]
            rec = by_id.get(rid)
            if rec is None:
                raise LifecycleError(f"Resource disappeared from registry before execution: {rid}")
            if rec.get("state") == "cleaned":
                results.append({"resource_id": rid, "status": "already_cleaned", "removed": [], "preserved_evidence": []})
                continue
            live = evaluate_resource(rec, mounts=mounts, process_checker=process_checker)
            if live["disposition"] != "eligible_for_cleanup":
                raise LifecycleError(
                    f"Live revalidation refused deletion for {rid}: {live['disposition']} ({', '.join(live['reasons'])})"
                )
            preserved = []
            if rec.get("evidence_paths"):
                if evidence_archive is None:
                    raise LifecycleError(f"Resource {rid} requires --evidence-archive to preserve compact evidence before deletion")
                preserved = _preserve_evidence(rec["evidence_paths"], evidence_archive, rid)
            removed = []
            for raw_path in item["paths"]:
                p = Path(raw_path)
                if is_protected_path(p):
                    raise LifecycleError(f"Refusing protected path during execution: {raw_path}")
                if not p.exists() and not p.is_symlink():
                    removed.append({"path": raw_path, "status": "already_absent"})
                    continue
                if p.is_symlink() or p.is_file():
                    p.unlink()
                else:
                    shutil.rmtree(p)
                removed.append({"path": raw_path, "status": "removed"})
            rec["state"] = "cleaned"
            rec["cleaned_at"] = utc_now()
            rec["cleanup_plan_sha256"] = actual_sha
            results.append({
                "resource_id": rid,
                "status": "cleaned",
                "removed": removed,
                "preserved_evidence": preserved,
            })
        private_write_json(registry_path, reg)

    receipt = {
        "schema_version": SCHEMA_VERSION,
        "executed_at": utc_now(),
        "plan_sha256": actual_sha,
        "registry": str(registry_path.resolve(strict=False)),
        "results": results,
    }
    if receipt_path is not None:
        private_write_json(receipt_path, receipt)
    return receipt


def register_resource(registry_path: Path, record: dict[str, Any]) -> dict[str, Any]:
    validate_record(record)
    lock_path = registry_path.with_suffix(".lock")
    with exclusive_lock(lock_path):
        reg = load_registry(registry_path)
        existing = [r for r in reg["resources"] if r["resource_id"] != record["resource_id"]]
        entry = dict(record)
        entry.setdefault("registered_at", utc_now())
        existing.append(entry)
        reg["resources"] = existing
        private_write_json(registry_path, reg)
    return entry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    sub = parser.add_subparsers(dest="action", required=True)

    p_reg = sub.add_parser("register", help="Register or update a recovery artifact ownership record")
    p_reg.add_argument("--resource-id", required=True)
    p_reg.add_argument("--owner-run-id", required=True)
    p_reg.add_argument("--session-id", default=None)
    p_reg.add_argument("--kind", required=True, choices=sorted(ARTIFACT_KINDS))
    p_reg.add_argument("--state", required=True, choices=sorted(ARTIFACT_STATES))
    p_reg.add_argument("--path", action="append", required=True, dest="paths")
    p_reg.add_argument("--evidence-path", action="append", default=[], dest="evidence_paths")
    p_reg.add_argument("--published", action="store_true")
    p_reg.add_argument("--accepted", action="store_true")
    p_reg.add_argument("--rollback-point", action="store_true")
    p_reg.add_argument("--shared", action="store_true")
    p_reg.add_argument("--notes", default="")

    p_inv = sub.add_parser("inventory", help="Read-only inventory with allocated vs apparent sizes")
    p_inv.add_argument("--scan-root", type=Path, default=None)

    p_plan = sub.add_parser("plan", help="Generate a dry-run cleanup plan and approval SHA-256")
    p_plan.add_argument("--resource-id", action="append", default=None, dest="resource_ids")
    p_plan.add_argument("--output", type=Path, default=None)

    p_exec = sub.add_parser("execute", help="Execute an operator-approved cleanup plan after live revalidation")
    p_exec.add_argument("--plan", type=Path, required=True)
    p_exec.add_argument("--approve-plan-sha256", required=True)
    p_exec.add_argument("--confirm-delete", action="store_true")
    p_exec.add_argument("--evidence-archive", type=Path, default=None)
    p_exec.add_argument("--receipt", type=Path, default=None)

    args = parser.parse_args(argv)
    try:
        if args.action == "register":
            entry = register_resource(args.registry, {
                "resource_id": args.resource_id,
                "owner_run_id": args.owner_run_id,
                "session_id": args.session_id,
                "kind": args.kind,
                "state": args.state,
                "paths": [str(Path(p).resolve(strict=False)) for p in args.paths],
                "evidence_paths": [str(Path(p).resolve(strict=False)) for p in args.evidence_paths],
                "published": args.published,
                "accepted": args.accepted,
                "is_rollback_point": args.rollback_point,
                "is_shared": args.shared,
                "notes": args.notes,
            })
            print(json.dumps(entry, indent=2, sort_keys=True))
        elif args.action == "inventory":
            report = build_inventory(args.registry, scan_root=args.scan_root)
            print(json.dumps(report, indent=2, sort_keys=True))
        elif args.action == "plan":
            plan = create_plan(args.registry, resource_ids=args.resource_ids)
            if args.output is not None:
                private_write_json(args.output, plan)
            print(json.dumps(plan, indent=2, sort_keys=True))
        elif args.action == "execute":
            receipt = execute_plan(
                args.registry,
                args.plan,
                approve_plan_sha256=args.approve_plan_sha256,
                confirm_delete=args.confirm_delete,
                evidence_archive=args.evidence_archive,
                receipt_path=args.receipt,
            )
            print(json.dumps(receipt, indent=2, sort_keys=True))
    except LifecycleError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
