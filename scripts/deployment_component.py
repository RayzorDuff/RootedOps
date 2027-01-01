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
        merged_extra: dict[str, Any] = {}
        for key in (
            "profile_sha256",
            "require_reviewed_plan",
            "reviewed_preflight",
            "require_internal_components",
            "drain_timeout_seconds",
            "require_systemd_quiescence",
        ):
            if key in ctx.options:
                merged_extra[key] = ctx.options[key]
        if extra:
            merged_extra.update(extra)
        payload = {
            "interface_version": COMPONENT_INTERFACE_VERSION,
            "operation": op,
            "mode": ctx.mode,
            "plan_sha256": ctx.plan_sha256,
            "deployment_dir": str(ctx.deployment_dir),
            "target": ctx.target,
            "revisions": ctx.revisions,
            "extra": merged_extra,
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


def build_commerce_profile(
    deployment_dir: Path,
    *,
    mode: str,
    isolated_target: str = "",
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Derive an explicit target-bound commerce_release.py profile from deployment metadata.

    Never inherits production hostnames, database names, or production order policy paths
    when targeting an isolated fresh-install or recovery deployment.
    """
    dep = Path(deployment_dir).resolve()
    env: dict[str, str] = {}
    env_path = dep / ".env"
    if env_path.is_file():
        import clean_install_apps as apps

        env = apps.read_dotenv(env_path)
    receipt: dict[str, Any] = {}
    receipt_path = dep / "receipt.json"
    if receipt_path.is_file():
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    hosts = receipt.get("hosts") or {}
    is_isolated = mode in ("fresh-install", "full-data-recovery") or receipt.get("mode") == "isolated-full-test"

    if is_isolated:
        erp_site = hosts.get("erpnext") or env.get("ERPNEXT_SITE_NAME") or "erp-test3.dankmushrooms.net"
        wp_host = hosts.get("dank-wordpress") or "shop-test3.dankmushrooms.net"
        profile: dict[str, Any] = {
            "mp_container": "rootedops-full-test-mushroomprocess-bridge-postgres-1",
            "mp_database": env.get("MP_BRIDGE_DB_NAME") or "mushroomprocess_test",
            "mp_owner": env.get("MP_BRIDGE_DB_USER") or "mushroomprocess_test",
            "mp_shipping_worker_login": "nologin",
            "erp_backend": "rootedops-full-test-erpnext-backend-1",
            "erp_site": erp_site,
            "wordpress_container": "dank-store-test-dank-wordpress-1",
            "wordpress_url": f"https://{wp_host}/",
            "inbox_container": "",
            "inbox_database": "",
            "receiver_config": "",
            "n8n_container": "rootedops-full-test-n8n-1",
            "isolated_target": isolated_target,
            "mp_host": "",
        }
    else:
        erp_site = hosts.get("erpnext") or env.get("ERPNEXT_SITE_NAME") or "erp.danks.store"
        wp_host = hosts.get("dank-wordpress") or "dankmushrooms.net"
        profile = {
            "mp_container": "mushroomprocess-bridge-postgres",
            "mp_database": env.get("MP_BRIDGE_DB_NAME") or "mushroomprocess_bridge",
            "mp_owner": env.get("MP_BRIDGE_DB_USER") or "",
            "mp_shipping_worker_login": "reviewed_direct_login",
            "erp_backend": "erpnext-backend",
            "erp_site": erp_site,
            "wordpress_container": "dank-store-test-dank-wordpress-1",
            "wordpress_url": f"https://{wp_host}/",
            "inbox_container": "rootedops-customer-pilot-db",
            "inbox_database": "commerce_test",
            "receiver_config": "/etc/rootedops/commerce-order-operator.json",
            "n8n_container": "n8n",
            "isolated_target": isolated_target,
            "mp_host": "",
        }
    if overrides:
        profile.update(overrides)
    return profile


def build_commerce_release_adapter(
    *,
    rootedops_repo: Path,
    mp_repo: Path,
    dotenv_path: Path,
    profile_path: Path,
    state_dir: Path,
    commerce_python: Path,
    runtime_user: str,
    systemd_dir: Path,
    run_dir: Path,
    runner=subprocess.run,
) -> DeploymentComponent:
    """Create the v1 CliComponentAdapter binding C.6 scripts/commerce_release.py to the exact target."""
    script_path = Path(rootedops_repo).resolve() / "scripts/commerce_release.py"
    descriptor = ComponentDescriptor(
        component_id="commerce-release",
        component_version="1.0.0",
        owner="c6-commerce",
        required_repos={"RootedOps": "pinned", "MushroomProcess": "pinned"},
        supported_modes=SUPPORTED_MODES,
        prerequisites=("core-compose", "mushroomprocess-db", "wordpress-woo"),
        quiescence_required=("commerce-writers", "n8n-catalog-workflows"),
        external_credentials=("WOO_CATALOG_CONSUMER_KEY", "ERP_AUTHORIZATION"),
        authorization_required=True,
        exclusive_ownership_group="stock-publisher",
        exclusive_owner_id="scoped:rootedops-stock-publisher",
        available=script_path.is_file(),
    )
    if not script_path.is_file():
        return UnavailableRequiredComponent(
            descriptor,
            reason=f"Missing C.6 commerce release component script: {script_path}",
        )
    command_prefix = [
        sys.executable,
        "-B",
        str(script_path),
        "--component-interface",
        "--repo",
        str(Path(rootedops_repo).resolve()),
        "--mp-repo",
        str(Path(mp_repo).resolve()),
        "--dotenv",
        str(Path(dotenv_path).resolve()),
        "--profile",
        str(Path(profile_path).resolve()),
        "--state-dir",
        str(Path(state_dir).resolve() / "commerce-release"),
        "--python",
        str(Path(commerce_python)),
        "--runtime-user",
        str(runtime_user),
        "--systemd-dir",
        str(Path(systemd_dir).resolve()),
        "--run-dir",
        str(Path(run_dir).resolve()),
    ]
    return CliComponentAdapter(descriptor, command_prefix=command_prefix, runner=runner)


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

    def __init__(self, *, docker_cmd: list[str] | None = None, runner=subprocess.run):
        self.docker_cmd = docker_cmd or ["sudo", "docker"]
        self.runner = runner

    def _observe(self, ctx: ExecutionContext) -> ComponentResult:
        """Identify an installation that has no receipt, read-only, and refuse if it changed since review.

        Nothing is written that recovery tooling could mistake for a receipt.
        """
        database = ctx.options.get("sg_container")
        if not database:
            return ComponentResult(ok=False, status="missing_container",
                                   error="An installation without a receipt needs --sg-container")
        n8n = ctx.options.get("sg_n8n_container")
        observed = {}
        for name in [database] + ([n8n] if n8n and n8n != "none" else []):
            result = self.runner(self.docker_cmd + ["inspect", "--type", "container", name],
                                 capture_output=True, text=True, check=False)
            if result.returncode:
                return ComponentResult(ok=False, status="container_not_found", error=f"No container named {name}")
            # Only identity fields: the rest of inspect output holds secrets.
            info = json.loads(result.stdout)[0]
            if not info["State"]["Running"]:
                return ComponentResult(ok=False, status="container_not_running", error=f"{name} is not running")
            observed[name] = {"id": info["Id"], "image": info["Image"],
                              "volumes": sorted(m.get("Name") or m.get("Source", "") for m in info.get("Mounts") or [])}
        reviewed = (ctx.options.get("reviewed_preflight") or {}).get("installation")
        if reviewed and reviewed != observed:
            return ComponentResult(ok=False, status="installation_changed",
                                   error="The containers differ from the reviewed plan; plan again")
        return ComponentResult(ok=True, status="verified", state_digest=canonical_digest(observed),
                               evidence={"installation": observed},
                               readback={"installation": sorted(observed)})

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
            if ctx.mode == "in-place-upgrade" and ctx.options.get("existing_installation"):
                return self._observe(ctx)
            return ComponentResult(
                ok=False, status="missing_receipt",
                error=f"Missing deployment receipt: {self._receipt_path(ctx)}. For an installation that "
                      "host_recovery.py did not prepare, plan with --existing-installation")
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
        if (ctx.mode == "in-place-upgrade" and ctx.options.get("existing_installation")
                and not self._receipt_path(ctx).is_file()):
            return self._observe(ctx)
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
        import clean_install_apps as apps

        if ctx.mode == "fresh-install" and not (ctx.deployment_dir / "startup-receipt.json").is_file() and not ctx.options.get("mp_container"):
            rebuild = apps.resolve_mp_rebuild_plan(self._mp_repo(ctx))
            req_ops = (
                [
                    *apps.mp_role_operations(self._mp_repo(ctx)),
                    "schema/pgsql/operations/066_shipping_verify_roles.sql",
                    "schema/pgsql/operations/074_catalog_verify_roles.sql",
                ]
                if ctx.options.get("mp_provision_roles", True)
                else []
            )
            all_files = apps.collect_sql_with_includes(self._mp_repo(ctx), [*rebuild, *req_ops])
            return ComponentResult(
                ok=True,
                status="awaiting_core_bootstrap",
                state_digest=canonical_digest({"mode": ctx.mode, "manifest_files": len(rebuild), "bundled": len(all_files)}),
                changes=["mp-init"],
                readback={"state": "awaiting_core_bootstrap", "manifest_files": len(rebuild), "bundled_files": len(all_files)},
            )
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
            if ctx.mode in ("in-place-upgrade", "full-data-recovery"):
                return ComponentResult(
                    ok=True,
                    status="delegated_to_commerce_release",
                    state_digest=info["state_digest"],
                    readback={**info, "delegated_to": "commerce-release"},
                    next_action="C.6 commerce-release component applies forward MushroomProcess migrations and role verification.",
                )
            return ComponentResult(
                ok=False,
                status="needs_forward_migration",
                state_digest=info["state_digest"],
                readback=info,
                error="Fresh-install target MushroomProcess DB is partially migrated; inspect before proceeding.",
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
        if info["state"] == "initialized":
            return ComponentResult(ok=True, status="initialized", state_digest=info["state_digest"], readback=info)
        if info["state"] == "needs_forward_migration" and ctx.mode in ("in-place-upgrade", "full-data-recovery"):
            return ComponentResult(
                ok=True,
                status="delegated_to_commerce_release",
                state_digest=info["state_digest"],
                readback={**info, "delegated_to": "commerce-release"},
            )
        return ComponentResult(
            ok=False,
            status=info["state"],
            state_digest=info["state_digest"],
            readback=info,
            error=info["reason"],
        )

    def reconcile(self, ctx: ExecutionContext, prior_receipt: dict[str, Any] | None) -> ComponentResult:
        if (
            prior_receipt
            and prior_receipt.get("status") == "completed"
            and (prior_receipt.get("readback") or {}).get("delegated_to") == "commerce-release"
        ):
            live = self.verify(ctx)
            if live.ok and live.status == "initialized":
                return ComponentResult(
                    ok=True,
                    status="complete-verified",
                    state_digest=live.state_digest,
                    readback=live.readback,
                    evidence=live.evidence,
                )
        return super().reconcile(ctx, prior_receipt)


class SignatureGateDbComponent(DeploymentComponent):
    """Empty initialization through clean_install_apps; existing data through the project runner.

    When the pinned SignatureGate provides a planning contract, the state of an
    existing database comes from its live report, never from table presence.
    Older revisions keep the inspection-only behavior and cannot migrate.
    """

    descriptor = ComponentDescriptor(
        component_id="signaturegate-db",
        component_version="1.1.0",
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

    def _target(self, ctx: ExecutionContext):
        import signaturegate_database as sg

        env_path = ctx.deployment_dir / ".env"
        values: dict[str, str] = {}
        if env_path.is_file():
            from deployment_orchestrator import read_dotenv_literal

            values = read_dotenv_literal(env_path)
        return sg.Target(
            self._sg_repo(ctx),
            database=values.get("SIG_DB_NAME") or "signaturegate",
            container=ctx.options.get("sg_container") or sg.CONTAINER,
            app_role=values.get("SIG_DB_USER") or None,
            docker_cmd=self.docker_cmd,
            runner=self.runner,
        )

    def _fence(self, ctx: ExecutionContext):
        import signaturegate_fence as fencing

        target = self._target(ctx)
        return fencing.Fence(
            ctx.state_dir, container=target.container, database=target.database,
            n8n_container=ctx.options.get("sg_n8n_container"),
            workflows_dir=self._sg_repo(ctx) / "n8n/workflows", mapping=ctx.options.get("sg_n8n_mapping"),
            docker_cmd=self.docker_cmd, runner=self.runner,
            drain_seconds=float(ctx.options.get("sg_drain_seconds") or 120),
            n8n_restart=bool(ctx.options.get("sg_n8n_restart")),
        )

    @staticmethod
    def _releases_writers(ctx: ExecutionContext) -> bool:
        """This stage resumes writers unless asked to hold them or a later workflow stage will."""
        return ctx.options.get("sg_resume") != "hold" and "signaturegate-n8n" not in ctx.options.get("planned_components", ())

    def _finish(self, ctx: ExecutionContext, result: ComponentResult) -> ComponentResult:
        """After a verified database: resume writers, or say why they stay stopped."""
        fence = self._fence(ctx)
        if not result.ok or fence.record() is None:
            return result
        if self._releases_writers(ctx):
            result.evidence = {**result.evidence, "writers": fence.release()}
        else:
            result.evidence = {**result.evidence, "writers": {"fenced": True}}
            if ctx.options.get("sg_resume") == "hold":
                result.manual_actions = [{
                    "action": f"Writers stay stopped. Resume with: python3 scripts/signaturegate_fence.py release --state-dir {ctx.state_dir}",
                    "location": "operator",
                }]
        return result

    def _refused(self, status: str, info: dict[str, Any], error: str) -> ComponentResult:
        return ComponentResult(ok=False, status=status, state_digest=info.get("state_digest", ""), readback=info, error=error)

    @staticmethod
    def _summary(report: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """Stable identity of the observed state, and a readback without per-run noise."""
        readback = {
            key: report.get(key)
            for key in ("status", "source_release", "target_release", "database", "registry_sha256",
                        "pending_count", "deferred_count", "pending_is_complete", "blockers")
        }
        digest = canonical_digest({k: readback[k] for k in ("status", "target_release", "database", "registry_sha256")})
        return digest, readback

    def _existing_preflight(self, ctx: ExecutionContext) -> ComponentResult:
        import signaturegate_database as sg

        report = self._target(ctx).report("plan", source=ctx.options.get("sg_from"))
        digest, readback = self._summary(report)
        if not report["ok"]:
            return ComponentResult(
                ok=False, status="blocked", state_digest=digest, readback=readback,
                error="; ".join(report["blockers"][:10]),
                next_action="Reconcile on a protected restored copy; see SignatureGate docs/UPGRADING.md.",
            )
        files = [m["path"] for m in sg.waiting(report)]
        leftover = self._fence(ctx).record() is not None
        if not files:
            return ComponentResult(ok=True, status="unchanged", state_digest=digest, readback=readback, evidence=report,
                                   changes=["resume-writers"] if leftover else [])
        window = ctx.options.get("sg_maintenance_window")
        if not window or not ctx.options.get("sg_n8n_container"):
            return ComponentResult(
                ok=False, status="maintenance_window_required", state_digest=digest, readback=readback,
                changes=files,
                error=(f"SignatureGate {report['source_release']} -> {report['target_release']} has pending "
                       f"migrations ({', '.join(files)}). Applying stops SignatureGate writers: plan again with "
                       "--sg-maintenance-window REFERENCE and --sg-n8n-container NAME (or 'none' without n8n)."),
            )
        try:
            writers = self._fence(ctx).inspect()
        except Exception as exc:  # planning must not promise a fence it cannot build
            return ComponentResult(ok=False, status="fence_unavailable", state_digest=digest, readback=readback,
                                   error=f"SignatureGate writers cannot be inspected: {exc}")
        if writers["n8n_restart_required"] and not ctx.options.get("sg_n8n_restart"):
            return ComponentResult(
                ok=False, status="n8n_restart_required", state_digest=digest, readback=readback, changes=files,
                error=("This n8n applies publication changes only after a restart. Plan again with "
                       "--sg-n8n-restart to allow restarting n8n inside the approved window."))
        return ComponentResult(
            ok=True, status="needs_forward_migration", state_digest=digest, readback={**readback, "writers": writers},
            changes=files, evidence=report,
        )

    def preflight(self, ctx: ExecutionContext) -> ComponentResult:
        import clean_install_apps as apps

        if ctx.mode == "fresh-install" and not (ctx.deployment_dir / "startup-receipt.json").is_file() and not ctx.options.get("sg_container"):
            req = ["db/schema.sql", "db/seeds/organization_terminology.sql"]
            if ctx.options.get("sg_admin_email"):
                req.append("db/bootstrap_directory_manager.sql")
            all_files = apps.collect_sql_with_includes(self._sg_repo(ctx), req)
            return ComponentResult(
                ok=True,
                status="awaiting_core_bootstrap",
                state_digest=canonical_digest({"mode": ctx.mode, "bundled": all_files}),
                changes=["sg-init"],
                readback={"state": "awaiting_core_bootstrap", "bundled_files": all_files},
            )
        import signaturegate_database as sg

        info = self._inspect(ctx)
        state = info["state"]
        if state == "partial_or_unknown":
            return self._refused(state, info, info["reason"])
        if state == "empty":
            if ctx.mode == "fresh-install":
                return ComponentResult(ok=True, status="new", state_digest=info["state_digest"], changes=["sg-init"], readback=info)
            return self._refused(state, info, f"{ctx.mode} refuses an empty SignatureGate database.")
        if sg.supports_reports(self._sg_repo(ctx)):
            return self._existing_preflight(ctx)
        if state == "initialized":
            return ComponentResult(ok=True, status="unchanged", state_digest=info["state_digest"], readback=info)
        return self._refused(state, info, info["reason"])

    def apply(self, ctx: ExecutionContext) -> ComponentResult:
        import clean_install_apps as apps
        import signaturegate_database as sg

        info = self._inspect(ctx)
        reports = sg.supports_reports(self._sg_repo(ctx))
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
            post = self.verify(ctx)
            return ComponentResult(
                ok=post.ok,
                status="initialized" if post.ok else post.status,
                state_digest=post.state_digest,
                changes=["sg-init"],
                readback=post.readback,
                evidence=res,
                error=post.error,
            )
        if info["state"] in ("empty", "partial_or_unknown"):
            return self._refused(info["state"], info, info["reason"])
        if not reports:
            if info["state"] == "initialized":
                return ComponentResult(ok=True, status="unchanged", state_digest=info["state_digest"], readback=info)
            return self._refused(info["state"], info, info["reason"])

        reviewed = ctx.options.get("reviewed_preflight")
        if not reviewed:
            return self._refused("unreviewed", info, "No reviewed SignatureGate plan is sealed for this apply.")
        target = self._target(ctx)
        live = target.report("plan", source=reviewed["source_release"])
        digest, readback = self._summary(live)
        if not live["ok"]:
            return ComponentResult(ok=False, status="blocked", state_digest=digest, readback=readback,
                                   error="; ".join(live["blockers"][:10]))
        drift = sg.review_drift(reviewed, live)
        if drift:
            return ComponentResult(ok=False, status="plan_drift", state_digest=digest, readback=readback,
                                   error=f"SignatureGate {drift}; regenerate the plan.")
        if not sg.waiting(live):
            return self._finish(ctx, ComponentResult(ok=True, status="unchanged", state_digest=digest, readback=readback))
        window = ctx.options.get("sg_maintenance_window")
        if not window or not ctx.options.get("sg_n8n_container"):
            return ComponentResult(ok=False, status="maintenance_window_required", state_digest=digest, readback=readback,
                                   error="The sealed plan does not authorize stopping SignatureGate writers.")
        try:
            self._fence(ctx).engage(f"{window} plan:{ctx.plan_sha256[:16]}")
        except Exception as exc:
            return ComponentResult(
                ok=False, status="writers_not_drained", state_digest=digest, readback=readback,
                error=f"SignatureGate writers could not be fenced and drained: {exc}",
                next_action=("Writers may remain fenced; nothing was migrated. Resume the same plan, or release with "
                             f"python3 scripts/signaturegate_fence.py release --state-dir {ctx.state_dir}"),
            )
        dump = target.dump(ctx.state_dir / "signaturegate-backups")
        done = target.report(
            "apply", source=reviewed["source_release"],
            extra=("--backup-evidence", str(dump), "--maintenance-reference",
                   f"{window} plan:{ctx.plan_sha256[:16]}"),
        )
        digest, readback = self._summary(done)
        evidence = {"backup_file": str(dump), "backup_sha256": done.get("backup_sha256"),
                    "applied": done.get("applied", []), "revision": done.get("revision")}
        return self._finish(ctx, ComponentResult(
            ok=done["ok"], status="migrated" if done["ok"] else "blocked", state_digest=digest,
            changes=done.get("applied", []), readback=readback, evidence=evidence,
            error=None if done["ok"] else "; ".join(done["blockers"][:10]),
            next_action="" if done["ok"] else "Writers stay fenced; inspect the report, then resume the same plan.",
        ))

    def reconcile(self, ctx: ExecutionContext, prior_receipt: dict[str, Any] | None) -> ComponentResult:
        # Writers left stopped must be resumed even when the schema already verifies.
        # An unfinished stage is left to the ordinary resume path.
        unfinished = (prior_receipt or {}).get("status") not in (None, "completed")
        if not unfinished and self._releases_writers(ctx) and self._fence(ctx).record() is not None:
            return ComponentResult(ok=True, status="pending")
        # A completed stage of an earlier plan describes an earlier release; a newer
        # reviewed plan starts from the live state instead of calling that drift.
        if (
            prior_receipt
            and prior_receipt.get("status") == "completed"
            and prior_receipt.get("plan_sha256") != ctx.plan_sha256
        ):
            prior_receipt = None
        return super().reconcile(ctx, prior_receipt)

    def verify(self, ctx: ExecutionContext) -> ComponentResult:
        import signaturegate_database as sg

        info = self._inspect(ctx)
        if info["state"] in ("empty", "partial_or_unknown") or not sg.supports_reports(self._sg_repo(ctx)):
            ok = info["state"] == "initialized"
            return ComponentResult(ok=ok, status=info["state"], state_digest=info["state_digest"], readback=info, error=None if ok else info["reason"])
        reviewed = ctx.options.get("reviewed_preflight") or {}
        report = self._target(ctx).report("verify", source=reviewed.get("source_release") or ctx.options.get("sg_from"))
        digest, readback = self._summary(report)
        ok, error = report["ok"], None if report["ok"] else "; ".join(report["blockers"][:10])
        # An independent verification must not call a deployment complete while writers are stopped.
        if ok and not ctx.options.get("during_apply") and self._fence(ctx).record() is not None:
            ok, error = False, "The schema is current but SignatureGate writers are still fenced."
        return ComponentResult(
            ok=ok, status="initialized" if ok else "writers_fenced" if report["ok"] else "needs_forward_migration",
            state_digest=digest, readback=readback, error=error,
        )

    def rollback_or_fence(self, ctx: ExecutionContext, reason: str) -> ComponentResult:
        if not ctx.options.get("sg_maintenance_window"):
            return super().rollback_or_fence(ctx, reason)
        writers = self._fence(ctx).engage(f"deploy-fence: {reason}")
        return ComponentResult(ok=True, status="fenced", readback={"reason": reason, "writers": writers})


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
            manual_actions=self._manual_actions(ctx, res["manual_actions"]),
            error="; ".join(res["problems"]) if res["problems"] else None,
        )

    @staticmethod
    def _manual_actions(ctx: ExecutionContext, actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """An existing SignatureGate application is updated through Git, never by importing a new one."""
        if ctx.mode != "in-place-upgrade":
            return actions
        publish = {
            "id": "appsmith-ce-sg-git-deploy",
            "reason": "Appsmith CE has no qualified automated publication of a Git-connected application.",
            "action": "In the existing SignatureGate application, Pull the approved SignatureGate-Appsmith revision. "
                      "Pull publishes immediately. Do not import the packaged JSON.",
            "verification": "Published commit equals the approved revision; application URL, page IDs, "
                            "permissions and datasource bindings are unchanged.",
        }
        return [publish if a.get("id") == "appsmith-ce-sg-import" else a for a in actions]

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
        workflow_ids = list(authorization.get("workflow_ids") or ("RoCatOutcomes001", "RoCatMetadata001", "RoCatRequests001", "RoTaxMeta0000001"))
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
        args = ["unpublish", "--workflow-id", "RoCatRequests001", "--workflow-id", "RoCatMetadata001",
                "--workflow-id", "RoTaxMeta0000001", "--workflow-id", "RoCatOutcomes001"]
        data = self._run_installer(ctx, args)
        return ComponentResult(
            ok=bool(data.get("ok", True)),
            status="fenced",
            state_digest=canonical_digest(data),
            readback={"reason": reason, "unpublish": data},
        )


class SignatureGateWorkflowsComponent(DeploymentComponent):
    """Updates the installed SignatureGate workflows through the shared n8n installer (#303).

    IDs, credential bindings, webhook IDs and publication state belong to the installation
    and are preserved. Nothing that was unpublished becomes published.
    """

    descriptor = ComponentDescriptor(
        component_id="signaturegate-n8n",
        component_version="1.0.0",
        owner="recovery",
        required_repos={"SignatureGate": "pinned", "RootedOps": "pinned"},
        supported_modes=("in-place-upgrade",),
        prerequisites=("signaturegate-db",),
        quiescence_required=("signaturegate-writers",),
    )

    def __init__(self, *, docker_cmd: list[str] | None = None, runner=subprocess.run):
        self.docker_cmd = docker_cmd or ["sudo", "docker"]
        self.runner = runner

    def _installer(self, ctx: ExecutionContext, command: str) -> dict[str, Any]:
        args = [sys.executable, str(ctx.repos["RootedOps"] / "scripts/install_n8n_workflows.py"), command,
                "--container", str(ctx.options["sg_n8n_container"]),
                "--project-workflows", str(ctx.repos["SignatureGate"] / "n8n/workflows"),
                "--state-dir", str(ctx.state_dir / "signaturegate-n8n"),
                "--backup-dir", str(ctx.state_dir / "signaturegate-n8n/rollback")]
        if ctx.options.get("sg_n8n_mapping"):
            args += ["--mapping", str(ctx.options["sg_n8n_mapping"])]
        if ctx.options.get("sg_n8n_restart"):
            args.append("--restart-n8n")
        if self.docker_cmd[0] == "sudo":
            args.append("--sudo-docker")
        proc = self.runner(args, capture_output=True, check=False)
        out = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else (proc.stdout or "")
        try:
            report = json.loads(out)
        except ValueError:
            raise ComponentContractError(f"n8n installer returned no report (exit {proc.returncode})") from None
        assert_sanitized(report)
        return report

    @staticmethod
    def _result(report: dict[str, Any], status: str, **extra: Any) -> ComponentResult:
        managed = [w for w in report["workflows"] if w.get("action") != "absent"]
        state = [[w["id"], w.get("definition_sha256"), w.get("published")] for w in managed]
        problems = list(report.get("problems", [])) + [
            f"{w['id']}: {p}" for w in report["workflows"] for p in w.get("problems", [])]
        ok = bool(report.get("ok"))
        return ComponentResult(
            ok=ok, status=status if ok else "blocked", state_digest=canonical_digest(state),
            readback={"n8n_version": report.get("n8n_version"),
                      "n8n_restart_required": report.get("n8n_restart_required"),
                      "workflows": [{k: w.get(k) for k in ("id", "action", "published")} for w in report["workflows"]]},
            error=None if ok else "; ".join(problems[:10]) or "n8n installer refused", **extra)

    def preflight(self, ctx: ExecutionContext) -> ComponentResult:
        report = self._installer(ctx, "plan")
        changes = [w["id"] for w in report["workflows"] if w.get("action") in ("update", "create")]
        return self._result(report, "planned" if changes else "unchanged", changes=changes, evidence=report)

    def apply(self, ctx: ExecutionContext) -> ComponentResult:
        reviewed = ctx.options.get("reviewed_preflight")
        if not reviewed:
            return ComponentResult(ok=False, status="unreviewed", error="No reviewed workflow plan is sealed.")
        live = self._installer(ctx, "plan")
        if not live["ok"]:
            return self._result(live, "blocked")
        approved = {(w["id"], w.get("definition_sha256")) for w in reviewed["workflows"]
                    if w.get("action") in ("update", "create")}
        extra = sorted(w["id"] for w in live["workflows"]
                       if w.get("action") in ("update", "create") and (w["id"], w["definition_sha256"]) not in approved)
        if extra:
            return ComponentResult(ok=False, status="plan_drift",
                                   error=f"Unreviewed workflow changes: {', '.join(extra)}; regenerate the plan.")
        done = self._installer(ctx, "install")
        changed = [w["id"] for w in done["workflows"] if w.get("imported")]
        result = self._result(done, "installed", changes=changed, evidence=done,
                              next_action="" if done["ok"] else "Resume the same plan; publication state is recorded.")
        if result.ok and ctx.options.get("sg_resume") != "hold":
            fence = self._fence(ctx)
            if fence is not None and fence.record() is not None:
                writers = fence.release(updated=tuple(changed))
                # The recorded state must describe the resumed installation, not the fenced one.
                result = self._result(self._installer(ctx, "plan"), "installed", changes=changed,
                                      evidence={**done, "writers": writers})
        return result

    def _fence(self, ctx: ExecutionContext):
        import signaturegate_fence as fencing

        if not (ctx.state_dir / fencing.RECORD).is_file():
            return None
        return fencing.from_record(ctx.state_dir, runner=self.runner)

    def verify(self, ctx: ExecutionContext) -> ComponentResult:
        report = self._installer(ctx, "plan")
        pending = [w["id"] for w in report["workflows"] if w.get("action") in ("update", "create")]
        unpublished = (ctx.state_dir / "signaturegate-n8n/republish.json").is_file()
        result = self._result(report, "verified")
        if result.ok and (pending or unpublished):
            result.ok, result.status = False, "incomplete"
            result.error = "Workflows await update or publication: " + (", ".join(pending) or "recorded publication")
        return result

    def reconcile(self, ctx: ExecutionContext, prior_receipt: dict[str, Any] | None) -> ComponentResult:
        unfinished = (prior_receipt or {}).get("status") not in (None, "completed")
        if not unfinished and ctx.options.get("sg_resume") != "hold" and self._fence(ctx) is not None:
            return ComponentResult(ok=True, status="pending")
        if prior_receipt and prior_receipt.get("status") == "completed" and prior_receipt.get("plan_sha256") != ctx.plan_sha256:
            prior_receipt = None
        return super().reconcile(ctx, prior_receipt)


class GitHubBrokerComponent(DeploymentComponent):
    """Optional GitHub App credential broker (#317 / PR #328) recovery & verification component.

    Missing external GitHub App credentials never block unrelated clean-host installations:
    absent broker configuration reports ``status='unconfigured'`` cleanly. When configured
    (live or synthetic fixture), verifies permissions, private key integrity, and strict
    post-restore exclusion of stale tokens, active assignments, personal gh OAuth, and SSH fallback.
    """

    descriptor = ComponentDescriptor(
        component_id="github-app-broker",
        component_version="1.0.0",
        owner="recovery",
        required_repos={"RootedOps": "pinned"},
        supported_modes=("fresh-install", "in-place-upgrade", "full-data-recovery"),
        prerequisites=("core-compose",),
        quiescence_required=("github-app-broker",),
        external_credentials=("GITHUB_APP_PRIVATE_KEY",),
        authorization_required=True,
        manual_interventions=(
            {
                "step": "github-app-broker-secret",
                "action": "Provision the GitHub App private key from the operator secret store (root:root 0600), verify rootedops-github health, and import non-secret repository policy if enabling broker authentication.",
            },
        ),
    )

    def __init__(self, *, runner=subprocess.run):
        self.runner = runner

    def _paths(self, ctx: ExecutionContext) -> tuple[Path, Path, Path, Path, bool]:
        import github_broker_recovery as gbr

        repo = ctx.repos.get("RootedOps") or Path(__file__).resolve().parents[1]
        cfg = Path(ctx.options.get("github_broker_config") or gbr.DEFAULT_CONFIG_PATH)
        state = Path(ctx.options.get("github_broker_state_dir") or gbr.DEFAULT_STATE_DIR)
        run = Path(ctx.options.get("github_broker_run_dir") or gbr.DEFAULT_RUN_DIR)
        synthetic = bool(ctx.options.get("github_broker_synthetic", False))
        return repo, cfg, state, run, synthetic

    def preflight(self, ctx: ExecutionContext) -> ComponentResult:
        import github_broker_recovery as gbr

        repo, cfg, state, run, synthetic = self._paths(ctx)
        rep = gbr.verify_broker(
            repo_root=repo,
            config_path=cfg,
            state_dir=state,
            run_dir=run,
            after_restore=(ctx.mode == "full-data-recovery"),
            synthetic=synthetic,
            worker_homes=[Path(p) for p in (ctx.options.get("github_broker_worker_homes") or ())],
            managed_workspaces=[Path(p) for p in (ctx.options.get("github_broker_workspaces") or ())],
            runner=self.runner,
        )
        return ComponentResult(
            ok=bool(rep["ok"]),
            status=rep["status"],
            state_digest=rep.get("state_digest") or canonical_digest(rep),
            readback=rep,
            manual_actions=list(self.descriptor.manual_interventions) if rep["status"] == "unconfigured" else [],
            error=None if rep["ok"] else rep.get("error") or "; ".join(rep.get("problems") or []),
        )

    def _installed(self, ctx: ExecutionContext) -> dict[str, Any]:
        import github_broker_recovery as gbr

        repo = self._paths(ctx)[0]
        return gbr.verify_installed(repo, Path(ctx.options.get("github_broker_install_root") or "/"))

    def apply(self, ctx: ExecutionContext) -> ComponentResult:
        # Installs files through the existing installer. Never creates or copies private keys, never starts or
        # enables the service and never restores assignments.
        repo, _, _, _, synthetic = self._paths(ctx)
        res = self.preflight(ctx)
        if synthetic or not res.ok:
            return res
        changes: list[str] = []
        if not self._installed(ctx)["ok"]:
            root = str(ctx.options.get("github_broker_install_root") or "")
            script = str(repo / "scripts/install_omnigent_github_broker.sh")
            command = ["env", f"DESTDIR={root}", "bash", script] if root else ["sudo", "bash", script]
            done = self.runner(command, capture_output=True, text=True, check=False)
            if done.returncode != 0 or not self._installed(ctx)["ok"]:
                return ComponentResult(ok=False, status="install_failed", readback=self._installed(ctx),
                                       error="the broker installer did not produce the pinned installation")
            changes.append("installed broker files from the pinned checkout (service not started)")
        return ComponentResult(ok=True, status=res.status, state_digest=res.state_digest, changes=changes,
                               readback=res.readback, manual_actions=res.manual_actions)

    def verify(self, ctx: ExecutionContext) -> ComponentResult:
        res = self.preflight(ctx)
        if self._paths(ctx)[4] or not res.ok:
            return res
        installed = self._installed(ctx)
        if not installed["ok"]:
            return ComponentResult(ok=False, status="install_required", readback=installed,
                                   error="; ".join(installed["problems"]))
        return res

    def activate(self, ctx: ExecutionContext, authorization: dict[str, Any]) -> ComponentResult:
        import github_broker_recovery as gbr

        repo, cfg, state, run, synthetic = self._paths(ctx)
        if not authorization.get("authorized"):
            return ComponentResult(ok=False, status="denied", error="Explicit operator authorization required")
        src = gbr.broker_source_status(repo)
        if not synthetic and not src["broker_source_present"]:
            return ComponentResult(ok=False, status="broker_source_missing", readback={"source_status": src},
                                   error="the pinned checkout lacks the GitHub App broker source files")
        rep = gbr.verify_broker(
            repo_root=repo,
            config_path=cfg,
            state_dir=state,
            run_dir=run,
            after_restore=(ctx.mode == "full-data-recovery"),
            synthetic=synthetic,
            check_live_health=not synthetic,
            runner=self.runner,
        )
        if rep["status"] == "unconfigured":
            return ComponentResult(ok=False, status="unconfigured", readback=rep,
                                   manual_actions=list(self.descriptor.manual_interventions),
                                   error="the broker is not configured; there is nothing to activate")
        problems = list(rep.get("problems") or [])
        if not synthetic:
            problems += self._installed(ctx)["problems"]
            for home in ctx.options.get("github_broker_worker_homes") or ():
                problems += gbr.verify_worker_host(Path(home))["problems"]
        ok = bool(rep["ok"]) and not problems
        return ComponentResult(
            ok=ok,
            status="activated" if ok else "activation_blocked",
            state_digest=rep.get("state_digest") or canonical_digest(rep),
            readback=rep,
            error=None if ok else "; ".join(problems) or rep.get("error"),
        )

    def rollback_or_fence(self, ctx: ExecutionContext, reason: str) -> ComponentResult:
        """Stop the broker, which revokes its tokens. Report failure unless both are established."""
        _, _, _, run, synthetic = self._paths(ctx)
        unit = "rootedops-github-broker.service"
        stopped = False
        if not synthetic:
            res = self.runner(["sudo", "systemctl", "disable", "--now", unit],
                              capture_output=True, text=True, check=False)
            stopped = res.returncode == 0
            if not stopped:
                probe = self.runner(["systemctl", "show", "-p", "LoadState", "--value", unit],
                                    capture_output=True, text=True, check=False)
                stopped = probe.returncode == 0 and probe.stdout.strip() == "not-found"
        tokens_file = run / "tokens.json"
        outstanding: str | None = None
        tokens_removed = False
        if synthetic or stopped:
            try:
                if tokens_file.exists():
                    if json.loads(tokens_file.read_text(encoding="utf-8") or "null"):
                        outstanding = "tokens_not_confirmed_revoked"
                    else:
                        tokens_file.unlink()
                        tokens_removed = True
            except (OSError, ValueError):
                outstanding = "token_list_unreadable"
        else:
            outstanding = "service_not_stopped"
        readback = {"reason": reason, "service_stopped": stopped, "tokens_removed": tokens_removed,
                    "synthetic": synthetic, "outstanding": outstanding}
        return ComponentResult(
            ok=outstanding is None, status="fenced" if outstanding is None else "fence_incomplete",
            state_digest=canonical_digest(readback), readback=readback,
            error=outstanding and f"{outstanding}: the token list is retained; start the broker to retry "
                                  "revocation, or wait one hour for GitHub to expire the tokens")
