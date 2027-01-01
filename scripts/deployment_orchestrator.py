#!/usr/bin/env python3
"""Shared durable deployment orchestrator for fresh-install, in-place-upgrade, and full-data-recovery.

Extends RootedOps installation and recovery tooling into one 3-step operator
lifecycle without introducing a separate provisioning framework:
  1. ``plan``     — read-only preflight, provenance & revision pinning, sealed plan.
  2. ``apply``    — exclusive target lock, durable per-stage receipts, independent
                    readback, safe repeat no-op, interruption reconciliation, drift
                    refusal, and zero automatic external writer activation.
  3. ``activate`` — explicit, separately reviewed activation with policy SHA-256
                    verification and exclusive stock publication ownership checks.

Plus read-only ``verify`` and safe ``fence`` (rollback/fencing).
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import uuid
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from deployment_component import (  # noqa: E402
    COMPONENT_INTERFACE_VERSION,
    SUPPORTED_MODES,
    ComponentContractError,
    ComponentDescriptor,
    ComponentResult,
    DeploymentComponent,
    ExecutionContext,
    UnavailableRequiredComponent,
    assert_sanitized,
    canonical_digest,
)

PLAN_SCHEMA_VERSION = 1
SHA256_RE = re.compile(r"^[a-fA-F0-9]{64}$")
GIT_SHA_RE = re.compile(r"^[a-fA-F0-9]{40}$")

# Integration credentials whose existing values must be preserved without rotation
# during in-place upgrades. Only keyed SHA-256 fingerprints are ever recorded.
PRESERVED_CREDENTIAL_KEYS = (
    "ERPNEXT_API_KEY",
    "ERPNEXT_API_SECRET",
    "ERP_AUTHORIZATION",
    "MP_SYNC_ERP_AUTHORIZATION",
    "MP_SYNC_WOO_AUTHORIZATION",
    "WOO_CATALOG_CONSUMER_KEY",
    "WOO_CATALOG_CONSUMER_SECRET",
    "WOO_AUTHORIZATION",
    "COMMERCE_CATALOG_REQUESTS_TOKEN",
    "COMMERCE_CATALOG_METADATA_TOKEN",
    "N8N_ENCRYPTION_KEY",
    "APPSMITH_ENCRYPTION_PASSWORD",
    "APPSMITH_ENCRYPTION_SALT",
    "MP_BRIDGE_DB_PASSWORD",
    "SIG_DB_PASSWORD",
)


class OrchestratorError(RuntimeError):
    """Fail-closed orchestration error with a machine-readable category."""

    def __init__(self, category: str, message: str):
        self.category = category
        super().__init__(f"{category}: {message}")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def ensure_private_dir(path: Path) -> Path:
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = path.lstat()
    if path.is_symlink() or st.st_uid != os.geteuid() or (st.st_mode & 0o077):
        raise OrchestratorError("unsafe_state_permissions", f"State directory must be private (0700) owned by current user: {path}")
    return path


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    assert_sanitized(value)
    path = Path(path)
    ensure_private_dir(path.parent)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if tmp.exists():
            tmp.unlink()


def read_private_json(path: Path) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        raise OrchestratorError("missing_state_file", f"Missing required state file: {path}")
    st = path.lstat()
    if path.is_symlink() or st.st_uid != os.geteuid() or (st.st_mode & 0o077):
        raise OrchestratorError("unsafe_state_permissions", f"Refusing non-private state file: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise OrchestratorError("corrupt_state_file", f"Unreadable JSON in {path}: {exc}") from None
    if not isinstance(data, dict):
        raise OrchestratorError("corrupt_state_file", f"Expected JSON object in {path}")
    return data


@contextmanager
def exclusive_target_lock(state_dir: Path):
    ensure_private_dir(state_dir)
    lock_path = state_dir / "target.lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.geteuid() or (st.st_mode & 0o077):
            raise OrchestratorError("unsafe_state_permissions", f"Lock file has unsafe ownership/mode: {lock_path}")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise OrchestratorError("target_busy", f"Another deployment operation holds {lock_path}") from None
        yield lock_path
    finally:
        os.close(fd)


def read_machine_id(path: Path = Path("/etc/machine-id")) -> str:
    if path.is_file():
        val = path.read_text(encoding="utf-8").strip()
        if val:
            return val
    return "unknown-machine-id"


def read_dotenv_literal(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        values[k.strip()] = v
    return values


def credential_fingerprints(env_path: Path, keys: tuple[str, ...] = PRESERVED_CREDENTIAL_KEYS) -> dict[str, str]:
    """Compute one-way keyed SHA-256 fingerprints of existing credentials without storing plaintext."""
    env = read_dotenv_literal(env_path)
    out: dict[str, str] = {}
    for key in keys:
        val = env.get(key, "")
        if val:
            out[key] = "sha256:" + hashlib.sha256(f"{key}={val}".encode("utf-8")).hexdigest()
    return out


def config_file_digests(paths: list[Path]) -> dict[str, str]:
    digests: dict[str, str] = {}
    for p in sorted({Path(x).resolve() for x in paths}):
        if p.is_file():
            digests[str(p)] = sha256_file(p)
        else:
            digests[str(p)] = "MISSING"
    return digests


def inspect_git_repo(repo_path: Path, *, allow_dirty: bool = False) -> dict[str, Any]:
    repo_path = repo_path.resolve()
    if not repo_path.is_dir():
        raise OrchestratorError("missing_repository", f"Repository directory missing: {repo_path}")
    head = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if head.returncode != 0 or not GIT_SHA_RE.fullmatch(head.stdout.strip()):
        raise OrchestratorError("invalid_repository", f"Could not resolve 40-char HEAD SHA for {repo_path}")
    status = subprocess.run(
        ["git", "-C", str(repo_path), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
    )
    dirty = bool(status.stdout.strip()) if status.returncode == 0 else True
    if dirty and not allow_dirty:
        raise OrchestratorError("dirty_repository", f"Refusing unreviewed dirty checkout at {repo_path}")
    return {"path": str(repo_path), "revision": head.stdout.strip(), "dirty": dirty}


def topological_order(components: list[DeploymentComponent]) -> list[DeploymentComponent]:
    by_id: dict[str, DeploymentComponent] = {}
    for comp in components:
        comp.descriptor.validate()
        cid = comp.descriptor.component_id
        if cid in by_id:
            raise OrchestratorError("duplicate_component", f"Duplicate component_id: {cid}")
        by_id[cid] = comp

    ordered: list[DeploymentComponent] = []
    visited: set[str] = set()

    def visit(cid: str, stack: tuple[str, ...] = ()) -> None:
        if cid in visited:
            return
        if cid in stack:
            raise OrchestratorError("cyclic_prerequisites", f"Component prerequisite cycle: {' -> '.join(stack + (cid,))}")
        comp = by_id.get(cid)
        if comp is None:
            raise OrchestratorError("missing_prerequisite", f"Unknown prerequisite component: {cid}")
        for dep in comp.descriptor.prerequisites:
            visit(dep, stack + (cid,))
        visited.add(cid)
        ordered.append(comp)

    for comp in components:
        visit(comp.descriptor.component_id)
    return ordered


def seal_plan(plan_body: dict[str, Any]) -> str:
    clean = {k: v for k, v in plan_body.items() if k != "plan_sha256"}
    return canonical_digest(clean)


def verify_plan_seal(plan: dict[str, Any]) -> None:
    if plan.get("schema_version") != PLAN_SCHEMA_VERSION:
        raise OrchestratorError("unsupported_plan_schema", f"Unsupported plan schema_version={plan.get('schema_version')!r}")
    if plan.get("interface_version") != COMPONENT_INTERFACE_VERSION:
        raise OrchestratorError("unsupported_interface_version", f"Unsupported interface_version={plan.get('interface_version')!r}")
    recorded = plan.get("plan_sha256", "")
    expected = seal_plan(plan)
    if not SHA256_RE.fullmatch(str(recorded)) or recorded != expected:
        raise OrchestratorError("plan_tampered", "Deployment plan seal (plan_sha256) does not match plan contents")


def probe_target_identity(
    deployment_dir: Path,
    *,
    environment_id: str,
    hostname_suffix: str,
    compose_projects: list[str] | None = None,
    approved_overrides: list[Path] | None = None,
    persistent_volumes: list[str] | None = None,
    db_identities: dict[str, str] | None = None,
    hostname: str | None = None,
    machine_id: str | None = None,
) -> dict[str, Any]:
    dep = deployment_dir.resolve()
    overrides_resolved = [str(Path(p).resolve()) for p in (approved_overrides or [])]
    override_digests = config_file_digests([Path(p) for p in overrides_resolved])
    return {
        "hostname": hostname or socket.gethostname(),
        "machine_id": machine_id or read_machine_id(),
        "environment_id": environment_id,
        "hostname_suffix": hostname_suffix,
        "deployment_dir": str(dep),
        "compose_projects": sorted(compose_projects or []),
        "approved_overrides": overrides_resolved,
        "approved_override_digests": override_digests,
        "persistent_volumes": sorted(persistent_volumes or []),
        "db_identities": dict(db_identities or {}),
    }


def _verify_backup_or_recovery_evidence(
    mode: str,
    *,
    backup_receipt: Path | None,
    recovery_bundle: Path | None,
) -> dict[str, Any]:
    if mode == "fresh-install":
        return {"required": False, "status": "none-required-fresh"}
    if mode == "in-place-upgrade":
        if backup_receipt is None or not backup_receipt.is_file():
            raise OrchestratorError(
                "missing_required_evidence",
                "in-place-upgrade requires an approved pre-upgrade backup receipt file (--backup-receipt)",
            )
        return {
            "required": True,
            "kind": "pre-upgrade-backup-receipt",
            "path": str(backup_receipt.resolve()),
            "sha256": sha256_file(backup_receipt.resolve()),
        }
    if mode == "full-data-recovery":
        if recovery_bundle is None or not recovery_bundle.is_dir():
            raise OrchestratorError(
                "missing_required_evidence",
                "full-data-recovery requires a verified backup bundle directory (--recovery-bundle)",
            )
        sums = recovery_bundle / "SHA256SUMS"
        if not sums.is_file():
            raise OrchestratorError(
                "missing_required_evidence",
                f"full-data-recovery bundle missing SHA256SUMS: {recovery_bundle}",
            )
        inv = recovery_bundle / "meta/recovery-inventory.json"
        if not inv.is_file():
            raise OrchestratorError(
                "missing_required_evidence",
                f"full-data-recovery bundle missing meta/recovery-inventory.json: {recovery_bundle}",
            )
        return {
            "required": True,
            "kind": "full-recovery-bundle",
            "path": str(recovery_bundle.resolve()),
            "sha256sums_digest": sha256_file(sums),
            "inventory_digest": sha256_file(inv),
        }
    raise OrchestratorError("unsupported_mode", f"Unsupported deployment mode: {mode!r}")


class DeploymentOrchestrator:
    """Coordinated plan -> apply/resume -> verify -> explicit activate -> fence lifecycle."""

    def __init__(
        self,
        *,
        components: list[DeploymentComponent],
        state_dir: Path,
        unrelated_services_probe=None,
        target_probe=None,
        repo_probe=None,
        allow_dirty_repos: bool = False,
    ):
        self.components = topological_order(components)
        self.by_id = {c.descriptor.component_id: c for c in self.components}
        self.state_dir = Path(state_dir).resolve()
        self.unrelated_services_probe = unrelated_services_probe or (lambda: [])
        self.target_probe = target_probe
        self.repo_probe = repo_probe or (lambda p: inspect_git_repo(p, allow_dirty=allow_dirty_repos))
        self.allow_dirty_repos = allow_dirty_repos

    def _stage_receipt_path(self, component_id: str) -> Path:
        return self.state_dir / "stages" / f"{component_id}.json"

    def _exclusive_owners_path(self) -> Path:
        return self.state_dir / "exclusive-owners.json"

    def _check_revisions(self, plan: dict[str, Any], repos: dict[str, Path]) -> None:
        recorded = plan.get("revisions", {})
        for repo_name, expected_sha in recorded.items():
            if repo_name not in repos:
                raise OrchestratorError("missing_repository", f"Repository {repo_name!r} required by plan was not provided")
            current = self.repo_probe(repos[repo_name])
            if current["revision"] != expected_sha:
                raise OrchestratorError(
                    "repository_revision_changed",
                    f"Repository {repo_name!r} moved from approved plan SHA {expected_sha} to {current['revision']}; regenerate plan.",
                )

    def _check_target_and_evidence(
        self,
        plan: dict[str, Any],
        deployment_dir: Path,
        *,
        target_override: dict[str, Any] | None = None,
    ) -> None:
        expected_target = plan["target"]
        if target_override is not None:
            live_target = target_override
        elif self.target_probe is not None:
            live_target = self.target_probe(deployment_dir)
        else:
            live_target = probe_target_identity(
                deployment_dir,
                environment_id=expected_target["environment_id"],
                hostname_suffix=expected_target["hostname_suffix"],
                compose_projects=expected_target["compose_projects"],
                approved_overrides=[Path(p) for p in expected_target["approved_overrides"]],
                persistent_volumes=expected_target["persistent_volumes"],
                db_identities=expected_target["db_identities"],
            )
        for field in (
            "hostname",
            "machine_id",
            "environment_id",
            "hostname_suffix",
            "deployment_dir",
            "compose_projects",
            "approved_overrides",
            "approved_override_digests",
            "persistent_volumes",
            "db_identities",
        ):
            if live_target.get(field) != expected_target.get(field):
                raise OrchestratorError(
                    "target_or_config_drift",
                    f"Target field {field!r} drifted from sealed plan (expected={expected_target.get(field)!r}, live={live_target.get(field)!r})",
                )

        # Re-verify required backup/recovery evidence still exists with identical digest.
        ev = plan.get("backup_or_recovery_receipt", {})
        if ev.get("required"):
            ev_path = Path(ev["path"])
            if ev.get("kind") == "pre-upgrade-backup-receipt":
                if not ev_path.is_file() or sha256_file(ev_path) != ev.get("sha256"):
                    raise OrchestratorError("missing_required_evidence", f"Pre-upgrade backup receipt missing or modified: {ev_path}")
            elif ev.get("kind") == "full-recovery-bundle":
                sums = ev_path / "SHA256SUMS"
                inv = ev_path / "meta/recovery-inventory.json"
                if (
                    not sums.is_file()
                    or not inv.is_file()
                    or sha256_file(sums) != ev.get("sha256sums_digest")
                    or sha256_file(inv) != ev.get("inventory_digest")
                ):
                    raise OrchestratorError("missing_required_evidence", f"Full-recovery bundle missing or modified: {ev_path}")

        # Re-verify baseline deployment config digests if tracked (e.g. receipt.json).
        for cfg_path_str, expected_digest in plan.get("immutable_config_digests", {}).items():
            cfg_path = Path(cfg_path_str)
            live_digest = sha256_file(cfg_path) if cfg_path.is_file() else "MISSING"
            if live_digest != expected_digest:
                raise OrchestratorError(
                    "target_or_config_drift",
                    f"Immutable target configuration {cfg_path_str} drifted from sealed plan",
                )

        # Re-verify sealed runtime_binding (commerce profile digest, woo artifact digest, dotenv/user/paths).
        rb = plan.get("runtime_binding") or {}
        profile_path_str = rb.get("commerce_profile_path")
        expected_profile_sha = rb.get("commerce_profile_sha256")
        if profile_path_str and expected_profile_sha:
            p_path = Path(profile_path_str)
            if not p_path.is_file():
                raise OrchestratorError(
                    "target_or_config_drift",
                    f"Commerce profile {profile_path_str} missing from sealed plan",
                )
            try:
                live_prof_sha = canonical_digest(json.loads(p_path.read_text(encoding="utf-8")))
            except (OSError, ValueError) as exc:
                raise OrchestratorError("target_or_config_drift", f"Unreadable commerce profile {profile_path_str}: {exc}") from None
            if live_prof_sha != expected_profile_sha:
                raise OrchestratorError(
                    "target_or_config_drift",
                    f"Commerce profile {profile_path_str} drifted from sealed plan",
                )
        woo_zip_str = rb.get("woo_zip")
        expected_woo_sha = rb.get("woo_sha256")
        if woo_zip_str and expected_woo_sha:
            w_path = Path(woo_zip_str)
            if w_path.is_symlink() or not w_path.is_file() or sha256_file(w_path) != expected_woo_sha:
                raise OrchestratorError(
                    "target_or_config_drift",
                    f"WooCommerce artifact {woo_zip_str} missing or drifted from sealed plan SHA-256",
                )

    def _check_mode_components(self, mode: str) -> list[DeploymentComponent]:
        active: list[DeploymentComponent] = []
        for comp in self.components:
            if mode in comp.descriptor.supported_modes:
                active.append(comp)
        if not active:
            raise OrchestratorError("no_components_for_mode", f"No components support mode {mode!r}")
        return active

    def _report_blocked(self, mode, revisions, discovery, blockers) -> str:
        """Write an unsealed discovery report that cannot be applied, and describe it."""
        ready = [d["component_id"] for d in discovery if d["status"] == "ready"]
        ensure_private_dir(self.state_dir)
        path = self.state_dir / "discovery-report.json"
        atomic_write_json(path, {
            "kind": "discovery-only", "created_utc": utc_now(), "mode": mode, "revisions": revisions,
            "components": discovery, "independently_deployable": ready,
        })
        message = "; ".join(blockers) + f". No plan was written. All component states: {path}."
        if ready:
            message += (" To deploy only what is unaffected, plan again with "
                        + " ".join(f"--only-component {cid}" for cid in ready))
        return message

    def _select(self, active: list[DeploymentComponent], requested: list[str]):
        """The requested components and everything they depend on; the rest is reported, not run."""
        by_id = {c.descriptor.component_id: c for c in active}
        unknown = sorted(set(requested) - set(by_id))
        if unknown:
            raise OrchestratorError("unknown_component", f"Not a component of this mode: {', '.join(unknown)}")
        wanted: set[str] = set()
        queue = list(requested)
        while queue:
            cid = queue.pop()
            if cid not in wanted:
                wanted.add(cid)
                queue.extend(by_id[cid].descriptor.prerequisites)
        included = [c for c in active if c.descriptor.component_id in wanted]
        return included, {
            "requested": sorted(set(requested)),
            "included": [c.descriptor.component_id for c in included],
            "excluded": sorted(set(by_id) - wanted),
        }

    def plan(
        self,
        *,
        mode: str,
        deployment_dir: Path,
        environment_id: str,
        hostname_suffix: str,
        repos: dict[str, Path],
        sg_appsmith_provenance: dict[str, str] | None = None,
        versions: dict[str, Any] | None = None,
        compose_projects: list[str] | None = None,
        approved_overrides: list[Path] | None = None,
        persistent_volumes: list[str] | None = None,
        db_identities: dict[str, str] | None = None,
        backup_receipt: Path | None = None,
        recovery_bundle: Path | None = None,
        options: dict[str, Any] | None = None,
        target_override: dict[str, Any] | None = None,
        exclusive_stock_owner: str | None = None,
        allow_synthetic_fixtures: bool = False,
        runtime_binding: dict[str, Any] | None = None,
        only_components: list[str] | None = None,
    ) -> dict[str, Any]:
        """Read-only preflight and creation of a sealed deployment-plan.json."""
        if mode not in SUPPORTED_MODES:
            raise OrchestratorError("unsupported_mode", f"Unsupported deployment mode: {mode!r}")
        deployment_dir = Path(deployment_dir).resolve()
        active_components = self._check_mode_components(mode)
        selection = None
        if only_components:
            active_components, selection = self._select(active_components, only_components)

        # Refuse unavailable required components and refuse unapproved synthetic fixtures.
        for comp in active_components:
            if not comp.descriptor.available:
                raise OrchestratorError(
                    "unavailable_required_component",
                    f"Required component {comp.descriptor.component_id!r} (owner={comp.descriptor.owner}) is not available; refusing to skip.",
                )
            if comp.descriptor.is_synthetic_fixture and not allow_synthetic_fixtures:
                raise OrchestratorError(
                    "synthetic_fixture_not_permitted",
                    f"Component {comp.descriptor.component_id!r} is a synthetic fixture; pass allow_synthetic_fixtures=True only for non-production tests.",
                )

        # Resolve exact pinned repository revisions.
        revisions: dict[str, str] = {}
        for repo_name, repo_path in sorted(repos.items()):
            info = self.repo_probe(Path(repo_path))
            revisions[repo_name] = info["revision"]
        for comp in active_components:
            for req_repo in comp.descriptor.required_repos:
                if req_repo == "SignatureGate-Appsmith":
                    if not sg_appsmith_provenance or not sg_appsmith_provenance.get("export_sha256"):
                        raise OrchestratorError(
                            "missing_required_evidence",
                            "SignatureGate-Appsmith artifact provenance (export_sha256) is required in plan",
                        )
                    continue
                if req_repo not in revisions:
                    raise OrchestratorError(
                        "missing_repository",
                        f"Component {comp.descriptor.component_id!r} requires pinned repository {req_repo!r}",
                    )

        evidence_record = _verify_backup_or_recovery_evidence(
            mode,
            backup_receipt=backup_receipt,
            recovery_bundle=recovery_bundle,
        )

        target = target_override or (
            self.target_probe(deployment_dir)
            if self.target_probe is not None
            else probe_target_identity(
                deployment_dir,
                environment_id=environment_id,
                hostname_suffix=hostname_suffix,
                compose_projects=compose_projects,
                approved_overrides=approved_overrides,
                persistent_volumes=persistent_volumes,
                db_identities=db_identities,
            )
        )

        env_path = deployment_dir / ".env"
        existing_cred_fps = credential_fingerprints(env_path)
        immutable_paths = [p for p in (deployment_dir / "receipt.json", deployment_dir / "TEST_ENVIRONMENT") if p.is_file()]
        immutable_digests = config_file_digests(immutable_paths)
        unrelated_baseline = sorted(set(self.unrelated_services_probe()))

        # Read-only preflight per component (never mutates target).
        stages: list[dict[str, Any]] = []
        all_external_creds: set[str] = set()
        all_manual: list[dict[str, Any]] = []
        preflight_blockers: list[str] = []

        # Temporary unsealed context for read-only preflight.
        pre_ctx = ExecutionContext(
            mode=mode,
            plan_sha256="0" * 64,
            target=target,
            revisions=revisions,
            deployment_dir=deployment_dir,
            state_dir=self.state_dir,
            repos={k: Path(v).resolve() for k, v in repos.items()},
            options=dict(options or {}),
        )
        discovery: list[dict[str, Any]] = []
        unready: set[str] = set()
        for comp in active_components:
            cid = comp.descriptor.component_id
            waiting_on = sorted(unready.intersection(comp.descriptor.prerequisites))
            if waiting_on:
                # Its own preflight is not run: it would describe a state that cannot be reached.
                unready.add(cid)
                discovery.append({"component_id": cid, "status": "blocked_by_dependency", "blocked_by": waiting_on})
                continue
            try:
                res = comp.preflight(pre_ctx)
                res_dict = res.to_dict()
            except Exception as exc:  # one unreachable component must not hide the state of the others
                unready.add(cid)
                reason = f"preflight failed: {exc}"
                preflight_blockers.append(f"{cid}: {reason}")
                discovery.append({"component_id": cid, "status": "blocked", "reason": reason})
                continue
            if not res.ok:
                unready.add(cid)
                preflight_blockers.append(f"{cid}: {res.error or res.status}")
                discovery.append({"component_id": cid, "status": "blocked", "reason": res.error or res.status})
            else:
                discovery.append({"component_id": cid, "status": "ready", "changes": res_dict["changes"]})
            all_external_creds.update(comp.descriptor.external_credentials)
            for m in comp.descriptor.manual_interventions:
                all_manual.append({"component_id": comp.descriptor.component_id, **m})
            for m in res_dict["manual_actions"]:
                all_manual.append({"component_id": comp.descriptor.component_id, **m})
            stages.append({
                "component": comp.descriptor.to_dict(),
                "preflight": {
                    "ok": res_dict["ok"],
                    "status": res_dict["status"],
                    "changes": res_dict["changes"],
                    "state_digest": res_dict["state_digest"],
                    "evidence": res_dict["evidence"],
                },
            })

        if preflight_blockers:
            # Never a partial plan: report what is independent and let the operator select it.
            raise OrchestratorError("preflight_blocked", self._report_blocked(mode, revisions, discovery, preflight_blockers))

        isolation_required = mode in ("fresh-install", "full-data-recovery")
        sealed_binding = dict(runtime_binding or {})
        sealed_binding.setdefault("repo_paths", {k: str(Path(v).resolve()) for k, v in sorted(repos.items())})
        sealed_binding["component_ids"] = [s["component"]["component_id"] for s in stages]
        plan_body: dict[str, Any] = {
            "schema_version": PLAN_SCHEMA_VERSION,
            "interface_version": COMPONENT_INTERFACE_VERSION,
            "plan_id": uuid.uuid4().hex,
            "created_utc": utc_now(),
            "mode": mode,
            "target": target,
            "revisions": revisions,
            "runtime_binding": sealed_binding,
            "sg_appsmith_provenance": dict(sg_appsmith_provenance or {}),
            "versions": dict(versions or {}),
            "backup_or_recovery_receipt": evidence_record,
            "existing_identities": {
                "credential_fingerprints": existing_cred_fps,
                "preserve_without_rotation": mode == "in-place-upgrade",
            },
            "immutable_config_digests": immutable_digests,
            "unrelated_services_baseline": unrelated_baseline,
            "stages": stages,
            "external_credentials": {
                "dependencies": sorted(all_external_creds),
                "policy": "absent-disabled" if isolation_required else "preserved-no-rotation",
            },
            "manual_interventions": all_manual,
            "activation_policy": {
                "auto_activate": False,
                "isolation_required": isolation_required,
                "exclusive_stock_owner": exclusive_stock_owner,
                "activation_requires_explicit_policy_sha256": True,
            },
        }
        if selection:
            plan_body["selection"] = selection
        plan_body["plan_sha256"] = seal_plan(plan_body)
        ensure_private_dir(self.state_dir)
        atomic_write_json(self.state_dir / "deployment-plan.json", plan_body)
        return plan_body

    def apply(
        self,
        plan: dict[str, Any],
        *,
        repos: dict[str, Path],
        options: dict[str, Any] | None = None,
        target_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute or safely resume a sealed deployment plan under an exclusive target lock."""
        verify_plan_seal(plan)
        mode = plan["mode"]
        deployment_dir = Path(plan["target"]["deployment_dir"])
        plan_sha = plan["plan_sha256"]

        with exclusive_target_lock(self.state_dir):
            self._check_revisions(plan, repos)
            self._check_target_and_evidence(plan, deployment_dir, target_override=target_override)

            env_path = deployment_dir / ".env"
            pre_cred_fps = plan["existing_identities"]["credential_fingerprints"]
            if mode == "in-place-upgrade":
                live_pre_fps = credential_fingerprints(env_path)
                if live_pre_fps != pre_cred_fps:
                    raise OrchestratorError(
                        "credential_drift_before_apply",
                        "Existing credentials changed between plan and apply; refusing unreviewed rotation.",
                    )

            base_opts = dict(options or {})
            rb = plan.get("runtime_binding") or {}
            if rb.get("commerce_profile_sha256"):
                base_opts.setdefault("profile_sha256", rb["commerce_profile_sha256"])

            stage_outcomes: list[dict[str, Any]] = []
            for stage_entry in plan["stages"]:
                cid = stage_entry["component"]["component_id"]
                comp = self.by_id.get(cid)
                if comp is None or not comp.descriptor.available:
                    raise OrchestratorError(
                        "unavailable_required_component",
                        f"Planned component {cid!r} is missing or unavailable during apply",
                    )

                stage_opts = dict(base_opts, during_apply=True,
                                  planned_components=[s["component"]["component_id"] for s in plan["stages"]])
                preflight_ev = (stage_entry.get("preflight") or {}).get("evidence")
                if isinstance(preflight_ev, dict) and preflight_ev:
                    stage_opts["reviewed_preflight"] = preflight_ev
                    stage_opts["require_reviewed_plan"] = True
                if cid == "commerce-release":
                    stage_opts.setdefault("require_internal_components", True)
                ctx = ExecutionContext(
                    mode=mode,
                    plan_sha256=plan_sha,
                    target=plan["target"],
                    revisions=plan["revisions"],
                    deployment_dir=deployment_dir,
                    state_dir=self.state_dir,
                    repos={k: Path(v).resolve() for k, v in repos.items()},
                    options=stage_opts,
                )

                # Re-check revisions and target identity before every stage.
                self._check_revisions(plan, repos)
                self._check_target_and_evidence(plan, deployment_dir, target_override=target_override)

                receipt_path = self._stage_receipt_path(cid)
                prior = read_private_json(receipt_path) if receipt_path.exists() else None
                if prior is not None and prior.get("plan_sha256") != plan_sha:
                    # Prior receipt from a different plan is reconciled against live state;
                    # if prior was interrupted/failed under another plan, fail closed.
                    if prior.get("status") in ("in_progress", "failed"):
                        raise OrchestratorError(
                            "unreconciled_prior_plan_failure",
                            f"Stage {cid!r} has an incomplete receipt from a different plan ({prior.get('plan_sha256')})",
                        )

                recon = comp.reconcile(ctx, prior)
                if recon.status == "complete-verified" and recon.ok:
                    stage_outcomes.append({
                        "component_id": cid,
                        "action": "skipped_verified",
                        "state_digest": recon.state_digest,
                    })
                    continue
                if recon.status in ("drifted", "unknown") or not recon.ok:
                    raise OrchestratorError(
                        "stage_reconciliation_failed",
                        recon.error or f"Stage {cid!r} cannot be safely resumed (status={recon.status})",
                    )

                # Write durable in_progress receipt BEFORE mutating anything.
                in_prog_receipt = {
                    "component_id": cid,
                    "component_version": comp.descriptor.component_version,
                    "plan_sha256": plan_sha,
                    "mode": mode,
                    "status": "in_progress",
                    "started_utc": utc_now(),
                }
                atomic_write_json(receipt_path, in_prog_receipt)

                try:
                    apply_res = comp.apply(ctx)
                    apply_dict = apply_res.to_dict()
                except Exception as exc:
                    atomic_write_json(
                        receipt_path,
                        {
                            **in_prog_receipt,
                            "status": "failed",
                            "finished_utc": utc_now(),
                            "error": str(exc),
                        },
                    )
                    raise OrchestratorError("stage_apply_failed", f"Stage {cid!r} raised {exc}") from None

                if not apply_res.ok:
                    atomic_write_json(
                        receipt_path,
                        {
                            **in_prog_receipt,
                            "status": "failed",
                            "finished_utc": utc_now(),
                            "error": apply_dict["error"] or apply_dict["status"],
                            "next_action": apply_dict["next_action"],
                        },
                    )
                    raise OrchestratorError(
                        "stage_apply_failed",
                        f"Stage {cid!r} failed: {apply_dict['error'] or apply_dict['status']}",
                    )

                # Independent readback verification after apply.
                verify_res = comp.verify(ctx)
                verify_dict = verify_res.to_dict()
                if not verify_res.ok:
                    atomic_write_json(
                        receipt_path,
                        {
                            **in_prog_receipt,
                            "status": "failed",
                            "finished_utc": utc_now(),
                            "error": f"post-apply readback failed: {verify_dict['error'] or verify_dict['status']}",
                        },
                    )
                    raise OrchestratorError(
                        "stage_verify_failed",
                        f"Stage {cid!r} post-apply verification failed: {verify_dict['error'] or verify_dict['status']}",
                    )

                completed_receipt = {
                    "component_id": cid,
                    "component_version": comp.descriptor.component_version,
                    "plan_sha256": plan_sha,
                    "mode": mode,
                    "status": "completed",
                    "started_utc": in_prog_receipt["started_utc"],
                    "completed_utc": utc_now(),
                    "state_digest": verify_dict["state_digest"],
                    "changes": apply_dict["changes"],
                    "readback": verify_dict["readback"],
                    "evidence": apply_dict["evidence"],
                    "manual_actions": verify_dict["manual_actions"] or apply_dict["manual_actions"],
                }
                atomic_write_json(receipt_path, completed_receipt)
                stage_outcomes.append({
                    "component_id": cid,
                    "action": "applied" if apply_dict["changes"] else "verified_noop",
                    "state_digest": verify_dict["state_digest"],
                })

            # Post-apply invariant 1: In-place upgrades must NEVER rotate existing credentials.
            if mode == "in-place-upgrade":
                post_cred_fps = credential_fingerprints(env_path)
                for key, old_fp in pre_cred_fps.items():
                    if post_cred_fps.get(key) != old_fp:
                        raise OrchestratorError(
                            "unexpected_credential_rotation",
                            f"Existing credential {key!r} changed during in-place upgrade; failing closed.",
                        )

            # Post-apply invariant 2: Unrelated services must remain running/preserved.
            baseline_unrelated = set(plan.get("unrelated_services_baseline", []))
            live_unrelated = set(self.unrelated_services_probe())
            stopped_unrelated = sorted(baseline_unrelated - live_unrelated)
            if stopped_unrelated:
                raise OrchestratorError(
                    "unrelated_services_disrupted",
                    f"Unrelated services were stopped during apply: {', '.join(stopped_unrelated)}",
                )

            summary = {
                "schema_version": PLAN_SCHEMA_VERSION,
                "ok": True,
                "plan_sha256": plan_sha,
                "mode": mode,
                "completed_utc": utc_now(),
                "auto_activated": False,
                "stages": stage_outcomes,
                "unrelated_services_preserved": sorted(baseline_unrelated),
                "manual_interventions": plan.get("manual_interventions", []),
            }
            atomic_write_json(self.state_dir / "apply-receipt.json", summary)
            return summary

    def verify(
        self,
        plan: dict[str, Any],
        *,
        repos: dict[str, Path],
        options: dict[str, Any] | None = None,
        target_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Independent read-only verification of all planned components."""
        verify_plan_seal(plan)
        deployment_dir = Path(plan["target"]["deployment_dir"])
        self._check_revisions(plan, repos)
        self._check_target_and_evidence(plan, deployment_dir, target_override=target_override)
        base_opts = dict(options or {})
        rb = plan.get("runtime_binding") or {}
        if rb.get("commerce_profile_sha256"):
            base_opts.setdefault("profile_sha256", rb["commerce_profile_sha256"])
        results = []
        all_ok = True
        for stage_entry in plan["stages"]:
            cid = stage_entry["component"]["component_id"]
            if cid not in self.by_id or not self.by_id[cid].descriptor.available:
                raise OrchestratorError("unavailable_required_component", f"Planned component {cid!r} is missing or unavailable during verify")
            comp = self.by_id[cid]
            stage_opts = dict(base_opts)
            if cid == "commerce-release":
                stage_opts.setdefault("require_internal_components", True)
            ctx = ExecutionContext(
                mode=plan["mode"],
                plan_sha256=plan["plan_sha256"],
                target=plan["target"],
                revisions=plan["revisions"],
                deployment_dir=deployment_dir,
                state_dir=self.state_dir,
                repos={k: Path(v).resolve() for k, v in repos.items()},
                options=stage_opts,
            )
            res = comp.verify(ctx).to_dict()
            if not res["ok"]:
                all_ok = False
            results.append({
                "component_id": cid,
                "ok": res["ok"],
                "status": res["status"],
                "state_digest": res["state_digest"],
                "readback": res["readback"],
                "evidence": res["evidence"],
                "manual_actions": res["manual_actions"],
                "error": res["error"],
            })
        return {"ok": all_ok, "plan_sha256": plan["plan_sha256"], "mode": plan["mode"], "stages": results}

    def activate(
        self,
        plan: dict[str, Any],
        *,
        component_id: str,
        policy_sha256: str,
        authorize: bool,
        repos: dict[str, Path],
        allow_isolated_policy_activation: bool = False,
        extra_authorization: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        target_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Explicit, separately authorized activation with policy digest & exclusive-ownership enforcement."""
        verify_plan_seal(plan)
        if not authorize:
            raise OrchestratorError("explicit_authorization_required", "Activation requires explicit authorize=True")
        if not SHA256_RE.fullmatch(policy_sha256 or ""):
            raise OrchestratorError("invalid_policy_sha256", "Activation requires a 64-character reviewed policy SHA-256")
        if component_id not in self.by_id:
            raise OrchestratorError("unknown_component", f"Unknown component_id: {component_id}")
        comp = self.by_id[component_id]

        if plan["activation_policy"].get("isolation_required") and not allow_isolated_policy_activation:
            raise OrchestratorError(
                "activation_denied_on_isolated_target",
                f"Refusing writer activation for {component_id!r} on isolated {plan['mode']!r} target without explicit reviewed isolated policy.",
            )

        deployment_dir = Path(plan["target"]["deployment_dir"])
        with exclusive_target_lock(self.state_dir):
            self._check_revisions(plan, repos)
            self._check_target_and_evidence(plan, deployment_dir, target_override=target_override)

            # Component must already have a completed, live-verified apply receipt for this exact plan.
            receipt_path = self._stage_receipt_path(component_id)
            if not receipt_path.exists():
                raise OrchestratorError("component_not_applied", f"Component {component_id!r} has not been applied yet")
            prior = read_private_json(receipt_path)
            if prior.get("plan_sha256") != plan["plan_sha256"] or prior.get("status") != "completed":
                raise OrchestratorError("component_not_applied", f"Component {component_id!r} receipt does not match completed sealed plan")

            act_opts = dict(options or {})
            rb = plan.get("runtime_binding") or {}
            if rb.get("commerce_profile_sha256"):
                act_opts.setdefault("profile_sha256", rb["commerce_profile_sha256"])
            if component_id == "commerce-release":
                act_opts.setdefault("require_internal_components", True)
            ctx = ExecutionContext(
                mode=plan["mode"],
                plan_sha256=plan["plan_sha256"],
                target=plan["target"],
                revisions=plan["revisions"],
                deployment_dir=deployment_dir,
                state_dir=self.state_dir,
                repos={k: Path(v).resolve() for k, v in repos.items()},
                options=act_opts,
            )
            recon = comp.reconcile(ctx, prior)
            if recon.status != "complete-verified" or not recon.ok:
                raise OrchestratorError("component_drifted_before_activation", recon.error or f"Component {component_id!r} failed live verification")

            # Enforce exclusive ownership (e.g. stock-publisher: scoped vs legacy).
            group = comp.descriptor.exclusive_ownership_group
            owner_id = comp.descriptor.exclusive_owner_id
            owners_path = self._exclusive_owners_path()
            owners = read_private_json(owners_path) if owners_path.exists() else {}
            if group:
                planned_owner = plan["activation_policy"].get("exclusive_stock_owner")
                if group == "stock-publisher" and planned_owner and planned_owner != owner_id:
                    raise OrchestratorError(
                        "exclusive_ownership_policy_mismatch",
                        f"Plan designates {planned_owner!r} for {group!r}; refusing activation of {owner_id!r}.",
                    )
                current_active = owners.get(group)
                if current_active and current_active != owner_id:
                    raise OrchestratorError(
                        "exclusive_ownership_conflict",
                        f"Exclusive group {group!r} is already owned by {current_active!r}; fence/stop it before activating {owner_id!r}.",
                    )

            auth_payload = {
                "plan_sha256": plan["plan_sha256"],
                "policy_sha256": policy_sha256.lower(),
                "authorized": True,
                "mode": plan["mode"],
                "allow_isolated_policy_activation": bool(allow_isolated_policy_activation),
                **(extra_authorization or {}),
            }
            res = comp.activate(ctx, auth_payload).to_dict()
            if not res["ok"]:
                raise OrchestratorError("activation_failed", res["error"] or res["status"])

            if group and owner_id:
                owners[group] = owner_id
                atomic_write_json(owners_path, owners)

            act_receipt = {
                "component_id": component_id,
                "plan_sha256": plan["plan_sha256"],
                "policy_sha256": policy_sha256.lower(),
                "activated_utc": utc_now(),
                "exclusive_ownership_group": group,
                "exclusive_owner_id": owner_id,
                "result": res,
            }
            atomic_write_json(self.state_dir / f"activation-{component_id}.json", act_receipt)
            return act_receipt

    def fence_or_rollback(
        self,
        plan: dict[str, Any],
        *,
        reason: str,
        repos: dict[str, Path],
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Fence/rollback all planned components in reverse topological order and clear exclusive owners."""
        verify_plan_seal(plan)
        deployment_dir = Path(plan["target"]["deployment_dir"])
        with exclusive_target_lock(self.state_dir):
            fence_opts = dict(options or {})
            rb = plan.get("runtime_binding") or {}
            if rb.get("commerce_profile_sha256"):
                fence_opts.setdefault("profile_sha256", rb["commerce_profile_sha256"])
            ctx = ExecutionContext(
                mode=plan["mode"],
                plan_sha256=plan["plan_sha256"],
                target=plan["target"],
                revisions=plan["revisions"],
                deployment_dir=deployment_dir,
                state_dir=self.state_dir,
                repos={k: Path(v).resolve() for k, v in repos.items()},
                options=fence_opts,
            )
            fenced: list[dict[str, Any]] = []
            for stage_entry in reversed(plan["stages"]):
                cid = stage_entry["component"]["component_id"]
                comp = self.by_id.get(cid)
                if comp is None:
                    raise OrchestratorError("unavailable_required_component", f"Planned component {cid!r} missing during fence")
                res = comp.rollback_or_fence(ctx, reason).to_dict()
                if not res["ok"]:
                    raise OrchestratorError("fence_failed", f"Component {cid!r} fence failed: {res['error'] or res['status']}")
                fenced.append({"component_id": cid, "status": res["status"]})

            # Clear exclusive active ownership markers so backup/restore/reboot cannot auto-activate writers.
            owners_path = self._exclusive_owners_path()
            if owners_path.exists():
                atomic_write_json(owners_path, {})

            receipt = {
                "schema_version": PLAN_SCHEMA_VERSION,
                "ok": True,
                "plan_sha256": plan["plan_sha256"],
                "reason": reason,
                "fenced_utc": utc_now(),
                "components": fenced,
            }
            atomic_write_json(self.state_dir / "fence-receipt.json", receipt)
            return receipt


def _parse_kv_pairs(items: list[str] | None) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for item in items or []:
        if "=" not in item:
            raise OrchestratorError("invalid_argument", f"Expected NAME=PATH, got: {item!r}")
        k, v = item.split("=", 1)
        result[k.strip()] = Path(v.strip()).resolve()
    return result


def build_default_components(
    *,
    repos: dict[str, Path],
    deployment_dir: Path,
    state_dir: Path,
    mode: str,
    runtime_binding: dict[str, Any],
    runner=subprocess.run,
) -> list[DeploymentComponent]:
    """Build the unified, non-overlapping maintained component set including C.6 commerce-release.

    Registers the real ``CliComponentAdapter`` for C.6 ``scripts/commerce_release.py``
    across ALL operations (plan, apply, verify, activate, fence), failing closed via
    ``UnavailableRequiredComponent`` if ``scripts/commerce_release.py`` is missing.
    ``commerce-release`` owns n8n catalog workflow installation via ``install_n8n_workflows.py``
    so there is no duplicate n8n stage.
    """
    from deployment_component import (
        AppsmithArtifactsComponent,
        CoreComposeComponent,
        GitHubBrokerComponent,
        MushroomProcessDbComponent,
        SignatureGateDbComponent,
        SignatureGateWorkflowsComponent,
        WordPressWooComponent,
        build_commerce_release_adapter,
    )

    ro_repo = repos.get("RootedOps") or ROOT
    mp_repo = repos.get("MushroomProcess") or (ro_repo.parent / "MushroomProcess")
    commerce = build_commerce_release_adapter(
        rootedops_repo=ro_repo,
        mp_repo=mp_repo,
        dotenv_path=Path(runtime_binding["dotenv_path"]),
        profile_path=Path(runtime_binding["commerce_profile_path"]),
        state_dir=state_dir,
        commerce_python=Path(runtime_binding["commerce_python"]),
        runtime_user=str(runtime_binding["runtime_user"]),
        systemd_dir=Path(runtime_binding["systemd_dir"]),
        run_dir=Path(runtime_binding["run_dir"]),
        runner=runner,
    )
    components: list[DeploymentComponent] = [
        CoreComposeComponent(runner=runner),
        MushroomProcessDbComponent(runner=runner),
        SignatureGateDbComponent(runner=runner),
        WordPressWooComponent(runner=runner),
        commerce,
        AppsmithArtifactsComponent(),
    ]
    if runtime_binding.get("sg_n8n_container") and mode == "in-place-upgrade":
        components.append(SignatureGateWorkflowsComponent(runner=runner))
    if runtime_binding.get("include_github_broker"):
        components.append(GitHubBrokerComponent(runner=runner))
    return components


def _prepare_runtime_binding(
    *,
    mode: str,
    deployment_dir: Path,
    state_dir: Path,
    repos: dict[str, Path],
    commerce_profile: Path | None = None,
    isolated_target: str = "",
    commerce_python: Path | None = None,
    runtime_user: str | None = None,
    systemd_dir: Path | None = None,
    run_dir: Path | None = None,
    woo_zip: Path | None = None,
    woo_sha256: str | None = None,
    skip_woo: bool = False,
    sg_admin_email: str | None = None,
    sg_admin_first_name: str | None = None,
    sg_admin_last_name: str | None = None,
    include_github_broker: bool = False,
    github_broker_config: Path | None = None,
    github_broker_state_dir: Path | None = None,
    github_broker_run_dir: Path | None = None,
    github_broker_synthetic: bool = False,
    sg_container: str | None = None,
    sg_from: str | None = None,
    sg_n8n_container: str | None = None,
    sg_n8n_mapping: Path | None = None,
    sg_maintenance_window: str | None = None,
    sg_resume: str | None = None,
    sg_drain_seconds: int | None = None,
    sg_n8n_restart: bool = False,
    existing_installation: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build and seal target-specific runtime_binding and component options without production defaults."""
    from deployment_component import build_commerce_profile

    dep = deployment_dir.resolve()
    ro_repo = repos.get("RootedOps") or ROOT
    ensure_private_dir(state_dir)
    if commerce_profile is not None:
        prof_path = commerce_profile.resolve()
        if not prof_path.is_file():
            raise OrchestratorError("missing_commerce_profile", f"Commerce profile file missing: {prof_path}")
        prof_obj = json.loads(prof_path.read_text(encoding="utf-8"))
    else:
        prof_obj = build_commerce_profile(dep, mode=mode, isolated_target=isolated_target)
        prof_path = (state_dir / "commerce-profile.json").resolve()
        atomic_write_json(prof_path, prof_obj)

    prof_sha = canonical_digest(prof_obj)
    eff_python = (commerce_python or (ro_repo / ".commerce-venv/bin/python"))
    eff_user = runtime_user or os.environ.get("SUDO_USER") or os.environ.get("USER") or "rootedops"
    eff_systemd = (systemd_dir or Path("/etc/systemd/system")).resolve()
    eff_run = (run_dir or Path("/run/rootedops")).resolve()
    dotenv_path = (dep / ".env").resolve()

    binding: dict[str, Any] = {
        "repo_paths": {k: str(v.resolve()) for k, v in sorted(repos.items())},
        "dotenv_path": str(dotenv_path),
        "commerce_profile_path": str(prof_path),
        "commerce_profile_sha256": prof_sha,
        "commerce_python": str(eff_python),
        "runtime_user": eff_user,
        "systemd_dir": str(eff_systemd),
        "run_dir": str(eff_run),
        "woo_zip": str(woo_zip.resolve()) if woo_zip is not None else None,
        "woo_sha256": woo_sha256.lower() if woo_sha256 else None,
        "skip_woo": bool(skip_woo),
        "sg_admin_email": sg_admin_email,
        "sg_admin_first_name": sg_admin_first_name,
        "sg_admin_last_name": sg_admin_last_name,
        "include_github_broker": bool(include_github_broker),
        "github_broker_config": str(github_broker_config.resolve()) if github_broker_config else None,
        "github_broker_state_dir": str(github_broker_state_dir.resolve()) if github_broker_state_dir else None,
        "github_broker_run_dir": str(github_broker_run_dir.resolve()) if github_broker_run_dir else None,
        "github_broker_synthetic": bool(github_broker_synthetic),
        "sg_container": sg_container,
        "sg_from": sg_from,
        "sg_n8n_container": sg_n8n_container,
        "sg_n8n_mapping": str(Path(sg_n8n_mapping).resolve()) if sg_n8n_mapping else None,
        "sg_maintenance_window": sg_maintenance_window,
        "sg_resume": sg_resume,
        "sg_drain_seconds": sg_drain_seconds,
        "sg_n8n_restart": bool(sg_n8n_restart),
        "existing_installation": bool(existing_installation),
    }
    opts = _options_from_binding(binding)
    return binding, opts


def _options_from_binding(binding: dict[str, Any]) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "profile_sha256": binding.get("commerce_profile_sha256"),
    }
    if binding.get("woo_zip"):
        opts["woo_zip"] = binding["woo_zip"]
    if binding.get("woo_sha256"):
        opts["woo_sha256"] = binding["woo_sha256"]
    if binding.get("skip_woo"):
        opts["skip_woo"] = True
    for k in ("sg_admin_email", "sg_admin_first_name", "sg_admin_last_name", "sg_container", "sg_from", "sg_n8n_container", "sg_n8n_mapping", "sg_maintenance_window", "sg_resume", "sg_drain_seconds",
              "github_broker_config", "github_broker_state_dir", "github_broker_run_dir"):
        if binding.get(k):
            opts[k] = binding[k]
    if binding.get("sg_n8n_restart"):
        opts["sg_n8n_restart"] = True
    if binding.get("existing_installation"):
        opts["existing_installation"] = True
    if binding.get("github_broker_synthetic"):
        opts["github_broker_synthetic"] = True
    return opts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="action", required=True)

    p_plan = sub.add_parser("plan", help="Create a sealed deployment plan after read-only preflight")
    p_plan.add_argument("--mode", choices=SUPPORTED_MODES, required=True)
    p_plan.add_argument("--deployment", type=Path, required=True)
    p_plan.add_argument("--state-dir", type=Path, default=None)
    p_plan.add_argument("--environment-id", required=True)
    p_plan.add_argument("--hostname-suffix", default="-test3")
    p_plan.add_argument("--repo", action="append", required=True, help="NAME=PATH (e.g. RootedOps=/home/rootedops/RootedOps)")
    p_plan.add_argument("--sg-appsmith-sha256", default=None)
    p_plan.add_argument("--backup-receipt", type=Path, default=None)
    p_plan.add_argument("--recovery-bundle", type=Path, default=None)
    p_plan.add_argument("--commerce-profile", type=Path, default=None, help="Explicit commerce_release.py target profile JSON")
    p_plan.add_argument("--isolated-target", default="", help="Optional isolated target declaration path for C.6 workers")
    p_plan.add_argument("--python", dest="commerce_python", type=Path, default=None, help="Commerce virtualenv python path")
    p_plan.add_argument("--runtime-user", default=None, help="Non-root deployment/runtime user")
    p_plan.add_argument("--systemd-dir", type=Path, default=None)
    p_plan.add_argument("--run-dir", type=Path, default=None)
    p_plan.add_argument("--woo-zip", type=Path, default=None)
    p_plan.add_argument("--woo-sha256", default=None)
    p_plan.add_argument("--skip-woo", action="store_true")
    p_plan.add_argument("--sg-admin-email", default=None)
    p_plan.add_argument("--sg-admin-first-name", default="Test3")
    p_plan.add_argument("--sg-admin-last-name", default="Admin")
    p_plan.add_argument("--only-component", action="append", default=None,
                        help="Plan only this component and its prerequisites (repeatable); default is every component")
    p_plan.add_argument("--sg-container", default=None,
                        help="SignatureGate PostgreSQL container, when not reached through the deployment's compose file")
    p_plan.add_argument("--sg-n8n-container", default=None,
                        help="n8n container running SignatureGate workflows; adds the signaturegate-n8n component")
    p_plan.add_argument("--sg-n8n-mapping", type=Path, default=None,
                        help="Private JSON mapping of installed workflow IDs and credential bindings")
    p_plan.add_argument("--existing-installation", action="store_true",
                        help="In-place upgrade of an installation with no receipt.json: identify its containers read-only")
    p_plan.add_argument("--sg-n8n-restart", action="store_true",
                        help="Allow restarting n8n where publication changes need it (n8n before 3)")
    p_plan.add_argument("--sg-from", default=None, help="Installed SignatureGate release; checked against the live schema")
    p_plan.add_argument("--sg-maintenance-window", default=None,
                        help="Approved window reference; authorizes stopping SignatureGate writers for a migration")
    p_plan.add_argument("--sg-resume", choices=("auto", "hold"), default="auto",
                        help="Resume writers after verification (auto) or keep them stopped until released (hold)")
    p_plan.add_argument("--sg-drain-seconds", type=int, default=None, help="Drain timeout (default 120)")
    p_plan.add_argument("--exclusive-stock-owner", default="scoped:rootedops-stock-publisher")
    p_plan.add_argument("--allow-dirty-repos", action="store_true")
    p_plan.add_argument("--include-github-broker", action="store_true",
                        help="Include optional GitHub App credential broker (#317) verification component")
    p_plan.add_argument("--github-broker-config", type=Path, default=None)
    p_plan.add_argument("--github-broker-state-dir", type=Path, default=None)
    p_plan.add_argument("--github-broker-run-dir", type=Path, default=None)
    p_plan.add_argument("--github-broker-synthetic", action="store_true")

    p_apply = sub.add_parser("apply", help="Apply or safely resume a sealed deployment plan")
    p_apply.add_argument("plan_path", type=Path)
    p_apply.add_argument("--state-dir", type=Path, default=None)
    p_apply.add_argument("--repo", action="append", default=None, help="Optional NAME=PATH override (must match sealed SHA)")

    p_verify = sub.add_parser("verify", help="Independent read-only verification of a sealed deployment plan")
    p_verify.add_argument("plan_path", type=Path)
    p_verify.add_argument("--state-dir", type=Path, default=None)
    p_verify.add_argument("--repo", action="append", default=None)

    p_act = sub.add_parser("activate", help="Explicitly activate a single applied component with reviewed policy SHA-256")
    p_act.add_argument("plan_path", type=Path)
    p_act.add_argument("--state-dir", type=Path, default=None)
    p_act.add_argument("--repo", action="append", default=None)
    p_act.add_argument("--component", required=True)
    p_act.add_argument("--policy-sha256", required=True)
    p_act.add_argument("--authorize", action="store_true")
    p_act.add_argument("--allow-isolated-policy", action="store_true")

    p_fence = sub.add_parser("fence", help="Fence/rollback all planned components and clear activation ownership")
    p_fence.add_argument("plan_path", type=Path)
    p_fence.add_argument("--state-dir", type=Path, default=None)
    p_fence.add_argument("--repo", action="append", default=None)
    p_fence.add_argument("--reason", required=True)

    args = parser.parse_args(argv)
    try:
        if args.action == "plan":
            repos = _parse_kv_pairs(args.repo)
            state_dir = (args.state_dir or (args.deployment.resolve() / "deployment-state")).resolve()
            binding, opts = _prepare_runtime_binding(
                mode=args.mode,
                deployment_dir=args.deployment,
                state_dir=state_dir,
                repos=repos,
                commerce_profile=args.commerce_profile,
                isolated_target=args.isolated_target,
                commerce_python=args.commerce_python,
                runtime_user=args.runtime_user,
                systemd_dir=args.systemd_dir,
                run_dir=args.run_dir,
                woo_zip=args.woo_zip,
                woo_sha256=args.woo_sha256,
                skip_woo=args.skip_woo,
                sg_admin_email=args.sg_admin_email,
                sg_admin_first_name=args.sg_admin_first_name if args.sg_admin_email else None,
                sg_admin_last_name=args.sg_admin_last_name if args.sg_admin_email else None,
                include_github_broker=args.include_github_broker,
                github_broker_config=args.github_broker_config,
                github_broker_state_dir=args.github_broker_state_dir,
                github_broker_run_dir=args.github_broker_run_dir,
                github_broker_synthetic=args.github_broker_synthetic,
                sg_container=args.sg_container,
                sg_from=args.sg_from,
                sg_n8n_container=args.sg_n8n_container,
                sg_n8n_mapping=args.sg_n8n_mapping,
                sg_maintenance_window=args.sg_maintenance_window,
                sg_resume=args.sg_resume,
                sg_drain_seconds=args.sg_drain_seconds,
                sg_n8n_restart=args.sg_n8n_restart,
                existing_installation=args.existing_installation,
            )
            components = build_default_components(
                repos=repos,
                deployment_dir=args.deployment.resolve(),
                state_dir=state_dir,
                mode=args.mode,
                runtime_binding=binding,
            )
            orch = DeploymentOrchestrator(
                components=components,
                state_dir=state_dir,
                allow_dirty_repos=args.allow_dirty_repos,
            )
            sg_prov = {"export_sha256": args.sg_appsmith_sha256} if args.sg_appsmith_sha256 else None
            plan_doc = orch.plan(
                mode=args.mode,
                deployment_dir=args.deployment,
                environment_id=args.environment_id,
                hostname_suffix=args.hostname_suffix,
                repos=repos,
                sg_appsmith_provenance=sg_prov,
                backup_receipt=args.backup_receipt,
                recovery_bundle=args.recovery_bundle,
                options=opts,
                exclusive_stock_owner=args.exclusive_stock_owner,
                runtime_binding=binding,
                only_components=args.only_component,
            )
            print(json.dumps(plan_doc, indent=2, sort_keys=True))
            return 0

        plan_doc = read_private_json(args.plan_path)
        verify_plan_seal(plan_doc)
        rb = plan_doc.get("runtime_binding") or {}
        repos = _parse_kv_pairs(args.repo) if args.repo else {k: Path(v).resolve() for k, v in (rb.get("repo_paths") or {}).items()}
        if not repos:
            raise OrchestratorError("missing_repository", "No repository paths sealed in plan or passed via --repo")
        deployment_dir = Path(plan_doc["target"]["deployment_dir"]).resolve()
        state_dir = (args.state_dir or (deployment_dir / "deployment-state")).resolve()
        opts = _options_from_binding(rb)
        components = build_default_components(
            repos=repos,
            deployment_dir=deployment_dir,
            state_dir=state_dir,
            mode=plan_doc["mode"],
            runtime_binding=rb,
        )
        orch = DeploymentOrchestrator(components=components, state_dir=state_dir)
        if args.action == "apply":
            res = orch.apply(plan_doc, repos=repos, options=opts)
        elif args.action == "verify":
            res = orch.verify(plan_doc, repos=repos, options=opts)
        elif args.action == "activate":
            res = orch.activate(
                plan_doc,
                component_id=args.component,
                policy_sha256=args.policy_sha256,
                authorize=args.authorize,
                repos=repos,
                allow_isolated_policy_activation=args.allow_isolated_policy,
                options=opts,
            )
        elif args.action == "fence":
            res = orch.fence_or_rollback(plan_doc, reason=args.reason, repos=repos, options=opts)
        else:
            raise OrchestratorError("unsupported_action", str(args.action))
        print(json.dumps(res, indent=2, sort_keys=True))
        return 0 if res.get("ok", True) else 1
    except (OrchestratorError, ComponentContractError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
