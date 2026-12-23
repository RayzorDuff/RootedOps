#!/usr/bin/env python3
"""Recovery-side artifact ownership, disk accounting, and guarded cleanup.

Implements the recovery artifact lifecycle contract (RootedOps #175, #210, #212,
#216, #299) without duplicating AI worker workspace management owned by
``scripts/ai_workspace_cleanup.py``.

Default operation is strictly read-only. Completion, issue closure, PR merge,
and archival trigger eligibility evaluation only; they are never sufficient
authorization for deletion. Execution requires:
- an approved managed root covering every target path,
- a hashed plan bound to exact immutable registry records, paths, owners,
  and evidence sets,
- explicit operator approval of ``plan_sha256`` plus ``--confirm-delete``,
- an exclusive lock, preserved collision-safe compact evidence, and
- immediate fail-closed live revalidation (mounts, processes, markers,
  parent/child overlaps, and symlink safety) before any removal.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import errno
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


def record_identity_hash(record: dict[str, Any]) -> str:
    """Immutable identity hash binding a plan to the exact registry record."""
    return sha256_json({
        "resource_id": record["resource_id"],
        "owner_run_id": record["owner_run_id"],
        "session_id": record.get("session_id"),
        "kind": record["kind"],
        "state": record["state"],
        "paths": list(record["paths"]),
        "evidence_paths": list(record.get("evidence_paths") or []),
        "published": bool(record.get("published", False)),
        "accepted": bool(record.get("accepted", False)),
        "is_rollback_point": bool(record.get("is_rollback_point", False)),
        "is_shared": bool(record.get("is_shared", False)),
    })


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


def disk_usage_stats(path: Path) -> dict[str, int | bool | str]:
    """Return both allocated bytes (st_blocks * 512) and apparent bytes (st_size).

    Hardlinks are deduplicated by (st_dev, st_ino). Symlinks are never followed.
    """
    try:
        root_st = path.lstat()
    except FileNotFoundError:
        return {"exists": False, "entry_type": "absent", "allocated_bytes": 0, "apparent_bytes": 0, "files": 0}
    except OSError as exc:
        raise LifecycleError(f"Cannot inspect path {path}: {exc}") from exc

    if stat.S_ISLNK(root_st.st_mode):
        entry_type = "symlink"
    elif stat.S_ISDIR(root_st.st_mode):
        entry_type = "dir"
    elif stat.S_ISREG(root_st.st_mode):
        entry_type = "file"
    else:
        entry_type = "other"

    seen: set[tuple[int, int]] = set()
    allocated = 0
    apparent = 0
    files = 0

    def account(target: Path) -> None:
        nonlocal allocated, apparent, files
        try:
            st = target.lstat()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise LifecycleError(f"Inaccessible entry under {path}: {target} ({exc})") from exc
        key = (st.st_dev, st.st_ino)
        if key in seen:
            return
        seen.add(key)
        allocated += int(getattr(st, "st_blocks", 0)) * 512
        apparent += int(st.st_size)
        if stat.S_ISREG(st.st_mode):
            files += 1

    account(path)
    if entry_type == "dir":
        def on_walk_error(exc: OSError) -> None:
            raise LifecycleError(f"Inaccessible directory under {path}: {exc}") from exc

        for root, dirs, filenames in os.walk(path, followlinks=False, onerror=on_walk_error):
            root_path = Path(root)
            for name in dirs:
                account(root_path / name)
            for name in filenames:
                account(root_path / name)
    return {
        "exists": True,
        "entry_type": entry_type,
        "allocated_bytes": allocated,
        "apparent_bytes": apparent,
        "files": files,
    }


def read_system_mounts(mounts_file: Path = Path("/proc/mounts")) -> list[str]:
    """Read active mounts; fail closed if the mount table cannot be inspected."""
    try:
        raw = mounts_file.read_text(encoding="utf-8", errors="strict")
    except OSError as exc:
        raise LifecycleError(f"Cannot read mount table {mounts_file}; failing closed: {exc}") from exc
    mounts = []
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            mounts.append(parts[1].replace("\\040", " "))
    if not mounts:
        raise LifecycleError(f"Mount table {mounts_file} returned no entries; failing closed")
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


def find_active_processes(target: Path, proc_root: Path = Path("/proc")) -> tuple[list[int], list[str]]:
    """Detect processes using target; report any inaccessible process checks."""
    resolved = str(target.resolve(strict=False))
    prefix = resolved.rstrip("/") + "/"
    pids: set[int] = set()
    inaccessible: list[str] = []
    if not proc_root.is_dir():
        return [], [f"proc_unreadable:{proc_root}"]
    my_pid = os.getpid()
    try:
        entries = list(proc_root.iterdir())
    except OSError as exc:
        return [], [f"proc_unreadable:{exc}"]
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == my_pid:
            continue
        cwd_link = entry / "cwd"
        try:
            dest = os.readlink(cwd_link)
            if dest == resolved or dest.startswith(prefix):
                pids.add(pid)
                continue
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EPERM):
                inaccessible.append(f"proc_permission_denied:pid={pid}")
                continue
            # ESRCH / ENOENT means the process exited concurrently; not an access failure.
            if exc.errno not in (errno.ENOENT, errno.ESRCH):
                inaccessible.append(f"proc_read_error:pid={pid}")
                continue
        fd_dir = entry / "fd"
        try:
            fd_entries = list(fd_dir.iterdir())
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EPERM):
                inaccessible.append(f"proc_permission_denied:pid={pid}")
            elif exc.errno not in (errno.ENOENT, errno.ESRCH):
                inaccessible.append(f"proc_read_error:pid={pid}")
            continue
        for link in fd_entries:
            try:
                dest = os.readlink(link)
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EPERM):
                    inaccessible.append(f"proc_permission_denied:pid={pid}")
                    break
                continue
            if dest == resolved or dest.startswith(prefix):
                pids.add(pid)
                break
    return sorted(pids), sorted(set(inaccessible))[:5]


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


def has_symlink_component(target: Path, boundary: Path) -> bool:
    """Return True if target or any parent down to boundary is a symlink."""
    cur = target
    boundary_norm = Path(os.path.normpath(str(boundary)))
    while True:
        if cur.is_symlink():
            return True
        if Path(os.path.normpath(str(cur))) == boundary_norm or cur.parent == cur:
            break
        cur = cur.parent
    return False


def within_managed_roots(target: Path, managed_roots: list[str]) -> tuple[bool, str | None]:
    """Verify target lives strictly inside an approved managed root without symlinks."""
    if not managed_roots:
        return False, "no_managed_roots_configured"
    if target.is_symlink():
        return False, "target_is_symlink"
    norm_target = Path(os.path.normpath(str(target)))
    resolved_target = target.resolve(strict=False)
    for raw_root in managed_roots:
        root = Path(raw_root)
        if not root.is_absolute() or root.is_symlink() or is_protected_path(root):
            continue
        resolved_root = root.resolve(strict=False)
        if norm_target == resolved_root or resolved_target == resolved_root:
            return False, "target_equals_managed_root"
        if norm_target.is_relative_to(resolved_root) and resolved_target.is_relative_to(resolved_root):
            if has_symlink_component(norm_target, resolved_root):
                return False, "symlink_component_in_path"
            return True, None
    return False, "outside_managed_roots"


def paths_overlap(a: Path, b: Path) -> bool:
    ra = a.resolve(strict=False)
    rb = b.resolve(strict=False)
    return ra == rb or ra.is_relative_to(rb) or rb.is_relative_to(ra)


def find_registry_overlaps(record: dict[str, Any], all_records: list[dict[str, Any]]) -> list[str]:
    overlaps: list[str] = []
    own_paths = [Path(p) for p in record["paths"]]
    # Reject internal parent/child overlap within the same record too.
    for i, pa in enumerate(own_paths):
        for pb in own_paths[i + 1 :]:
            if paths_overlap(pa, pb):
                overlaps.append(f"self_overlap:{pa}")
    for other in all_records:
        if other["resource_id"] == record["resource_id"]:
            continue
        if other.get("state") == "cleaned":
            continue
        for pa in own_paths:
            for raw_pb in other.get("paths", []):
                if paths_overlap(pa, Path(raw_pb)):
                    overlaps.append(f"path_overlap:{other['resource_id']}")
    return sorted(set(overlaps))


def detect_markers(target: Path, marker_names: tuple[str, ...]) -> list[str]:
    found = []
    if not target.exists() or target.is_symlink():
        return found
    for marker in marker_names:
        if target.is_dir() and (target / marker).exists():
            found.append(str(target / marker))
        if target.parent.is_dir() and (target.parent / marker).exists():
            if marker == ".rootedops-hold":
                found.append(str(target.parent / marker))
    return sorted(set(found))


def load_registry(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": SCHEMA_VERSION, "managed_roots": [], "resources": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != SCHEMA_VERSION or not isinstance(data.get("resources"), list):
        raise LifecycleError(f"Unsupported recovery artifact registry format: {path}")
    data.setdefault("managed_roots", [])
    if not isinstance(data["managed_roots"], list):
        raise LifecycleError(f"Invalid managed_roots in registry: {path}")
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
    for raw in paths:
        if ".." in Path(raw).parts:
            raise LifecycleError(f"Parent traversal forbidden in artifact path: {raw}")


def evaluate_resource(
    record: dict[str, Any],
    *,
    all_records: list[dict[str, Any]] | None = None,
    managed_roots: list[str] | None = None,
    mounts: list[str] | None = None,
    process_checker=find_active_processes,
) -> dict[str, Any]:
    validate_record(record)
    active_mounts = mounts if mounts is not None else read_system_mounts()
    roots = list(managed_roots or [])
    path_reports = []
    total_alloc = 0
    total_apparent = 0
    total_files = 0
    any_exists = False
    reasons: list[str] = []

    disposition = "already_cleaned" if record.get("state") == "cleaned" else None

    if all_records is not None:
        reasons.extend(find_registry_overlaps(record, all_records))

    for raw_path in record["paths"]:
        p = Path(raw_path)
        stats = disk_usage_stats(p)
        any_exists = any_exists or bool(stats["exists"])
        total_alloc += int(stats["allocated_bytes"])
        total_apparent += int(stats["apparent_bytes"])
        total_files += int(stats["files"])
        mount_hits = path_has_active_mount(p, active_mounts)
        proc_hits, proc_errors = process_checker(p) if stats["exists"] else ([], [])
        hold_hits = detect_markers(p, HOLD_MARKERS)
        interrupted_hits = detect_markers(p, INTERRUPTED_MARKERS)
        protected = is_protected_path(p)
        in_root, root_reason = within_managed_roots(p, roots)
        if protected:
            reasons.append(f"protected_path:{raw_path}")
        if not in_root and root_reason:
            reasons.append(f"unmanaged_path:{root_reason}:{raw_path}")
        if mount_hits:
            reasons.append(f"active_mount:{mount_hits[0]}")
        if proc_hits:
            reasons.append(f"active_process:{proc_hits[0]}")
        if proc_errors:
            reasons.extend(f"inaccessible_process_state:{err}" for err in proc_errors)
        if hold_hits:
            reasons.append(f"hold_marker:{hold_hits[0]}")
        if interrupted_hits:
            reasons.append(f"interrupted_marker:{interrupted_hits[0]}")
        path_reports.append({
            "path": raw_path,
            **stats,
            "protected": protected,
            "within_managed_root": in_root,
            "active_mounts": mount_hits,
            "active_pids": proc_hits,
            "process_check_errors": proc_errors,
            "hold_markers": hold_hits,
            "interrupted_markers": interrupted_hits,
        })

    evidence_paths = list(record.get("evidence_paths") or [])
    missing_evidence = [ep for ep in evidence_paths if not Path(ep).is_file() or Path(ep).is_symlink()]

    state = record["state"]
    if disposition is None:
        if any(
            r.startswith(("protected_path:", "unmanaged_path:", "active_mount:", "active_process:", "inaccessible_process_state:"))
            for r in reasons
        ):
            disposition = "retain_active"
        elif record.get("is_shared") or any(r.startswith(("path_overlap:", "self_overlap:")) for r in reasons):
            disposition = "retain_shared"
            if record.get("is_shared"):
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
        "record_sha256": record_identity_hash(record),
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
    managed_roots: list[str] | None = None,
    mounts: list[str] | None = None,
    process_checker=find_active_processes,
) -> dict[str, Any]:
    reg = load_registry(registry_path)
    effective_roots = list(managed_roots) if managed_roots is not None else list(reg.get("managed_roots") or [])
    active_mounts = mounts if mounts is not None else read_system_mounts()
    evaluated = [
        evaluate_resource(
            rec,
            all_records=reg["resources"],
            managed_roots=effective_roots,
            mounts=active_mounts,
            process_checker=process_checker,
        )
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
        "managed_roots": effective_roots,
        "read_only": True,
        "summary_by_disposition": summary_by_disposition,
        "resources": evaluated,
        "legacy_unowned": legacy,
    }


def create_plan(
    registry_path: Path,
    *,
    resource_ids: list[str] | None = None,
    managed_roots: list[str] | None = None,
    mounts: list[str] | None = None,
    process_checker=find_active_processes,
) -> dict[str, Any]:
    reg = load_registry(registry_path)
    effective_roots = sorted(set(managed_roots if managed_roots is not None else reg.get("managed_roots") or []))
    if not effective_roots:
        raise LifecycleError("Cannot create cleanup plan without at least one approved managed root")
    inventory = build_inventory(
        registry_path,
        managed_roots=effective_roots,
        mounts=mounts,
        process_checker=process_checker,
    )
    selected_ids = set(resource_ids) if resource_ids else None
    items = []
    skipped = []
    for item in inventory["resources"]:
        if selected_ids is not None and item["resource_id"] not in selected_ids:
            continue
        if item["disposition"] == "eligible_for_cleanup":
            items.append({
                "resource_id": item["resource_id"],
                "record_sha256": item["record_sha256"],
                "owner_run_id": item["owner_run_id"],
                "session_id": item["session_id"],
                "kind": item["kind"],
                "paths": [p["path"] for p in item["paths"]],
                "path_types": {p["path"]: p["entry_type"] for p in item["paths"]},
                "evidence_paths": item["evidence_paths"],
                "evidence_sha256": {ep: sha256_file(Path(ep)) for ep in item["evidence_paths"]},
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
        "registry_sha256": sha256_json(reg),
        "managed_roots": effective_roots,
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


def _preserve_evidence(
    evidence_paths: list[str],
    expected_hashes: dict[str, str],
    archive_dir: Path,
    resource_id: str,
) -> list[dict[str, str]]:
    """Copy compact evidence with collision-safe names and exclusive creation."""
    preserved = []
    if not evidence_paths:
        return preserved
    dest_dir = archive_dir / resource_id
    dest_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    for index, raw in enumerate(evidence_paths):
        src = Path(raw)
        if not src.is_file() or src.is_symlink():
            raise LifecycleError(f"Evidence file missing or unsafe before deletion: {raw}")
        src_hash = sha256_file(src)
        expected = expected_hashes.get(raw)
        if expected is not None and src_hash != expected:
            raise LifecycleError(f"Evidence file changed after plan approval: {raw}")
        path_tag = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
        dest = dest_dir / f"{index:02d}-{path_tag}-{src.name}"
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out_stream, src.open("rb") as in_stream:
            shutil.copyfileobj(in_stream, out_stream, length=1024 * 1024)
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
    required_plan_fields = (
        "schema_version",
        "registry",
        "registry_sha256",
        "managed_roots",
        "items",
        "total_reclaimable_allocated_bytes",
        "total_reclaimable_apparent_bytes",
    )
    if any(field not in plan for field in required_plan_fields):
        raise LifecycleError("Incomplete cleanup plan; regenerate with current recovery_artifact_cleanup.py")
    body = {field: plan[field] for field in required_plan_fields}
    actual_sha = sha256_json(body)
    if actual_sha != plan.get("plan_sha256") or actual_sha != approve_plan_sha256:
        raise LifecycleError("Plan SHA-256 mismatch; regenerate and re-approve the cleanup plan")
    if Path(plan["registry"]).resolve(strict=False) != registry_path.resolve(strict=False):
        raise LifecycleError("Plan registry path does not match target registry")
    plan_roots = list(plan["managed_roots"])
    if not plan_roots:
        raise LifecycleError("Cleanup plan has no approved managed roots")

    lock_path = registry_path.with_suffix(".lock")
    results = []
    with exclusive_lock(lock_path):
        reg = load_registry(registry_path)
        active_roots = sorted(set(reg.get("managed_roots") or []))
        if active_roots != sorted(set(plan_roots)):
            raise LifecycleError("Stale cleanup plan: managed_roots changed since planning")
        by_id = {rec["resource_id"]: rec for rec in reg["resources"]}
        for item in plan["items"]:
            rid = item["resource_id"]
            rec = by_id.get(rid)
            if rec is None:
                raise LifecycleError(f"Resource disappeared from registry before execution: {rid}")
            if rec.get("state") == "cleaned" and rec.get("cleanup_plan_sha256") == actual_sha:
                results.append({"resource_id": rid, "status": "already_cleaned", "removed": [], "preserved_evidence": []})
                continue
            # Fail closed on ANY record drift (path re-registration, owner change, evidence change, state change).
            if (
                record_identity_hash(rec) != item.get("record_sha256")
                or list(rec["paths"]) != list(item["paths"])
                or rec["owner_run_id"] != item["owner_run_id"]
                or list(rec.get("evidence_paths") or []) != list(item.get("evidence_paths") or [])
            ):
                raise LifecycleError(
                    f"Stale cleanup plan: registry record for {rid} changed since plan approval; regenerate plan"
                )
            live = evaluate_resource(
                rec,
                all_records=reg["resources"],
                managed_roots=active_roots,
                mounts=mounts,
                process_checker=process_checker,
            )
            if live["disposition"] != "eligible_for_cleanup":
                raise LifecycleError(
                    f"Live revalidation refused deletion for {rid}: {live['disposition']} ({', '.join(live['reasons'])})"
                )
            # Verify path entry types did not mutate (e.g. dir swapped for symlink) after planning.
            planned_types = item.get("path_types") or {}
            for path_info in live["paths"]:
                raw_path = path_info["path"]
                expected_type = planned_types.get(raw_path)
                if path_info["exists"] and expected_type and path_info["entry_type"] != expected_type:
                    raise LifecycleError(
                        f"Live revalidation refused deletion for {rid}: path type changed for {raw_path} "
                        f"({expected_type} -> {path_info['entry_type']})"
                    )
            preserved = []
            if rec.get("evidence_paths"):
                if evidence_archive is None:
                    raise LifecycleError(f"Resource {rid} requires --evidence-archive to preserve compact evidence before deletion")
                preserved = _preserve_evidence(
                    rec["evidence_paths"],
                    item.get("evidence_sha256") or {},
                    evidence_archive,
                    rid,
                )
            removed = []
            for raw_path in rec["paths"]:
                p = Path(raw_path)
                in_root, root_reason = within_managed_roots(p, active_roots)
                if is_protected_path(p) or not in_root:
                    raise LifecycleError(f"Refusing unauthorized path during execution: {raw_path} ({root_reason})")
                if not p.exists() and not p.is_symlink():
                    removed.append({"path": raw_path, "status": "already_absent"})
                    continue
                if p.is_symlink():
                    raise LifecycleError(f"Refusing symlink deletion during execution: {raw_path}")
                if p.is_file():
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


def register_managed_root(registry_path: Path, root_path: Path) -> list[str]:
    if not root_path.is_absolute() or root_path.is_symlink() or is_protected_path(root_path):
        raise LifecycleError(f"Refusing protected or unsafe managed root: {root_path}")
    resolved = str(root_path.resolve(strict=False))
    lock_path = registry_path.with_suffix(".lock")
    with exclusive_lock(lock_path):
        reg = load_registry(registry_path)
        roots = sorted(set(reg.get("managed_roots") or []) | {resolved})
        reg["managed_roots"] = roots
        private_write_json(registry_path, reg)
    return roots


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

    p_root = sub.add_parser("add-root", help="Register an approved managed recovery artifact root")
    p_root.add_argument("root", type=Path)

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
        if args.action == "add-root":
            roots = register_managed_root(args.registry, args.root)
            print(json.dumps({"managed_roots": roots}, indent=2, sort_keys=True))
        elif args.action == "register":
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
