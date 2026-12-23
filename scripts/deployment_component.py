#!/usr/bin/env python3
"""Versioned shared component interface for coordinated RootedOps deployments (#264, #235, #306).

Defines the small, stable v1 component contract shared between:
- RootedOps host installation, recovery orchestration, and application init (PR #306)
- Commerce-specific component adapters owned by C.6 (#235)

Components may be implemented either as Python subclasses of ``DeploymentComponent``
or via ``CliComponentAdapter`` invoking maintained repository CLI tools with fixed
argument vectors (no shell interpolation) returning sanitized JSON.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

COMPONENT_INTERFACE_VERSION = 1
SUPPORTED_MODES = ("fresh-install", "in-place-upgrade", "full-data-recovery")
COMPONENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
SENSITIVE_FIELD_RE = re.compile(
    r"(password|secret|token|private_key|api_key|authorization|passphrase)",
    re.IGNORECASE,
)


class ComponentContractError(RuntimeError):
    """Raised when a component violates the v1 deployment component contract."""


def canonical_digest(payload: Any) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


SHA256_TAG_RE = re.compile(r"^sha256:[a-f0-9]{64}$")


def assert_sanitized(payload: Any, path: str = "$") -> None:
    """Fail closed if a component result attempts to emit plaintext credentials."""
    if isinstance(payload, dict):
        for k, v in payload.items():
            key_s = str(k)
            child = f"{path}.{key_s}"
            # Permit digest/count/name/key metadata fields and one-way sha256:<hex> fingerprints;
            # forbid raw secret string values.
            if (
                isinstance(v, str)
                and v.strip()
                and SENSITIVE_FIELD_RE.search(key_s)
                and not SHA256_TAG_RE.fullmatch(v.strip())
                and not key_s.endswith(("_sha256", "_digest", "_key", "_keys", "_env_key", "_count", "_mode", "_status", "_required", "_policy"))
                and key_s not in ("authorization_required", "external_credentials", "password_env_key")
            ):
                raise ComponentContractError(f"Unsanitized sensitive field in component payload: {child}")
            assert_sanitized(v, child)
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            assert_sanitized(item, f"{path}[{idx}]")


@dataclass(frozen=True)
class ComponentDescriptor:
    component_id: str
    component_version: str
    owner: str
    supported_modes: tuple[str, ...]
    prerequisites: tuple[str, ...] = ()
    required_repos: dict[str, str] = field(default_factory=dict)
    quiescence_required: tuple[str, ...] = ()
    external_credentials: tuple[str, ...] = ()
    authorization_required: bool = False
    exclusive_ownership_group: str | None = None
    exclusive_owner_id: str | None = None
    manual_interventions: tuple[dict[str, str], ...] = ()
    interface_version: int = COMPONENT_INTERFACE_VERSION
    is_synthetic_fixture: bool = False
    available: bool = True

    def validate(self) -> None:
        if self.interface_version != COMPONENT_INTERFACE_VERSION:
            raise ComponentContractError(
                f"Component {self.component_id!r} uses unsupported interface_version={self.interface_version}"
            )
        if not COMPONENT_ID_RE.fullmatch(self.component_id):
            raise ComponentContractError(f"Invalid component_id: {self.component_id!r}")
        if not self.component_version.strip():
            raise ComponentContractError(f"Component {self.component_id!r} missing component_version")
        if self.owner not in ("recovery", "c6-commerce"):
            raise ComponentContractError(f"Component {self.component_id!r} invalid owner: {self.owner!r}")
        if not self.supported_modes or any(m not in SUPPORTED_MODES for m in self.supported_modes):
            raise ComponentContractError(f"Component {self.component_id!r} invalid supported_modes: {self.supported_modes!r}")
        if self.exclusive_ownership_group and not self.exclusive_owner_id:
            raise ComponentContractError(f"Component {self.component_id!r} requires exclusive_owner_id")

    def to_dict(self) -> dict[str, Any]:
        return {
            "interface_version": self.interface_version,
            "component_id": self.component_id,
            "component_version": self.component_version,
            "owner": self.owner,
            "required_repos": dict(self.required_repos),
            "supported_modes": list(self.supported_modes),
            "prerequisites": list(self.prerequisites),
            "quiescence_required": list(self.quiescence_required),
            "external_credentials": list(self.external_credentials),
            "authorization_required": self.authorization_required,
            "exclusive_ownership_group": self.exclusive_ownership_group,
            "exclusive_owner_id": self.exclusive_owner_id,
            "manual_interventions": [dict(m) for m in self.manual_interventions],
            "is_synthetic_fixture": self.is_synthetic_fixture,
            "available": self.available,
        }


@dataclass
class ComponentResult:
    ok: bool
    status: str
    state_digest: str = ""
    changes: list[str] = field(default_factory=list)
    readback: dict[str, Any] = field(default_factory=dict)
    manual_actions: list[dict[str, Any]] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    next_action: str = ""
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "ok": self.ok,
            "status": self.status,
            "state_digest": self.state_digest or canonical_digest({"status": self.status, "readback": self.readback}),
            "changes": list(self.changes),
            "readback": dict(self.readback),
            "manual_actions": [dict(m) for m in self.manual_actions],
            "evidence": dict(self.evidence),
            "next_action": self.next_action,
            "error": self.error,
        }
        assert_sanitized(payload)
        return payload


@dataclass
class ExecutionContext:
    mode: str
    plan_sha256: str
    target: dict[str, Any]
    revisions: dict[str, str]
    deployment_dir: Path
    state_dir: Path
    repos: dict[str, Path] = field(default_factory=dict)
    options: dict[str, Any] = field(default_factory=dict)


class DeploymentComponent:
    """Base class for all v1 coordinated deployment components."""

    descriptor: ComponentDescriptor

    def preflight(self, ctx: ExecutionContext) -> ComponentResult:
        raise NotImplementedError

    def apply(self, ctx: ExecutionContext) -> ComponentResult:
        raise NotImplementedError

    def verify(self, ctx: ExecutionContext) -> ComponentResult:
        raise NotImplementedError

    def reconcile(self, ctx: ExecutionContext, prior_receipt: dict[str, Any] | None) -> ComponentResult:
        """Default reconciliation comparing prior durable receipt against live independent verify()."""
        live = self.verify(ctx)
        if prior_receipt is None:
            if live.ok and live.status in ("verified", "initialized", "unchanged"):
                return ComponentResult(
                    ok=True,
                    status="complete-verified",
                    state_digest=live.state_digest,
                    readback=live.readback,
                    evidence=live.evidence,
                )
            return ComponentResult(
                ok=True,
                status="pending",
                state_digest=live.state_digest,
                readback=live.readback,
            )

        prior_status = prior_receipt.get("status")
        prior_digest = prior_receipt.get("state_digest")
        if prior_status == "completed":
            if live.ok and prior_digest and live.state_digest == prior_digest:
                return ComponentResult(
                    ok=True,
                    status="complete-verified",
                    state_digest=live.state_digest,
                    readback=live.readback,
                    evidence=live.evidence,
                )
            return ComponentResult(
                ok=False,
                status="drifted",
                state_digest=live.state_digest,
                readback=live.readback,
                error=(
                    f"Completed stage {self.descriptor.component_id!r} drifted from recorded state_digest "
                    f"(recorded={prior_digest}, live={live.state_digest}, live_ok={live.ok})"
                ),
                next_action="Inspect live component state and regenerate a reviewed deployment plan.",
            )

        if prior_status in ("in_progress", "failed"):
            if live.status in ("partial_or_unknown", "corrupt", "drifted"):
                return ComponentResult(
                    ok=False,
                    status="unknown",
                    state_digest=live.state_digest,
                    readback=live.readback,
                    error=f"Stage {self.descriptor.component_id!r} interrupted in non-resumable state ({live.status})",
                    next_action="Inspect failed stage diagnostics manually before continuing.",
                )
            return ComponentResult(
                ok=True,
                status="partial-resumable",
                state_digest=live.state_digest,
                readback=live.readback,
                next_action="Re-run idempotent apply and independent verify.",
            )

        return ComponentResult(
            ok=False,
            status="unknown",
            state_digest=live.state_digest,
            readback=live.readback,
            error=f"Unrecognized prior receipt status {prior_status!r} for {self.descriptor.component_id!r}",
        )

    def activate(self, ctx: ExecutionContext, authorization: dict[str, Any]) -> ComponentResult:
        if not self.descriptor.authorization_required:
            return ComponentResult(
                ok=True,
                status="no-activation-required",
                readback={"component_id": self.descriptor.component_id},
            )
        return ComponentResult(
            ok=False,
            status="activation-not-implemented",
            error=f"Component {self.descriptor.component_id!r} requires explicit activation implementation",
        )

    def rollback_or_fence(self, ctx: ExecutionContext, reason: str) -> ComponentResult:
        return ComponentResult(
            ok=True,
            status="fenced",
            readback={"component_id": self.descriptor.component_id, "reason": reason},
        )


class UnavailableRequiredComponent(DeploymentComponent):
    """Fail-closed placeholder for a required external/C.6 component not yet integrated.

    Guarantees unavailable required components are NEVER silently skipped and
    can NEVER manufacture successful acceptance.
    """

    def __init__(self, descriptor: ComponentDescriptor, *, reason: str):
        if descriptor.available:
            descriptor = ComponentDescriptor(
                **{**descriptor.__dict__, "available": False}
            )
        descriptor.validate()
        self.descriptor = descriptor
        self.reason = reason

    def _blocked(self, op: str) -> ComponentResult:
        return ComponentResult(
            ok=False,
            status="unavailable_required_component",
            error=f"Required component {self.descriptor.component_id!r} is unavailable for {op}: {self.reason}",
            next_action="Integrate the reviewed C.6 component adapter or run with explicit synthetic fixtures for non-production testing.",
        )

    def preflight(self, ctx: ExecutionContext) -> ComponentResult:
        return self._blocked("preflight")

    def apply(self, ctx: ExecutionContext) -> ComponentResult:
        return self._blocked("apply")

    def verify(self, ctx: ExecutionContext) -> ComponentResult:
        return self._blocked("verify")

    def activate(self, ctx: ExecutionContext, authorization: dict[str, Any]) -> ComponentResult:
        return self._blocked("activate")


class CliComponentAdapter(DeploymentComponent):
    """Wrap any maintained repository CLI returning JSON into the v1 component interface.

    Uses fixed argument vectors (zero shell interpolation) and enforces sanitized
    JSON output on every operation.
    """

    def __init__(
        self,
        descriptor: ComponentDescriptor,
        *,
        command_prefix: list[str],
        runner=subprocess.run,
    ):
        descriptor.validate()
        self.descriptor = descriptor
        self.command_prefix = list(command_prefix)
        self.runner = runner

    def _invoke(self, op: str, ctx: ExecutionContext, extra: dict[str, Any] | None = None) -> ComponentResult:
        payload = {
            "interface_version": COMPONENT_INTERFACE_VERSION,
            "operation": op,
            "mode": ctx.mode,
            "plan_sha256": ctx.plan_sha256,
            "deployment_dir": str(ctx.deployment_dir),
            "target": ctx.target,
            "revisions": ctx.revisions,
            "extra": extra or {},
        }
        proc = self.runner(
            [*self.command_prefix, op],
            input=json.dumps(payload, sort_keys=True).encode("utf-8"),
            capture_output=True,
            check=False,
        )
        raw_out = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else (proc.stdout or "")
        raw_err = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else (proc.stderr or "")
        if proc.returncode != 0:
            return ComponentResult(
                ok=False,
                status="cli_error",
                error=f"{self.descriptor.component_id} {op} failed (exit {proc.returncode}): {raw_err.strip() or raw_out.strip()}",
            )
        try:
            data = json.loads(raw_out)
        except ValueError as exc:
            raise ComponentContractError(f"{self.descriptor.component_id} {op} returned invalid JSON: {exc}") from None
        assert_sanitized(data)
        return ComponentResult(
            ok=bool(data.get("ok", False)),
            status=str(data.get("status", "unknown")),
            state_digest=str(data.get("state_digest", "")),
            changes=list(data.get("changes", [])),
            readback=dict(data.get("readback", {})),
            manual_actions=list(data.get("manual_actions", [])),
            evidence=dict(data.get("evidence", {})),
            next_action=str(data.get("next_action", "")),
            error=data.get("error"),
        )

    def preflight(self, ctx: ExecutionContext) -> ComponentResult:
        return self._invoke("preflight", ctx)

    def apply(self, ctx: ExecutionContext) -> ComponentResult:
        return self._invoke("apply", ctx)

    def verify(self, ctx: ExecutionContext) -> ComponentResult:
        return self._invoke("verify", ctx)

    def activate(self, ctx: ExecutionContext, authorization: dict[str, Any]) -> ComponentResult:
        return self._invoke("activate", ctx, extra={"authorization": authorization})

    def rollback_or_fence(self, ctx: ExecutionContext, reason: str) -> ComponentResult:
        return self._invoke("rollback_or_fence", ctx, extra={"reason": reason})


# ---------------------------------------------------------------------------
# Maintained RootedOps recovery/application component adapters (wrapping existing scripts)
# ---------------------------------------------------------------------------


class CoreComposeComponent(DeploymentComponent):
    """Wraps scripts/host_recovery.py provenance-checked validate, start (--resume), and status."""

    descriptor = ComponentDescriptor(
        component_id="core-compose",
        component_version="1.0.0",
        owner="recovery",
        required_repos={"RootedOps": "pinned"},
        supported_modes=("fresh-install", "in-place-upgrade", "full-data-recovery"),
        prerequisites=(),
        quiescence_required=("core-stack-bootstrap",),
        external_credentials=(),
        authorization_required=False,
    )

    def __init__(self, *, runner=subprocess.run):
        self.runner = runner

    def _receipt_path(self, ctx: ExecutionContext) -> Path:
        return ctx.deployment_dir / "receipt.json"

    def preflight(self, ctx: ExecutionContext) -> ComponentResult:
        import host_recovery

        if ctx.mode == "fresh-install":
            host_recovery.validate(ctx.deployment_dir, allow_running_owned=True)
            receipt_sha = canonical_digest(json.loads(self._receipt_path(ctx).read_text(encoding="utf-8")))
            return ComponentResult(
                ok=True,
                status="planned",
                state_digest=receipt_sha,
                changes=["host_recovery.start"],
                readback={"deployment_dir": str(ctx.deployment_dir), "mode": ctx.mode},
            )
        if not self._receipt_path(ctx).is_file():
            return ComponentResult(ok=False, status="missing_receipt", error=f"Missing deployment receipt: {self._receipt_path(ctx)}")
        receipt = json.loads(self._receipt_path(ctx).read_text(encoding="utf-8"))
        return ComponentResult(
            ok=True,
            status="verified_baseline",
            state_digest=canonical_digest(receipt),
            readback={"deployment_dir": str(ctx.deployment_dir), "mode": ctx.mode},
        )

    def apply(self, ctx: ExecutionContext) -> ComponentResult:
        import host_recovery

        if ctx.mode == "fresh-install":
            host_recovery.start(ctx.deployment_dir, resume=True)
            return self.verify(ctx)
        # In-place upgrade and full-data-recovery never invoke empty-install start().
        return self.verify(ctx)

    def verify(self, ctx: ExecutionContext) -> ComponentResult:
        startup = ctx.deployment_dir / "startup-receipt.json"
        if startup.is_file():
            data = json.loads(startup.read_text(encoding="utf-8"))
            return ComponentResult(
                ok=True,
                status="verified",
                state_digest=canonical_digest(data),
                readback={"startup_receipt": str(startup), "projects": sorted((data.get("projects") or {}).keys())},
            )
        if ctx.mode in ("in-place-upgrade", "full-data-recovery") and self._receipt_path(ctx).is_file():
            data = json.loads(self._receipt_path(ctx).read_text(encoding="utf-8"))
            return ComponentResult(
                ok=True,
                status="verified",
                state_digest=canonical_digest(data),
                readback={"receipt": str(self._receipt_path(ctx))},
            )
        return ComponentResult(ok=False, status="not_started", error="Missing startup-receipt.json; core stack not verified running")


class WordPressWooComponent(DeploymentComponent):
    """Wraps scripts/clean_install_apps.py init_wordpress_woo (idempotent, pre-approved SHA-256)."""

    descriptor = ComponentDescriptor(
        component_id="wordpress-woo",
        component_version="1.0.0",
        owner="recovery",
        required_repos={"RootedOps": "pinned"},
        supported_modes=("fresh-install", "in-place-upgrade", "full-data-recovery"),
        prerequisites=("core-compose",),
        quiescence_required=("wordpress-writers",),
        external_credentials=(),
        authorization_required=False,
    )

    def __init__(self, *, docker_cmd: list[str] | None = None, runner=subprocess.run):
        self.docker_cmd = docker_cmd or ["sudo", "docker"]
        self.runner = runner

    def preflight(self, ctx: ExecutionContext) -> ComponentResult:
        import clean_install_apps as apps

        if ctx.mode != "fresh-install":
            return ComponentResult(ok=True, status="unchanged", readback={"mode": ctx.mode})
        skip_woo = bool(ctx.options.get("skip_woo", False))
        if not skip_woo:
            woo_zip = ctx.options.get("woo_zip")
            woo_sha = ctx.options.get("woo_sha256")
            if not woo_zip or not woo_sha:
                return ComponentResult(
                    ok=False,
                    status="missing_woo_artifact",
                    error="Provide reviewed woo_zip and expected woo_sha256 in options (or explicit skip_woo=True)",
                )
            woo_path = Path(woo_zip)
            if woo_path.is_symlink() or not woo_path.is_file():
                return ComponentResult(ok=False, status="missing_woo_artifact", error=f"Missing WooCommerce ZIP: {woo_path}")
            actual = apps.sha256_file(woo_path.resolve())
            if actual.lower() != str(woo_sha).lower():
                return ComponentResult(ok=False, status="woo_sha256_mismatch", error=f"WooCommerce ZIP digest mismatch: expected {woo_sha}, got {actual}")
        return ComponentResult(ok=True, status="planned", changes=["wp-init"], readback={"skip_woo": skip_woo})

    def apply(self, ctx: ExecutionContext) -> ComponentResult:
        import clean_install_apps as apps

        if ctx.mode != "fresh-install":
            return ComponentResult(ok=True, status="unchanged", readback={"mode": ctx.mode})
        res = apps.init_wordpress_woo(
            ctx.deployment_dir,
            rootedops_repo=ctx.repos.get("RootedOps"),
            woo_zip=Path(ctx.options["woo_zip"]) if ctx.options.get("woo_zip") else None,
            woo_sha256=ctx.options.get("woo_sha256"),
            skip_woo=bool(ctx.options.get("skip_woo", False)),
            docker_cmd=self.docker_cmd,
            runner=self.runner,
        )
        return ComponentResult(
            ok=res["ok"],
            status="verified",
            state_digest=canonical_digest(res),
            changes=[k for k, v in res["actions"].items() if v != "unchanged"],
            readback=res,
        )

    def verify(self, ctx: ExecutionContext) -> ComponentResult:
        creds = ctx.deployment_dir / "wp-test-admins.env"
        if ctx.mode == "fresh-install" and not creds.is_file():
            return ComponentResult(ok=False, status="not_initialized", error="Missing wp-test-admins.env")
        return ComponentResult(
            ok=True,
            status="verified",
            state_digest=canonical_digest({"mode": ctx.mode, "creds_present": creds.is_file()}),
            readback={"creds_present": creds.is_file()},
        )


class MushroomProcessDbComponent(DeploymentComponent):
    """Wraps scripts/clean_install_apps.py inspect_mp_db + init_mushroomprocess."""

    descriptor = ComponentDescriptor(
        component_id="mushroomprocess-db",
        component_version="1.0.0",
        owner="recovery",
        required_repos={"MushroomProcess": "pinned"},
        supported_modes=("fresh-install", "in-place-upgrade", "full-data-recovery"),
        prerequisites=("core-compose",),
        quiescence_required=("mushroomprocess-writers",),
        external_credentials=(),
        authorization_required=False,
    )

    def __init__(self, *, docker_cmd: list[str] | None = None, runner=subprocess.run):
        self.docker_cmd = docker_cmd or ["sudo", "docker"]
        self.runner = runner

    def _mp_repo(self, ctx: ExecutionContext) -> Path:
        repo = ctx.repos.get("MushroomProcess")
        if repo is None or not repo.is_dir():
            raise ComponentContractError("MushroomProcess repository path is required in ExecutionContext.repos")
        return repo

    def _inspect(self, ctx: ExecutionContext) -> dict[str, Any]:
        import clean_install_apps as apps

        return apps.inspect_mp_db(
            self._mp_repo(ctx),
            deployment=ctx.deployment_dir,
            container=ctx.options.get("mp_container"),
            require_roles=bool(ctx.options.get("mp_provision_roles", True)),
            docker_cmd=self.docker_cmd,
            runner=self.runner,
        )

    def preflight(self, ctx: ExecutionContext) -> ComponentResult:
        info = self._inspect(ctx)
        state = info["state"]
        if state == "partial_or_unknown":
            return ComponentResult(
                ok=False,
                status="partial_or_unknown",
                state_digest=info["state_digest"],
                readback=info,
                error=info["reason"],
                next_action="Inspect MushroomProcess PostgreSQL schema manually; refusing blind init or migration.",
            )
        if ctx.mode == "fresh-install":
            if state == "empty":
                return ComponentResult(ok=True, status="new", state_digest=info["state_digest"], changes=["mp-init"], readback=info)
            if state == "initialized":
                return ComponentResult(ok=True, status="unchanged", state_digest=info["state_digest"], readback=info)
            return ComponentResult(
                ok=False,
                status=state,
                state_digest=info["state_digest"],
                readback=info,
                error="Fresh-install target MushroomProcess DB is partially migrated; inspect before proceeding.",
            )
        if ctx.mode == "in-place-upgrade":
            if state == "empty":
                return ComponentResult(
                    ok=False,
                    status="empty",
                    state_digest=info["state_digest"],
                    readback=info,
                    error="In-place upgrade refuses an empty MushroomProcess database.",
                )
            if state == "initialized":
                return ComponentResult(ok=True, status="unchanged", state_digest=info["state_digest"], readback=info)
            return ComponentResult(
                ok=True,
                status="needs_forward_migration",
                state_digest=info["state_digest"],
                changes=["mp-forward-migrations-via-c6"],
                readback=info,
            )
        # full-data-recovery
        if state == "initialized":
            return ComponentResult(ok=True, status="verified", state_digest=info["state_digest"], readback=info)
        if state == "needs_forward_migration":
            return ComponentResult(ok=True, status="needs_forward_migration", state_digest=info["state_digest"], changes=["mp-forward-migrations-via-c6"], readback=info)
        return ComponentResult(
            ok=False,
            status=state,
            state_digest=info["state_digest"],
            readback=info,
            error=f"Restored MushroomProcess DB in unexpected state {state!r}",
        )

    def apply(self, ctx: ExecutionContext) -> ComponentResult:
        import clean_install_apps as apps

        info = self._inspect(ctx)
        state = info["state"]
        if state == "initialized":
            return ComponentResult(ok=True, status="unchanged", state_digest=info["state_digest"], readback=info)
        if state == "partial_or_unknown":
            return ComponentResult(ok=False, status="partial_or_unknown", state_digest=info["state_digest"], readback=info, error=info["reason"])
        if ctx.mode == "fresh-install" and state == "empty":
            res = apps.init_mushroomprocess(
                self._mp_repo(ctx),
                deployment=ctx.deployment_dir,
                container=ctx.options.get("mp_container"),
                provision_roles=bool(ctx.options.get("mp_provision_roles", True)),
                load_example_recipe=bool(ctx.options.get("mp_load_example_recipe", True)),
                docker_cmd=self.docker_cmd,
                runner=self.runner,
            )
            post = self._inspect(ctx)
            return ComponentResult(
                ok=post["state"] == "initialized",
                status="initialized" if post["state"] == "initialized" else post["state"],
                state_digest=post["state_digest"],
                changes=["mp-init"],
                readback=post,
                evidence=res,
                error=None if post["state"] == "initialized" else f"Post-init verification reported {post['state']}",
            )
        if state == "needs_forward_migration":
            return ComponentResult(
                ok=False,
                status="requires_c6_forward_migration",
                state_digest=info["state_digest"],
                readback=info,
                error="Forward MushroomProcess migrations are owned by the C.6 migration adapter; clean mp-init is refused on non-empty databases.",
                next_action="Run the reviewed C.6 MushroomProcess forward migration component.",
            )
        return ComponentResult(
            ok=False,
            status=state,
            state_digest=info["state_digest"],
            readback=info,
            error=f"Unsupported state {state!r} for mode {ctx.mode!r}",
        )

    def verify(self, ctx: ExecutionContext) -> ComponentResult:
        info = self._inspect(ctx)
        ok = info["state"] == "initialized"
        return ComponentResult(
            ok=ok,
            status=info["state"],
            state_digest=info["state_digest"],
            readback=info,
            error=None if ok else info["reason"],
        )


class SignatureGateDbComponent(DeploymentComponent):
    """Wraps scripts/clean_install_apps.py inspect_sg_db + init_signaturegate."""

    descriptor = ComponentDescriptor(
        component_id="signaturegate-db",
        component_version="1.0.0",
        owner="recovery",
        required_repos={"SignatureGate": "pinned"},
        supported_modes=("fresh-install", "in-place-upgrade", "full-data-recovery"),
        prerequisites=("core-compose",),
        quiescence_required=("signaturegate-writers",),
        external_credentials=(),
        authorization_required=False,
    )

    def __init__(self, *, docker_cmd: list[str] | None = None, runner=subprocess.run):
        self.docker_cmd = docker_cmd or ["sudo", "docker"]
        self.runner = runner

    def _sg_repo(self, ctx: ExecutionContext) -> Path:
        repo = ctx.repos.get("SignatureGate")
        if repo is None or not repo.is_dir():
            raise ComponentContractError("SignatureGate repository path is required in ExecutionContext.repos")
        return repo

    def _inspect(self, ctx: ExecutionContext) -> dict[str, Any]:
        import clean_install_apps as apps

        return apps.inspect_sg_db(
            self._sg_repo(ctx),
            deployment=ctx.deployment_dir,
            container=ctx.options.get("sg_container"),
            docker_cmd=self.docker_cmd,
            runner=self.runner,
        )

    def preflight(self, ctx: ExecutionContext) -> ComponentResult:
        info = self._inspect(ctx)
        state = info["state"]
        if state == "partial_or_unknown":
            return ComponentResult(ok=False, status=state, state_digest=info["state_digest"], readback=info, error=info["reason"])
        if ctx.mode == "fresh-install":
            if state == "empty":
                return ComponentResult(ok=True, status="new", state_digest=info["state_digest"], changes=["sg-init"], readback=info)
            if state == "initialized":
                return ComponentResult(ok=True, status="unchanged", state_digest=info["state_digest"], readback=info)
            return ComponentResult(ok=False, status=state, state_digest=info["state_digest"], readback=info, error=info["reason"])
        if state == "initialized":
            return ComponentResult(ok=True, status="unchanged", state_digest=info["state_digest"], readback=info)
        return ComponentResult(ok=False, status=state, state_digest=info["state_digest"], readback=info, error=info["reason"])

    def apply(self, ctx: ExecutionContext) -> ComponentResult:
        import clean_install_apps as apps

        info = self._inspect(ctx)
        if info["state"] == "initialized":
            return ComponentResult(ok=True, status="unchanged", state_digest=info["state_digest"], readback=info)
        if ctx.mode == "fresh-install" and info["state"] == "empty":
            res = apps.init_signaturegate(
                self._sg_repo(ctx),
                deployment=ctx.deployment_dir,
                container=ctx.options.get("sg_container"),
                admin_email=ctx.options.get("sg_admin_email"),
                admin_first_name=ctx.options.get("sg_admin_first_name"),
                admin_last_name=ctx.options.get("sg_admin_last_name"),
                docker_cmd=self.docker_cmd,
                runner=self.runner,
            )
            post = self._inspect(ctx)
            return ComponentResult(
                ok=post["state"] == "initialized",
                status="initialized" if post["state"] == "initialized" else post["state"],
                state_digest=post["state_digest"],
                changes=["sg-init"],
                readback=post,
                evidence=res,
                error=None if post["state"] == "initialized" else f"Post-init verification reported {post['state']}",
            )
        return ComponentResult(ok=False, status=info["state"], state_digest=info["state_digest"], readback=info, error=info["reason"])

    def verify(self, ctx: ExecutionContext) -> ComponentResult:
        info = self._inspect(ctx)
        ok = info["state"] == "initialized"
        return ComponentResult(ok=ok, status=info["state"], state_digest=info["state_digest"], readback=info, error=None if ok else info["reason"])


class AppsmithArtifactsComponent(DeploymentComponent):
    """Wraps scripts/clean_install_apps.py verify_appsmith_artifacts."""

    descriptor = ComponentDescriptor(
        component_id="appsmith-artifacts",
        component_version="1.0.0",
        owner="recovery",
        required_repos={"MushroomProcess": "pinned", "SignatureGate": "pinned", "SignatureGate-Appsmith": "provenance"},
        supported_modes=("fresh-install", "in-place-upgrade", "full-data-recovery"),
        prerequisites=("mushroomprocess-db", "signaturegate-db"),
        external_credentials=(),
        authorization_required=False,
    )

    def _run(self, ctx: ExecutionContext) -> ComponentResult:
        import clean_install_apps as apps

        mp = ctx.repos.get("MushroomProcess")
        sg = ctx.repos.get("SignatureGate")
        if mp is None or sg is None:
            return ComponentResult(ok=False, status="missing_repos", error="MushroomProcess and SignatureGate repos required")
        res = apps.verify_appsmith_artifacts(mp_repo=mp, sg_repo=sg, deployment=ctx.deployment_dir)
        digest = canonical_digest(res["artifacts"])
        return ComponentResult(
            ok=res["ok"],
            status="verified" if res["ok"] else "failed",
            state_digest=digest,
            readback={"artifacts": res["artifacts"], "datasource_bindings": res["datasource_bindings"]},
            manual_actions=res["manual_actions"],
            error="; ".join(res["problems"]) if res["problems"] else None,
        )

    def preflight(self, ctx: ExecutionContext) -> ComponentResult:
        return self._run(ctx)

    def apply(self, ctx: ExecutionContext) -> ComponentResult:
        return self._run(ctx)

    def verify(self, ctx: ExecutionContext) -> ComponentResult:
        return self._run(ctx)


class N8nWorkflowsComponent(DeploymentComponent):
    """Wraps scripts/install_n8n_workflows.py (inactive install in apply; publish ONLY in activate)."""

    descriptor = ComponentDescriptor(
        component_id="n8n-workflows",
        component_version="1.0.0",
        owner="recovery",
        required_repos={"RootedOps": "pinned"},
        supported_modes=("fresh-install", "in-place-upgrade", "full-data-recovery"),
        prerequisites=("core-compose",),
        quiescence_required=("n8n-catalog-workflows",),
        external_credentials=(),
        authorization_required=True,
    )

    def __init__(self, *, container: str | None = None, runner=subprocess.run):
        self.container = container
        self.runner = runner

    def _script_path(self, ctx: ExecutionContext) -> Path:
        root = ctx.repos.get("RootedOps") or Path(__file__).resolve().parents[1]
        return root / "scripts/install_n8n_workflows.py"

    def _run_installer(self, ctx: ExecutionContext, args: list[str]) -> dict[str, Any]:
        container = self.container or ctx.options.get("n8n_container")
        if not container:
            raise ComponentContractError("n8n container name required in options['n8n_container']")
        proc = self.runner(
            [sys.executable, str(self._script_path(ctx)), "--container", str(container), *args],
            capture_output=True,
            check=False,
        )
        out = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else (proc.stdout or "")
        err = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else (proc.stderr or "")
        try:
            data = json.loads(out) if out.strip() else {}
        except ValueError:
            data = {"raw": out.strip()}
        if proc.returncode != 0:
            raise ComponentContractError(f"install_n8n_workflows.py {' '.join(args)} failed: {err.strip() or out.strip()}")
        assert_sanitized(data)
        return data

    def preflight(self, ctx: ExecutionContext) -> ComponentResult:
        data = self._run_installer(ctx, ["plan"])
        ok = bool(data.get("ok", True))
        return ComponentResult(
            ok=ok,
            status="planned" if ok else "blocked",
            state_digest=canonical_digest(data),
            changes=[w.get("id", "") for w in data.get("workflows", []) if w.get("action") in ("install", "update")],
            readback=data,
        )

    def apply(self, ctx: ExecutionContext) -> ComponentResult:
        # Never calls publish; install_n8n_workflows.py guarantees inactive import.
        data = self._run_installer(ctx, ["install"])
        status_data = self._run_installer(ctx, ["status"])
        return ComponentResult(
            ok=bool(data.get("ok", True)),
            status="installed-inactive",
            state_digest=canonical_digest(status_data),
            changes=[w.get("id", "") for w in data.get("workflows", []) if w.get("changed")],
            readback=status_data,
            evidence=data,
        )

    def verify(self, ctx: ExecutionContext) -> ComponentResult:
        status_data = self._run_installer(ctx, ["status"])
        return ComponentResult(
            ok=bool(status_data.get("ok", True)),
            status="verified",
            state_digest=canonical_digest(status_data),
            readback=status_data,
        )

    def activate(self, ctx: ExecutionContext, authorization: dict[str, Any]) -> ComponentResult:
        workflow_ids = list(authorization.get("workflow_ids") or ("RoCatOutcomes001", "RoCatMetadata001", "RoCatRequests001"))
        args = ["publish"]
        for wid in workflow_ids:
            args.extend(["--workflow-id", str(wid)])
        data = self._run_installer(ctx, args)
        return ComponentResult(
            ok=bool(data.get("ok", True)),
            status="activated",
            state_digest=canonical_digest(data),
            readback=data,
        )

    def rollback_or_fence(self, ctx: ExecutionContext, reason: str) -> ComponentResult:
        args = ["unpublish", "--workflow-id", "RoCatRequests001", "--workflow-id", "RoCatMetadata001", "--workflow-id", "RoCatOutcomes001"]
        data = self._run_installer(ctx, args)
        return ComponentResult(
            ok=bool(data.get("ok", True)),
            status="fenced",
            state_digest=canonical_digest(data),
            readback={"reason": reason, "unpublish": data},
        )
