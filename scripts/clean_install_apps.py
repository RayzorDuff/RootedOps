#!/usr/bin/env python3
"""Clean-install application initialization, DB inspection, preservation, and isolation checks.

Replaces fragile multi-stream shell pipelines with tested, single-stdin-stream
and secret-safe operations for:
- ``inspect-mp-db`` / ``inspect-sg-db``: Read-only 4-state PostgreSQL schema
  classification (``empty``, ``initialized``, ``needs_forward_migration``,
  ``partial_or_unknown``) derived from the repository's actual DDL/manifest
  rather than checking a single table.
- ``mp-init``: MushroomProcess manifest-ordered PostgreSQL schema bootstrap,
  relative ``\\ir`` include bundling, secret-safe restricted role provisioning
  (never passes role passwords in ``psql`` argv), and companion verification.
- ``sg-init``: SignatureGate empty-database guard, authoritative ``db/schema.sql``,
  terminology seeds, and optional initial Directory Manager bootstrap.
- ``wp-init``: Idempotent Dank Mushrooms & Rooted Psyche WordPress core setup,
  host-vs-container MU-plugin verification, and offline WooCommerce installation
  from a pre-approved SHA-256-verified ZIP mounted read-only directly into the
  ephemeral ``wp-cli`` container.
- ``appsmith-verify``: Canonical Appsmith export provenance/digest verification,
  embedded-secret scan, target-specific datasource binding plan, and explicit
  Community Edition manual action enumeration.
- ``audit-host``: Owner-aware pre-reimage inventory of repositories, linked
  worktrees (``.git`` files), dirty/unpushed/detached refs, and ``*.bundle``
  archives, failing closed on any git inspection error.
- ``preserve-verify``: Mac- and Linux-compatible off-host preservation receipt
  verifier checking every required checkout and bundle against source SHA-256
  hashes and proving actual ``git bundle`` restorability in a temp bare repo.
- ``audit-credentials``: Read-only verification that an isolated deployment has
  zero external credentials populated and all external integrations disabled,
  without printing any secret values.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shlex
import subprocess
import sys
import tarfile
import tempfile
from typing import Any

INCLUDE_RE = re.compile(r"^\s*\\ir?\s+([^\s;]+)", re.MULTILINE)
CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:(?:\"public\"|public)\.)?\"?([a-z_][a-z0-9_]*)\"?",
    re.IGNORECASE,
)
SHA256_RE = re.compile(r"^[a-fA-F0-9]{64}$")
SAFE_ROLE_RE = re.compile(r"^[a-z0-9_]+$")

SKIP_WALK_DIRS = frozenset({
    ".cache",
    ".local",
    ".npm",
    ".venv",
    ".shipping-venv",
    ".commerce-venv",
    "node_modules",
    "__pycache__",
})

MP_RESTRICTED_ROLES = (
    "mp_shipping_operator",
    "mp_shipping_print",
    "mp_shipping_worker",
    "mp_catalog_operator",
    "mp_catalog_worker",
)

OBSOLETE_SSH_KEY_MARKERS = (
    "codex-test3-recovery-2026-12-01",
)

EXPECTED_BLANK_EXTERNAL_KEYS = (
    "ECWID_STORE_ID",
    "ECWID_SECRET_TOKEN",
    "ECWID_CLIENT_SECRET",
    "CLOVER_MERCHANT_ID",
    "CLOVER_ACCESS_TOKEN",
    "AIRTABLE_API_TOKEN",
    "GIVEBUTTER_SIGNING_SECRET",
    "ERPNEXT_API_KEY",
    "ERPNEXT_API_SECRET",
    "DOCUMENSO_API_TOKEN",
    "NOCODB_API_TOKEN",
    "LISTMONK_API_TOKEN",
    "OPENROUTER_KEY",
    "GITHUB_MCP_TOKEN",
    "TYMESLOT_GOOGLE_CLIENT_ID",
    "TYMESLOT_GOOGLE_CLIENT_SECRET",
    "MAILFLOW_GOOGLE_CLIENT_ID",
    "MAILFLOW_GOOGLE_CLIENT_SECRET",
    "OMNIGENT_OIDC_CLIENT_ID",
    "OMNIGENT_OIDC_CLIENT_SECRET",
    "OMNIGENT_DEVICE_CLIENT_SECRET",
    "MP_SHIPPING_USPS_CLIENT_ID",
    "MP_SHIPPING_USPS_CLIENT_SECRET",
    "WOO_CATALOG_CONSUMER_KEY",
    "WOO_CATALOG_CONSUMER_SECRET",
    "COMMERCE_CATALOG_REQUESTS_TOKEN",
    "COMMERCE_CATALOG_METADATA_TOKEN",
    "RCLONE_REMOTE",
    "REMOTE_BACKUP_ROOT",
    "RCLONE_CONFIG_FILE",
)

EXPECTED_DISABLED_FLAGS = {
    "MP_SYNC_ECWID_ENABLED": "false",
    "MP_SYNC_SNAPSHOT_ENABLED": "false",
    "MP_SYNC_ERP_ENABLED": "false",
    "MP_SYNC_WOO_ENABLED": "false",
    "MP_WOO_RECURRING_CLI_ENABLED": "false",
    "MP_SHIPPING_USPS_ENABLED": "false",
    "MP_SHIPPING_USPS_PRODUCTION_AUTHORIZED": "false",
    "MP_SHIPPING_USPS_TRACKING_ENABLED": "false",
    "MP_SHIPPING_USPS_PICKUP_ENABLED": "false",
    "COMMERCE_EDITORIAL_ENABLED": "0",
    "COMMERCE_POSTAGE_ENABLED": "false",
    "COMMERCE_POSTAGE_AUTO_SUBMIT": "false",
    "DANK_WP_CUSTOMER_WEBHOOK_ENABLED": "0",
    "DANK_MP_WOO_ENABLED": "0",
    "DANK_MP_CASH_ENABLED": "0",
    "OMNIGENT_DEVICE_GRANT_ENABLED": "false",
    "TYMESLOT_ENABLE_GOOGLE_AUTH": "false",
}


class CleanInstallError(RuntimeError):
    """Raised when a clean-install precondition or execution check fails closed."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _redact_text(text: str, secrets_to_scrub: list[str]) -> str:
    result = text
    for secret in secrets_to_scrub:
        if secret and len(secret) >= 4:
            result = result.replace(secret, "[REDACTED]")
    return result


def read_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key.strip()] = val
    return values


def collect_sql_with_includes(repo_root: Path, initial_relpaths: list[str]) -> list[str]:
    """Recursively collect initial SQL files and every relative \\ir / \\i target."""
    repo_resolved = repo_root.resolve()
    collected: list[str] = []
    seen: set[str] = set()
    queue = list(initial_relpaths)
    while queue:
        rel = queue.pop(0)
        full = (repo_resolved / rel).resolve()
        if not full.is_relative_to(repo_resolved):
            raise CleanInstallError(f"SQL path escapes repository root: {rel}")
        if not full.is_file():
            raise CleanInstallError(f"Required SQL file missing: {rel}")
        norm_rel = full.relative_to(repo_resolved).as_posix()
        if norm_rel in seen:
            continue
        seen.add(norm_rel)
        collected.append(norm_rel)
        text = full.read_text(encoding="utf-8", errors="replace")
        for match in INCLUDE_RE.finditer(text):
            target = match.group(1).strip("'\"")
            if not target or target.startswith(":"):
                continue
            inc_full = (full.parent / target).resolve()
            if not inc_full.is_relative_to(repo_resolved):
                raise CleanInstallError(f"SQL include escapes repository root: {target} from {norm_rel}")
            if not inc_full.is_file():
                raise CleanInstallError(f"Missing SQL include {target!r} referenced by {norm_rel}")
            queue.append(inc_full.relative_to(repo_resolved).as_posix())
    return collected


def extract_expected_tables(repo_root: Path, sql_relpaths: list[str]) -> list[str]:
    """Extract sorted unique public table names declared via CREATE TABLE in sql_relpaths."""
    tables: set[str] = set()
    for rel in sql_relpaths:
        full = (repo_root / rel).resolve()
        if not full.is_file():
            continue
        text = full.read_text(encoding="utf-8", errors="replace")
        for match in CREATE_TABLE_RE.finditer(text):
            tables.add(match.group(1).lower())
    return sorted(tables)


def build_tar_bytes(repo_root: Path, relpaths: list[str], extra_files: dict[str, bytes] | None = None) -> bytes:
    """Pack exact files plus metadata entries into an in-memory tar stream."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as archive:
        for rel in relpaths:
            full = (repo_root / rel).resolve()
            info = tarfile.TarInfo(name=rel)
            data = full.read_bytes()
            info.size = len(data)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))
        for name, data in (extra_files or {}).items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = 0o600
            archive.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _build_role_passwords_sql(role_passwords: dict[str, str]) -> bytes:
    """Build a private SQL file setting role passwords without passing secrets in argv."""
    lines = ["\\set ON_ERROR_STOP on"]
    for role_name, role_pw in sorted(role_passwords.items()):
        if not SAFE_ROLE_RE.fullmatch(role_name):
            raise CleanInstallError(f"Unsafe PostgreSQL role name: {role_name!r}")
        if not role_pw or any(ch in role_pw for ch in ("\n", "\r", "\x00")):
            raise CleanInstallError(f"Unsafe or empty password for role {role_name!r}")
        escaped_pw = role_pw.replace("'", "''")
        lines.append(f'ALTER ROLE "{role_name}" LOGIN PASSWORD \'{escaped_pw}\';')
    return ("\n".join(lines) + "\n").encode("utf-8")


def resolve_mp_rebuild_plan(mp_repo: Path) -> list[str]:
    """Validate and query MushroomProcess's authoritative migration_manifest.py."""
    manifest_script = mp_repo / "scripts/migration_manifest.py"
    if not manifest_script.is_file():
        raise CleanInstallError(f"Missing MushroomProcess migration manifest tool: {manifest_script}")
    check = subprocess.run(
        [sys.executable, str(manifest_script), "check"],
        cwd=mp_repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if check.returncode != 0:
        raise CleanInstallError(f"MushroomProcess migration_manifest.py check failed: {check.stderr.strip() or check.stdout.strip()}")
    plan = subprocess.run(
        [sys.executable, str(manifest_script), "plan", "rebuild"],
        cwd=mp_repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if plan.returncode != 0:
        raise CleanInstallError(f"MushroomProcess migration_manifest.py plan rebuild failed: {plan.stderr.strip()}")
    files = [line.strip() for line in plan.stdout.splitlines() if line.strip()]
    if not files:
        raise CleanInstallError("MushroomProcess migration_manifest.py plan rebuild returned no SQL files")
    return files


def postgres_exec_command(
    *,
    deployment: Path | None,
    service: str,
    container: str | None,
    docker_cmd: list[str],
    shell_script: str,
) -> list[str]:
    if container:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", container):
            raise CleanInstallError(f"Unsafe container name: {container}")
        return [*docker_cmd, "exec", "-i", container, "bash", "-c", shell_script]
    if deployment is None:
        raise CleanInstallError("Provide either --deployment or --container")
    dep = deployment.resolve()
    return [
        *docker_cmd,
        "compose",
        "--env-file",
        str(dep / ".env"),
        "-f",
        str(dep / "core.yml"),
        "exec",
        "-T",
        service,
        "bash",
        "-c",
        shell_script,
    ]


INSPECT_DB_CONTAINER_SCRIPT = r"""set -euo pipefail
dir=$(mktemp -d)
chmod 700 "$dir"
trap 'rm -rf -- "$dir"' EXIT
tar -xf - -C "$dir"
psql_cmd=(psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB")
tables=$("${psql_cmd[@]}" -Atc "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
roles=$("${psql_cmd[@]}" -Atc "SELECT rolname FROM pg_roles WHERE rolname LIKE 'mp_%' OR rolname LIKE 'sg_%' ORDER BY rolname")
verify_ok="not_checked"
if [[ -f "$dir/ROLE_VERIFY.txt" ]]; then
  verify_ok="true"
  while IFS= read -r rel; do
    [[ -n "$rel" ]] || continue
    if ! "${psql_cmd[@]}" -f "$dir/$rel" >/dev/null 2>&1; then
      verify_ok="false"
      break
    fi
  done < "$dir/ROLE_VERIFY.txt"
fi
seed_present="not_checked"
if [[ -f "$dir/CHECK_SG_SEED.flag" ]]; then
  if [[ "$("${psql_cmd[@]}" -Atc "SELECT to_regclass('public.organization_terminology') IS NOT NULL")" == "t" ]]; then
    seed_present=$("${psql_cmd[@]}" -Atc "SELECT count(*) FROM public.organization_terminology")
  else
    seed_present="-1"
  fi
fi
printf 'DB_NAME=%s\n' "$POSTGRES_DB"
printf 'VERIFY_ROLES_OK=%s\n' "$verify_ok"
printf 'SG_SEED_COUNT=%s\n' "$seed_present"
printf 'TABLES_BEGIN\n%s\nTABLES_END\n' "$tables"
printf 'ROLES_BEGIN\n%s\nROLES_END\n' "$roles"
"""


def _parse_db_inspect_output(stdout: str) -> dict[str, Any]:
    lines = stdout.splitlines()
    db_name = ""
    verify_roles = "not_checked"
    sg_seed_count = "not_checked"
    tables: list[str] = []
    roles: list[str] = []
    mode: str | None = None
    for line in lines:
        if line == "TABLES_BEGIN":
            mode = "tables"
            continue
        if line == "TABLES_END":
            mode = None
            continue
        if line == "ROLES_BEGIN":
            mode = "roles"
            continue
        if line == "ROLES_END":
            mode = None
            continue
        if mode == "tables":
            if line.strip():
                tables.append(line.strip().lower())
        elif mode == "roles":
            if line.strip():
                roles.append(line.strip())
        elif line.startswith("DB_NAME="):
            db_name = line.split("=", 1)[1].strip()
        elif line.startswith("VERIFY_ROLES_OK="):
            verify_roles = line.split("=", 1)[1].strip()
        elif line.startswith("SG_SEED_COUNT="):
            sg_seed_count = line.split("=", 1)[1].strip()
    return {
        "db_name": db_name,
        "tables": sorted(set(tables)),
        "roles": sorted(set(roles)),
        "verify_roles": verify_roles,
        "sg_seed_count": sg_seed_count,
    }


def classify_db_state(
    *,
    actual_tables: list[str],
    base_tables: list[str],
    expected_tables: list[str],
    actual_roles: list[str] | None = None,
    required_roles: list[str] | None = None,
    verify_roles_ok: bool | None = None,
    seed_ready: bool | None = None,
) -> dict[str, Any]:
    """Classify a PostgreSQL database into empty / initialized / needs_forward_migration / partial_or_unknown."""
    actual_set = set(actual_tables)
    base_set = set(base_tables)
    expected_set = set(expected_tables)
    missing_base = sorted(base_set - actual_set)
    missing_expected = sorted(expected_set - actual_set)
    role_set = set(actual_roles or [])
    missing_roles = sorted(set(required_roles or []) - role_set)

    if not actual_set:
        state = "empty"
        reason = "No user tables exist in public schema; eligible for clean initialization."
    elif not missing_expected and not missing_roles and (verify_roles_ok is not False) and (seed_ready is not False):
        state = "initialized"
        reason = "All expected schema tables, roles, and seed prerequisites match target revision."
    elif base_set and not missing_base:
        # Base schema is intact; newer target tables/roles/seeds are missing -> forward migration required.
        if missing_expected or missing_roles or verify_roles_ok is False or seed_ready is False:
            state = "needs_forward_migration"
            reason = (
                "Recognized base schema is present but target revision tables/roles/seeds are missing; "
                "run forward migrations instead of clean initialization."
            )
        else:
            state = "partial_or_unknown"
            reason = "Inconsistent database inspection result; manual inspection required."
    else:
        state = "partial_or_unknown"
        reason = (
            "Non-empty database is missing core base tables and does not match either a clean or "
            "recognized initialized schema; refusing blind replay."
        )

    state_digest = hashlib.sha256(
        json.dumps(
            {
                "state": state,
                "tables": sorted(actual_set),
                "roles": sorted(role_set),
                "missing_expected": missing_expected,
                "missing_roles": missing_roles,
                "verify_roles_ok": verify_roles_ok,
                "seed_ready": seed_ready,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()

    return {
        "state": state,
        "reason": reason,
        "table_count": len(actual_set),
        "expected_table_count": len(expected_set),
        "missing_base_tables": missing_base,
        "missing_expected_tables": missing_expected,
        "missing_roles": missing_roles,
        "verify_roles_ok": verify_roles_ok,
        "seed_ready": seed_ready,
        "state_digest": state_digest,
    }


def mp_role_operations(mp_repo: Path) -> list[str]:
    """Role provisioning for a fresh database, in dependency order.

    Some migrations grant a restricted role only when it already exists, which is
    never the case on a clean install, so the pickup and tracking grants run too.
    """
    operations = "schema/pgsql/operations"
    ordered = ("066_shipping_provision", "073_pickup_provision", "074_catalog_provision",
               "089_shipping_tracking_grants")
    required = {"066_shipping_provision", "074_catalog_provision"}
    return [f"{operations}/{name}.sql" for name in ordered
            if name in required or (mp_repo / operations / f"{name}.sql").is_file()]


def inspect_mp_db(
    mp_repo: Path,
    *,
    deployment: Path | None = None,
    container: str | None = None,
    require_roles: bool = True,
    docker_cmd: list[str] | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Read-only inspection and 4-way classification of a MushroomProcess PostgreSQL database."""
    mp_repo = mp_repo.resolve()
    rebuild_files = resolve_mp_rebuild_plan(mp_repo)
    # A release-bounded MushroomProcess rebuilds from a current base that holds every
    # table, so an existing database is recognized by the historical bootstrap tables.
    bootstrap = mp_repo / "schema/pgsql/history/bootstrap/001_tables.sql"
    base_files = collect_sql_with_includes(mp_repo, [bootstrap] if bootstrap.is_file() else rebuild_files[:1])
    all_schema_files = collect_sql_with_includes(mp_repo, rebuild_files)
    base_tables = extract_expected_tables(mp_repo, base_files)
    expected_tables = extract_expected_tables(mp_repo, all_schema_files)

    verify_files: list[str] = []
    extras: dict[str, bytes] = {}
    if require_roles:
        verify_files = [
            "schema/pgsql/operations/066_shipping_verify_roles.sql",
            "schema/pgsql/operations/074_catalog_verify_roles.sql",
        ]
        verify_bundled = collect_sql_with_includes(mp_repo, verify_files)
        extras["ROLE_VERIFY.txt"] = ("\n".join(verify_files) + "\n").encode("utf-8")
    else:
        verify_bundled = []

    archive_bytes = build_tar_bytes(mp_repo, verify_bundled, extras)
    cmd = postgres_exec_command(
        deployment=deployment,
        service="mushroomprocess-bridge-postgres",
        container=container,
        docker_cmd=docker_cmd or ["sudo", "docker"],
        shell_script=INSPECT_DB_CONTAINER_SCRIPT,
    )
    proc = runner(cmd, input=archive_bytes, capture_output=True, check=False)
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else (proc.stderr or "")
        raise CleanInstallError(f"MushroomProcess DB inspection failed (exit {proc.returncode}): {stderr.strip()}")
    stdout = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else (proc.stdout or "")
    parsed = _parse_db_inspect_output(stdout)
    verify_ok = None if parsed["verify_roles"] == "not_checked" else (parsed["verify_roles"] == "true")
    classification = classify_db_state(
        actual_tables=parsed["tables"],
        base_tables=base_tables,
        expected_tables=expected_tables,
        actual_roles=parsed["roles"],
        required_roles=list(MP_RESTRICTED_ROLES) if require_roles else [],
        verify_roles_ok=verify_ok,
    )
    classification.update({
        "database": parsed["db_name"],
        "manifest_files": len(rebuild_files),
        "roles_checked": require_roles,
    })
    return classification


def inspect_sg_db(
    sg_repo: Path,
    *,
    deployment: Path | None = None,
    container: str | None = None,
    docker_cmd: list[str] | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Read-only inspection and 4-way classification of a SignatureGate PostgreSQL database."""
    sg_repo = sg_repo.resolve()
    schema_files = collect_sql_with_includes(sg_repo, ["db/schema.sql"])
    expected_tables = extract_expected_tables(sg_repo, schema_files)
    # Core anchor tables present in every recognized SignatureGate release.
    core_anchors = [t for t in ("members", "audit_log") if t in expected_tables] or expected_tables[:1]

    archive_bytes = build_tar_bytes(sg_repo, [], {"CHECK_SG_SEED.flag": b"1\n"})
    cmd = postgres_exec_command(
        deployment=deployment,
        service="signaturegate-postgres",
        container=container,
        docker_cmd=docker_cmd or ["sudo", "docker"],
        shell_script=INSPECT_DB_CONTAINER_SCRIPT,
    )
    proc = runner(cmd, input=archive_bytes, capture_output=True, check=False)
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else (proc.stderr or "")
        raise CleanInstallError(f"SignatureGate DB inspection failed (exit {proc.returncode}): {stderr.strip()}")
    stdout = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else (proc.stdout or "")
    parsed = _parse_db_inspect_output(stdout)
    seed_ready: bool | None = None
    if "organization_terminology" in expected_tables:
        try:
            seed_ready = int(parsed["sg_seed_count"]) > 0
        except ValueError:
            seed_ready = False
    classification = classify_db_state(
        actual_tables=parsed["tables"],
        base_tables=core_anchors,
        expected_tables=expected_tables,
        seed_ready=seed_ready,
    )
    classification["database"] = parsed["db_name"]
    return classification


MP_CONTAINER_SCRIPT = r"""set -euo pipefail
dir=$(mktemp -d)
chmod 700 "$dir"
trap 'rm -rf -- "$dir"' EXIT
tar -xf - -C "$dir"
psql_cmd=(psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB")
existing_count=$("${psql_cmd[@]}" -Atc "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
[[ "$existing_count" == "0" ]] || { echo "ERROR: MushroomProcess database is not empty (public tables=$existing_count); inspect with inspect-mp-db instead of replaying clean init" >&2; exit 1; }
while IFS= read -r rel; do
  [[ -n "$rel" ]] || continue
  "${psql_cmd[@]}" -f "$dir/$rel" >/dev/null
done < "$dir/MANIFEST_ORDER.txt"
if [[ -f "$dir/ROLE_OPS.txt" ]]; then
  while IFS= read -r rel; do
    [[ -n "$rel" ]] || continue
    "${psql_cmd[@]}" -f "$dir/$rel" >/dev/null
  done < "$dir/ROLE_OPS.txt"
fi
if [[ -f "$dir/ROLE_PASSWORDS.sql" ]]; then
  chmod 600 "$dir/ROLE_PASSWORDS.sql"
  "${psql_cmd[@]}" -f "$dir/ROLE_PASSWORDS.sql" >/dev/null
  rm -f "$dir/ROLE_PASSWORDS.sql"
fi
if [[ -f "$dir/ROLE_VERIFY.txt" ]]; then
  while IFS= read -r rel; do
    [[ -n "$rel" ]] || continue
    "${psql_cmd[@]}" -f "$dir/$rel" >/dev/null
  done < "$dir/ROLE_VERIFY.txt"
fi
if [[ -f "$dir/EXTRA_SEEDS.txt" ]]; then
  while IFS= read -r rel; do
    [[ -n "$rel" ]] || continue
    "${psql_cmd[@]}" -f "$dir/$rel" >/dev/null
  done < "$dir/EXTRA_SEEDS.txt"
fi
table_count=$("${psql_cmd[@]}" -Atc "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
printf 'MP_INIT_OK tables=%s\n' "$table_count"
"""


def init_mushroomprocess(
    mp_repo: Path,
    *,
    deployment: Path | None = None,
    container: str | None = None,
    provision_roles: bool = False,
    load_example_recipe: bool = False,
    role_passwords: dict[str, str] | None = None,
    docker_cmd: list[str] | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    mp_repo = mp_repo.resolve()
    rebuild_files = resolve_mp_rebuild_plan(mp_repo)
    initial = list(rebuild_files)
    role_ops: list[str] = []
    role_verify: list[str] = []
    extra_seeds: list[str] = []

    if provision_roles:
        role_ops = mp_role_operations(mp_repo)
        role_verify = [
            "schema/pgsql/operations/066_shipping_verify_roles.sql",
            "schema/pgsql/operations/074_catalog_verify_roles.sql",
        ]
        initial.extend(role_ops)
        initial.extend(role_verify)

    if load_example_recipe:
        extra_seeds = ["schema/pgsql/data/000_example_recipe_seed.sql"]
        initial.extend(extra_seeds)

    all_files = collect_sql_with_includes(mp_repo, initial)
    extras: dict[str, bytes] = {
        "MANIFEST_ORDER.txt": ("\n".join(rebuild_files) + "\n").encode("utf-8"),
    }
    if role_ops:
        extras["ROLE_OPS.txt"] = ("\n".join(role_ops) + "\n").encode("utf-8")
        extras["ROLE_VERIFY.txt"] = ("\n".join(role_verify) + "\n").encode("utf-8")
    if extra_seeds:
        extras["EXTRA_SEEDS.txt"] = ("\n".join(extra_seeds) + "\n").encode("utf-8")

    # Resolve local generated role passwords from .test-deployment/.env if requested.
    # Passwords are written ONLY to mode-0600 ROLE_PASSWORDS.sql inside the tar stream
    # (never placed in psql argv or printed in error output).
    effective_pws: dict[str, str] = {}
    if provision_roles:
        if role_passwords:
            effective_pws.update(role_passwords)
        elif deployment is not None and (deployment / ".env").is_file():
            env = read_dotenv(deployment / ".env")
            mapping = {
                "mp_shipping_operator": "MP_SHIPPING_OPERATOR_PASSWORD",
                "mp_shipping_print": "MP_SHIPPING_PRINT_PASSWORD",
                "mp_catalog_operator": "MP_CATALOG_OPERATOR_PASSWORD",
                "mp_catalog_worker": "MP_CATALOG_WORKER_PASSWORD",
            }
            for role_name, env_key in mapping.items():
                if env.get(env_key):
                    effective_pws[role_name] = env[env_key]
        if effective_pws:
            extras["ROLE_PASSWORDS.sql"] = _build_role_passwords_sql(effective_pws)

    archive_bytes = build_tar_bytes(mp_repo, all_files, extras)
    cmd = postgres_exec_command(
        deployment=deployment,
        service="mushroomprocess-bridge-postgres",
        container=container,
        docker_cmd=docker_cmd or ["sudo", "docker"],
        shell_script=MP_CONTAINER_SCRIPT,
    )
    proc = runner(cmd, input=archive_bytes, capture_output=True, check=False)
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else (proc.stderr or "")
        safe_stderr = _redact_text(stderr.strip(), list(effective_pws.values()))
        raise CleanInstallError(f"MushroomProcess initialization failed (exit {proc.returncode}): {safe_stderr}")
    stdout = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else (proc.stdout or "")
    return {
        "status": "initialized",
        "manifest_files": len(rebuild_files),
        "bundled_files_including_includes": len(all_files),
        "roles_provisioned": provision_roles,
        "role_logins_configured": sorted(effective_pws),
        "example_recipe_loaded": load_example_recipe,
        "output": _redact_text(stdout.strip(), list(effective_pws.values())),
    }


SG_CONTAINER_SCRIPT = r"""set -euo pipefail
dir=$(mktemp -d)
chmod 700 "$dir"
trap 'rm -rf -- "$dir"' EXIT
tar -xf - -C "$dir"
psql_cmd=(psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB")
existing_count=$("${psql_cmd[@]}" -Atc "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
[[ "$existing_count" == "0" ]] || { echo "ERROR: SignatureGate database is not empty (public tables=$existing_count); inspect with inspect-sg-db instead of replaying clean init" >&2; exit 1; }
"${psql_cmd[@]}" -f "$dir/db/schema.sql" >/dev/null
"${psql_cmd[@]}" -f "$dir/db/seeds/organization_terminology.sql" >/dev/null
if [[ -f "$dir/BOOTSTRAP_ADMIN.tsv" ]]; then
  IFS=$'\t' read -r admin_email admin_first admin_last < "$dir/BOOTSTRAP_ADMIN.tsv"
  "${psql_cmd[@]}" \
    -v "admin_email=$admin_email" \
    -v "admin_first_name=$admin_first" \
    -v "admin_last_name=$admin_last" \
    -f "$dir/db/bootstrap_directory_manager.sql" >/dev/null
fi
table_count=$("${psql_cmd[@]}" -Atc "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
printf 'SG_INIT_OK tables=%s\n' "$table_count"
"""


def init_signaturegate(
    sg_repo: Path,
    *,
    deployment: Path | None = None,
    container: str | None = None,
    admin_email: str | None = None,
    admin_first_name: str | None = None,
    admin_last_name: str | None = None,
    docker_cmd: list[str] | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    sg_repo = sg_repo.resolve()
    admin_fields = (admin_email, admin_first_name, admin_last_name)
    if any(admin_fields) and not all(admin_fields):
        raise CleanInstallError("Provide all three of --admin-email, --admin-first-name, and --admin-last-name together")
    initial = ["db/schema.sql", "db/seeds/organization_terminology.sql"]
    extras: dict[str, bytes] = {}
    if all(admin_fields):
        for val in admin_fields:
            if any(c in str(val) for c in "\t\r\n"):
                raise CleanInstallError("Directory Manager identity fields must be single-line values")
        initial.append("db/bootstrap_directory_manager.sql")
        extras["BOOTSTRAP_ADMIN.tsv"] = f"{admin_email}\t{admin_first_name}\t{admin_last_name}\n".encode("utf-8")

    all_files = collect_sql_with_includes(sg_repo, initial)
    archive_bytes = build_tar_bytes(sg_repo, all_files, extras)
    cmd = postgres_exec_command(
        deployment=deployment,
        service="signaturegate-postgres",
        container=container,
        docker_cmd=docker_cmd or ["sudo", "docker"],
        shell_script=SG_CONTAINER_SCRIPT,
    )
    proc = runner(cmd, input=archive_bytes, capture_output=True, check=False)
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else (proc.stderr or "")
        raise CleanInstallError(f"SignatureGate initialization failed (exit {proc.returncode}): {stderr.strip()}")
    stdout = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else (proc.stdout or "")
    return {
        "status": "initialized",
        "bundled_files": all_files,
        "directory_manager_bootstrapped": bool(all(admin_fields)),
        "output": stdout.strip(),
    }


def _ensure_private_wp_admin_env(deployment: Path) -> dict[str, str]:
    """Load existing wp-test-admins.env without rotating passwords, or generate new mode-0600 file."""
    path = deployment / "wp-test-admins.env"
    if path.exists():
        if path.is_symlink() or not path.is_file():
            raise CleanInstallError(f"Unsafe wp-test-admins.env path: {path}")
        if path.stat().st_mode & 0o077:
            raise CleanInstallError(f"wp-test-admins.env must have private mode 0600: {path}")
        creds = read_dotenv(path)
        if not creds.get("DANK_WP_ADMIN_PW") or not creds.get("RP_WP_ADMIN_PW"):
            raise CleanInstallError(f"Incomplete wp-test-admins.env: {path}")
        return creds
    creds = {
        "DANK_WP_ADMIN_PW": secrets.token_hex(20),
        "RP_WP_ADMIN_PW": secrets.token_hex(20),
    }
    tmp = path.with_suffix(".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            for key, value in creds.items():
                handle.write(f"{key}={value}\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return creds


def init_wordpress_woo(
    deployment: Path,
    *,
    rootedops_repo: Path | None = None,
    woo_zip: Path | None = None,
    woo_sha256: str | None = None,
    skip_woo: bool = False,
    admin_user: str = "test3admin",
    dank_email: str = "test3-wp@example.invalid",
    rp_email: str = "test3-rp@example.invalid",
    docker_cmd: list[str] | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Idempotently initialize Dank Mushrooms & Rooted Psyche WordPress + offline verified WooCommerce.

    Mounts the pre-approved SHA-256-verified WooCommerce ZIP read-only directly
    into the ephemeral ``dank-wordpress-cli`` container (never relies on copying
    into the separate web container's ``/tmp``).
    """
    dep = deployment.resolve()
    repo = (rootedops_repo or Path(__file__).resolve().parents[1]).resolve()
    dcmd = docker_cmd or ["sudo", "docker"]
    env_path = dep / ".env"
    receipt_path = dep / "receipt.json"
    if not env_path.is_file() or not receipt_path.is_file():
        raise CleanInstallError(f"Deployment missing .env or receipt.json: {dep}")
    env = read_dotenv(env_path)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    hosts = receipt.get("hosts") or {}
    dank_host = hosts.get("dank-wordpress")
    rp_host = hosts.get("rootedpsyche-wordpress")
    if not dank_host or not rp_host:
        raise CleanInstallError("Deployment receipt missing dank-wordpress or rootedpsyche-wordpress host")

    # Enforce disabled commerce flags on isolated test installations.
    for flag in ("DANK_WP_CUSTOMER_WEBHOOK_ENABLED", "DANK_MP_WOO_ENABLED", "DANK_MP_CASH_ENABLED"):
        if env.get(flag) != "0":
            raise CleanInstallError(f"Refusing WordPress clean init while {flag}={env.get(flag)!r} (expected '0')")

    woo_resolved: Path | None = None
    verified_woo_digest: str | None = None
    if not skip_woo:
        if woo_zip is None or not woo_sha256:
            raise CleanInstallError("Provide both --woo-zip and pre-approved --woo-sha256 (or pass --skip-woo explicitly)")
        if not SHA256_RE.fullmatch(woo_sha256):
            raise CleanInstallError("--woo-sha256 must be a 64-character hex digest")
        if woo_zip.is_symlink() or not woo_zip.is_file():
            raise CleanInstallError(f"WooCommerce artifact must be a regular file: {woo_zip}")
        woo_resolved = woo_zip.resolve()
        actual_digest = sha256_file(woo_resolved)
        if actual_digest.lower() != woo_sha256.lower():
            raise CleanInstallError(
                f"WooCommerce ZIP SHA-256 mismatch: expected {woo_sha256.lower()}, got {actual_digest}"
            )
        verified_woo_digest = actual_digest

    creds = _ensure_private_wp_admin_env(dep)
    secret_values = list(creds.values()) + [env.get("ROOTEDPSYCHE_WP_DB_PASSWORD", "")]

    def _checked(cmd: list[str], *, input_bytes: bytes | None = None, step: str) -> str:
        proc = runner(cmd, input=input_bytes, capture_output=True, check=False)
        out = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else (proc.stdout or "")
        err = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else (proc.stderr or "")
        if proc.returncode != 0:
            raise CleanInstallError(f"WordPress step {step!r} failed (exit {proc.returncode}): {_redact_text(err.strip() or out.strip(), secret_values)}")
        return out.strip()

    dank_compose = [*dcmd, "compose", "--env-file", str(env_path), "-f", str(dep / "dank.yml")]
    rp_compose = [*dcmd, "compose", "--env-file", str(env_path), "-f", str(dep / "rootedpsyche.yml")]

    dank_cid = _checked([*dank_compose, "ps", "-q", "dank-wordpress"], step="dank-container-lookup")
    if not dank_cid:
        raise CleanInstallError("dank-wordpress container is not running")
    _checked(["bash", str(repo / "scripts/dank-wordpress-mu-preflight.sh"), "--check", dank_cid], step="dank-mu-check")

    actions: dict[str, str] = {}
    dank_check = runner(
        [*dank_compose, "--profile", "tools", "run", "--rm", "dank-wordpress-cli", "core", "is-installed"],
        capture_output=True,
        check=False,
    )
    if dank_check.returncode == 0:
        actions["dank_core"] = "unchanged"
    else:
        _checked(
            [
                *dank_compose,
                "--profile",
                "tools",
                "run",
                "--rm",
                "-T",
                "dank-wordpress-cli",
                "core",
                "install",
                f"--url=https://{dank_host}",
                f"--title=Dank Mushrooms ({receipt.get('hostname_suffix', '-test')})",
                f"--admin_user={admin_user}",
                f"--admin_email={dank_email}",
                "--prompt=admin_password",
                "--skip-email",
            ],
            input_bytes=(creds["DANK_WP_ADMIN_PW"] + "\n").encode("utf-8"),
            step="dank-core-install",
        )
        actions["dank_core"] = "installed"

    if skip_woo:
        actions["woocommerce"] = "skipped_explicitly"
    else:
        woo_active = runner(
            [*dank_compose, "--profile", "tools", "run", "--rm", "dank-wordpress-cli", "plugin", "is-active", "woocommerce"],
            capture_output=True,
            check=False,
        )
        if woo_active.returncode == 0:
            actions["woocommerce"] = "unchanged"
        else:
            # Mount the verified host ZIP directly into the ephemeral CLI container (:ro).
            _checked(
                [
                    *dank_compose,
                    "--profile",
                    "tools",
                    "run",
                    "--rm",
                    "-v",
                    f"{woo_resolved}:/run/rootedops-artifacts/woocommerce.zip:ro",
                    "dank-wordpress-cli",
                    "plugin",
                    "install",
                    "/run/rootedops-artifacts/woocommerce.zip",
                    "--activate",
                ],
                step="dank-woo-install",
            )
            actions["woocommerce"] = "installed_and_activated"

    # Rooted Psyche WordPress core check/install via wordpress:cli-php8.3 against the actual container network & volume.
    rp_cid = _checked([*rp_compose, "ps", "-q", "rootedpsyche-wordpress"], step="rp-container-lookup")
    if not rp_cid:
        raise CleanInstallError("rootedpsyche-wordpress container is not running")
    rp_net = _checked(
        [*dcmd, "inspect", rp_cid, "--format", "{{range $k,$v := .NetworkSettings.Networks}}{{$k}}{{end}}"],
        step="rp-network-inspect",
    )
    rp_vol = _checked(
        [*dcmd, "inspect", rp_cid, "--format", '{{range .Mounts}}{{if eq .Destination "/var/www/html"}}{{.Name}}{{end}}{{end}}'],
        step="rp-volume-inspect",
    )
    if not rp_net or not rp_vol:
        raise CleanInstallError("Could not resolve rootedpsyche-wordpress network or /var/www/html volume")
    rp_db_pw = env.get("ROOTEDPSYCHE_WP_DB_PASSWORD", "")
    if not rp_db_pw:
        raise CleanInstallError("ROOTEDPSYCHE_WP_DB_PASSWORD missing from deployment .env")

    # Pass DB password via private temporary env-file rather than CLI -e argv.
    with tempfile.NamedTemporaryFile("w", dir=dep, prefix=".rp-cli-", suffix=".env", delete=False) as tf:
        os.chmod(tf.name, 0o600)
        tf.write(
            "WORDPRESS_DB_HOST=rootedpsyche-wordpress-db:3306\n"
            "WORDPRESS_DB_NAME=wordpress\n"
            "WORDPRESS_DB_USER=wordpress\n"
            f"WORDPRESS_DB_PASSWORD={rp_db_pw}\n"
        )
        rp_env_file = Path(tf.name)
    try:
        rp_cli_base = [
            *dcmd,
            "run",
            "--rm",
            "-i",
            "--network",
            rp_net,
            "--user",
            "33:33",
            "--env-file",
            str(rp_env_file),
            "-v",
            f"{rp_vol}:/var/www/html",
            "wordpress:cli-php8.3",
            "wp",
        ]
        rp_check = runner([*rp_cli_base, "core", "is-installed"], capture_output=True, check=False)
        if rp_check.returncode == 0:
            actions["rootedpsyche_core"] = "unchanged"
        else:
            _checked(
                [
                    *rp_cli_base,
                    "core",
                    "install",
                    f"--url=https://{rp_host}",
                    f"--title=Rooted Psyche ({receipt.get('hostname_suffix', '-test')})",
                    f"--admin_user={admin_user}",
                    f"--admin_email={rp_email}",
                    "--prompt=admin_password",
                    "--skip-email",
                ],
                input_bytes=(creds["RP_WP_ADMIN_PW"] + "\n").encode("utf-8"),
                step="rp-core-install",
            )
            actions["rootedpsyche_core"] = "installed"
    finally:
        rp_env_file.unlink(missing_ok=True)

    return {
        "ok": True,
        "status": "verified",
        "actions": actions,
        "dank_host": dank_host,
        "rootedpsyche_host": rp_host,
        "woocommerce_sha256": verified_woo_digest,
        "credentials_file": str(dep / "wp-test-admins.env"),
    }


SENSITIVE_JSON_KEY_RE = re.compile(r"(password|secret|token|apikey|api_key|private_key)", re.IGNORECASE)


def _scan_json_for_embedded_secrets(obj: Any, path: str = "$") -> list[str]:
    findings: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            child = f"{path}.{k}"
            if isinstance(v, str) and v.strip() and SENSITIVE_JSON_KEY_RE.search(str(k)):
                stripped = v.strip()
                # Ignore placeholders, Appsmith template expressions, and schema labels.
                if not (
                    stripped.startswith("{{")
                    or stripped.startswith("<")
                    or stripped.upper() in ("REDACTED", "REPLACE_ME", "PLACEHOLDER", "PASSWORD", "NONE")
                    or stripped.startswith("env:")
                ):
                    findings.append(child)
            else:
                findings.extend(_scan_json_for_embedded_secrets(v, child))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            findings.extend(_scan_json_for_embedded_secrets(item, f"{path}[{idx}]"))
    return findings


def verify_appsmith_artifacts(
    *,
    mp_repo: Path,
    sg_repo: Path,
    deployment: Path | None = None,
) -> dict[str, Any]:
    """Verify canonical Appsmith exports, provenance hashes, zero secrets, and manual CE steps."""
    mp_repo = mp_repo.resolve()
    sg_repo = sg_repo.resolve()
    problems: list[str] = []
    artifacts: dict[str, Any] = {}

    mp_export = mp_repo / "appsmith/MushroomProcess.json"
    mp_ds = mp_repo / "appsmith/datasources.json"
    sg_export = sg_repo / "appsmith/Rooted Psyche Membership Ops.json"
    sg_prov = sg_repo / "appsmith/EXPORT_PROVENANCE.json"

    for label, path in (
        ("mp_export", mp_export),
        ("mp_datasources", mp_ds),
        ("sg_export", sg_export),
        ("sg_provenance", sg_prov),
    ):
        if not path.is_file():
            problems.append(f"missing_artifact:{label}:{path}")

    if not problems:
        mp_sha = sha256_file(mp_export)
        sg_sha = sha256_file(sg_export)
        prov_data = json.loads(sg_prov.read_text(encoding="utf-8"))
        expected_sg_sha = (
            prov_data.get("export_sha256")
            or prov_data.get("sha256")
            or (prov_data.get("artifact") or {}).get("sha256")
        )
        if expected_sg_sha and expected_sg_sha.lower() != sg_sha.lower():
            problems.append(
                f"sg_provenance_sha256_mismatch:expected={expected_sg_sha.lower()},actual={sg_sha}"
            )
        mp_secrets = _scan_json_for_embedded_secrets(json.loads(mp_export.read_text(encoding="utf-8")))
        sg_secrets = _scan_json_for_embedded_secrets(json.loads(sg_export.read_text(encoding="utf-8")))
        if mp_secrets:
            problems.append(f"mp_export_embedded_secret_candidates:{len(mp_secrets)}")
        if sg_secrets:
            problems.append(f"sg_export_embedded_secret_candidates:{len(sg_secrets)}")
        ds_spec = json.loads(mp_ds.read_text(encoding="utf-8"))
        artifacts = {
            "mushroomprocess": {
                "export_path": str(mp_export),
                "export_sha256": mp_sha,
                "datasources_path": str(mp_ds),
                "datasources_sha256": sha256_file(mp_ds),
                "declared_datasources": (
                    sorted(ds_spec.keys())
                    if isinstance(ds_spec, dict)
                    else len(ds_spec) if isinstance(ds_spec, list) else 0
                ),
            },
            "signaturegate": {
                "export_path": str(sg_export),
                "export_sha256": sg_sha,
                "provenance_path": str(sg_prov),
                "expected_provenance_sha256": expected_sg_sha,
            },
        }

    env_meta: dict[str, str] = {}
    if deployment is not None and (deployment / ".env").is_file():
        env = read_dotenv(deployment / ".env")
        env_meta = {
            "mp_db_name": env.get("MP_BRIDGE_DB_NAME", "mushroomprocess_test"),
            "mp_db_user": env.get("MP_BRIDGE_DB_USER", "mushroomprocess_test"),
            "sg_db_name": env.get("SIG_DB_NAME", "signaturegate"),
            "sg_db_user": env.get("SIG_DB_USER", "signaturegate"),
        }

    datasource_bindings = [
        {"name": "mushroomprocess-postgres", "type": "PostgreSQL", "host": "mushroomprocess-bridge-postgres", "port": 5432, "database": env_meta.get("mp_db_name", "mushroomprocess_test"), "username": env_meta.get("mp_db_user", "mushroomprocess_test"), "password_env_key": "MP_BRIDGE_DB_PASSWORD", "required": True},
        {"name": "mushroomprocess-shipping", "type": "PostgreSQL", "host": "mushroomprocess-bridge-postgres", "port": 5432, "database": env_meta.get("mp_db_name", "mushroomprocess_test"), "username": "mp_shipping_operator", "password_env_key": "MP_SHIPPING_OPERATOR_PASSWORD", "required": True},
        {"name": "mushroomprocess-catalog", "type": "PostgreSQL", "host": "mushroomprocess-bridge-postgres", "port": 5432, "database": env_meta.get("mp_db_name", "mushroomprocess_test"), "username": "mp_catalog_operator", "password_env_key": "MP_CATALOG_OPERATOR_PASSWORD", "required": True},
        {"name": "mushroomprocess-commerce-n8n", "type": "REST API", "url": "http://n8n:5678", "required": True},
        {"name": "mushroomprocess-commerce-admission", "type": "REST API", "url": "local-loopback-or-unconfigured", "required": False},
        {"name": "signaturegate-postgres", "type": "PostgreSQL", "host": "signaturegate-postgres", "port": 5432, "database": env_meta.get("sg_db_name", "signaturegate"), "username": env_meta.get("sg_db_user", "signaturegate"), "password_env_key": "SIG_DB_PASSWORD", "required": True},
    ]

    manual_actions = [
        {
            "id": "appsmith-ce-admin-claim",
            "reason": "Appsmith Community Edition requires browser first-run administrator signup.",
            "action": "Open Appsmith via private SSH tunnel and create admin account using the exact SG_TEST_ADMIN_EMAIL.",
            "verification": "Admin workspace loads and displays Datasources panel.",
        },
        {
            "id": "appsmith-ce-mp-double-import",
            "reason": "Appsmith CE has no supported headless import API preserving encrypted datasource bindings (#159).",
            "action": "Pre-provision the declared MushroomProcess datasources, import MushroomProcess.json, then re-import a second time into the same application.",
            "verification": "Zero duplicate datasources created; local bindings survive; Lots_qLots, Fulfillment_qFulfillmentStage, and Inventory - Commerce Mapping_qCatalogList succeed.",
        },
        {
            "id": "appsmith-ce-sg-import",
            "reason": "Appsmith CE UI import and Directory Manager session verification.",
            "action": "Pre-provision signaturegate-postgres, import Rooted Psyche Membership Ops.json (matching EXPORT_PROVENANCE.json SHA-256), and sign in as SG_TEST_ADMIN_EMAIL.",
            "verification": "Directory Manager view loads cleanly; unauthorized Donations Reviewer view denies access.",
        },
    ]

    return {
        "ok": not problems,
        "problems": problems,
        "artifacts": artifacts,
        "datasource_bindings": datasource_bindings,
        "manual_actions": manual_actions,
    }


def _run_git_as_owner(repo: Path, owner: str, args: list[str]) -> subprocess.CompletedProcess:
    cmd = ["git", "-C", str(repo), *args]
    if os.geteuid() == 0 and owner and owner != "root":
        cmd = ["sudo", "-u", owner, "--", *cmd]
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def audit_host_checkouts(
    *,
    home_root: Path = Path("/home"),
    bundle_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    """Owner-aware inventory of repos, linked worktrees (.git files), unpushed refs, and bundles.

    Never treats a failed git command as clean; errors fail closed with needs_preservation=True.
    """
    checkouts: list[dict[str, Any]] = []
    errors = 0

    if home_root.is_dir():
        for root, dirs, files in os.walk(home_root, followlinks=False):
            root_path = Path(root)
            has_git_dir = ".git" in dirs
            has_git_file = ".git" in files
            # Prune heavy non-repo directories and .git internals.
            dirs[:] = [d for d in sorted(dirs) if d not in SKIP_WALK_DIRS and d != ".git"]
            if not (has_git_dir or has_git_file):
                continue
            kind = "linked_worktree" if has_git_file else "repository"
            try:
                st = root_path.lstat()
                owner = pwd.getpwuid(st.st_uid).pw_name
            except (OSError, KeyError):
                owner = str(st.st_uid) if "st" in locals() else "unknown"

            record: dict[str, Any] = {
                "path": str(root_path),
                "owner": owner,
                "kind": kind,
                "status": "ok",
                "needs_preservation": False,
            }
            head_res = _run_git_as_owner(root_path, owner, ["rev-parse", "HEAD"])
            branch_res = _run_git_as_owner(root_path, owner, ["rev-parse", "--abbrev-ref", "HEAD"])
            status_res = _run_git_as_owner(root_path, owner, ["status", "--porcelain"])
            unpushed_branches_res = _run_git_as_owner(root_path, owner, ["log", "--branches", "--not", "--remotes", "--oneline"])
            unpushed_head_res = _run_git_as_owner(root_path, owner, ["rev-list", "HEAD", "--not", "--remotes", "--count"])

            failed = [
                name
                for name, res in (
                    ("rev-parse HEAD", head_res),
                    ("abbrev-ref", branch_res),
                    ("status", status_res),
                    ("unpushed-branches", unpushed_branches_res),
                    ("unpushed-head", unpushed_head_res),
                )
                if res.returncode != 0
            ]
            if failed:
                errors += 1
                record["status"] = "error"
                record["failed_checks"] = failed
                record["needs_preservation"] = True
                checkouts.append(record)
                continue

            dirty_lines = [l for l in status_res.stdout.splitlines() if l.strip()]
            unpushed_branch_lines = [l for l in unpushed_branches_res.stdout.splitlines() if l.strip()]
            detached_unpushed = int(unpushed_head_res.stdout.strip() or "0")
            branch = branch_res.stdout.strip()
            record.update({
                "head_sha": head_res.stdout.strip(),
                "branch": branch,
                "detached": branch == "HEAD",
                "dirty_count": len(dirty_lines),
                "unpushed_branch_commits": len(unpushed_branch_lines),
                "unpushed_head_commits": detached_unpushed,
                "needs_preservation": bool(dirty_lines or unpushed_branch_lines or detached_unpushed > 0),
            })
            checkouts.append(record)

    bundles: list[dict[str, Any]] = []
    search_dirs = bundle_dirs if bundle_dirs is not None else [Path("/tmp"), home_root]
    seen_bundles: set[str] = set()
    for base in search_dirs:
        if not base.is_dir():
            continue
        for root, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = [d for d in sorted(dirs) if d not in SKIP_WALK_DIRS and d != ".git"]
            for fname in sorted(files):
                if not fname.endswith(".bundle"):
                    continue
                bpath = Path(root) / fname
                key = str(bpath.resolve(strict=False))
                if key in seen_bundles:
                    continue
                seen_bundles.add(key)
                try:
                    digest = sha256_file(bpath)
                    size = bpath.lstat().st_size
                    bundles.append({"path": str(bpath), "size_bytes": size, "sha256": digest})
                except OSError as exc:
                    errors += 1
                    bundles.append({"path": str(bpath), "error": str(exc)})

    needs_preservation = [c["path"] for c in checkouts if c["needs_preservation"]]
    return {
        "ok": errors == 0,
        "errors": errors,
        "checkout_count": len(checkouts),
        "needs_preservation_count": len(needs_preservation),
        "checkouts": checkouts,
        "bundles": bundles,
    }


def _verify_git_bundle_restorable(bundle_path: Path, base_repo: Path | None = None) -> tuple[bool, str]:
    """Prove a Git bundle can actually be verified/restored inside a real Git repository."""
    if not bundle_path.is_file():
        return False, "bundle_missing"
    with tempfile.TemporaryDirectory(prefix="rootedops-bundle-verify-") as tmp:
        bare = Path(tmp) / "verify.git"
        if base_repo is not None and base_repo.is_dir():
            clone_res = subprocess.run(
                ["git", "clone", "--bare", "--quiet", str(base_repo), str(bare)],
                capture_output=True,
                text=True,
                check=False,
            )
            if clone_res.returncode != 0:
                return False, f"base_repo_clone_failed:{clone_res.stderr.strip()}"
        else:
            init_res = subprocess.run(["git", "init", "--bare", "--quiet", str(bare)], capture_output=True, text=True, check=False)
            if init_res.returncode != 0:
                return False, f"bare_init_failed:{init_res.stderr.strip()}"
        ver = subprocess.run(
            ["git", "-C", str(bare), "bundle", "verify", str(bundle_path.resolve())],
            capture_output=True,
            text=True,
            check=False,
        )
        if ver.returncode != 0:
            return False, f"bundle_verify_failed:{(ver.stderr or ver.stdout).strip()}"
        heads = subprocess.run(
            ["git", "-C", str(bare), "bundle", "list-heads", str(bundle_path.resolve())],
            capture_output=True,
            text=True,
            check=False,
        )
        if heads.returncode != 0 or not heads.stdout.strip():
            return False, "bundle_has_no_heads"
        # Prove actual object extraction via git fetch into the bare repo.
        fetch = subprocess.run(
            ["git", "-C", str(bare), "fetch", "--quiet", str(bundle_path.resolve()), "refs/*:refs/preserved/*"],
            capture_output=True,
            text=True,
            check=False,
        )
        if fetch.returncode != 0:
            # Some bundles only contain HEAD; try fetching HEAD explicitly.
            fetch_head = subprocess.run(
                ["git", "-C", str(bare), "fetch", "--quiet", str(bundle_path.resolve()), "HEAD:refs/preserved/HEAD"],
                capture_output=True,
                text=True,
                check=False,
            )
            if fetch_head.returncode != 0:
                return False, f"bundle_fetch_failed:{(fetch.stderr or fetch_head.stderr).strip()}"
        return True, f"verified_heads={len(heads.stdout.strip().splitlines())}"


def _verify_ssh_authorized_keys(keys_path: Path) -> tuple[bool, list[str], int]:
    problems: list[str] = []
    if not keys_path.is_file():
        return False, [f"missing_authorized_keys:{keys_path}"], 0
    text = keys_path.read_text(encoding="utf-8", errors="replace")
    if "PRIVATE KEY" in text:
        problems.append("private_key_material_detected_in_authorized_keys")
    count = 0
    valid_prefixes = ("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-", "sk-ssh-ed25519@openssh.com ")
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        for marker in OBSOLETE_SSH_KEY_MARKERS:
            if marker in line:
                problems.append(f"obsolete_key_present:line={lineno}:{marker}")
        if not any(line.startswith(prefix) for prefix in valid_prefixes):
            problems.append(f"unrecognized_ssh_key_format:line={lineno}")
        else:
            count += 1
    if count == 0:
        problems.append("no_approved_ssh_public_keys_found")
    return not problems, problems, count


def verify_preservation(
    *,
    audit_json: Path,
    preserve_dir: Path,
    manifest_json: Path | None = None,
    attestations_json: Path | None = None,
    authorized_keys: Path | None = None,
    base_repo: Path | None = None,
) -> dict[str, Any]:
    """Mac- and Linux-compatible off-host preservation gate before Linode reimaging.

    Verifies every discovered bundle (regardless of source path) and every
    ``needs_preservation`` / error checkout in ``audit_json`` is either:
    - preserved in ``preserve_dir`` with exact SHA-256 verification and proven
      readability (``git bundle verify`` + ``fetch`` in a bare repo, or ``tar``
      readability for archives), OR
    - explicitly attested by the operator with reason and reviewer name.

    Writes Mac-compatible ``SHA256SUMS`` and mode-0600 ``preservation-receipt.json``.
    Never deletes any file on Test3 or locally.
    """
    preserve_dir = preserve_dir.resolve()
    if not audit_json.is_file():
        raise CleanInstallError(f"Missing host audit JSON: {audit_json}")
    if not preserve_dir.is_dir():
        raise CleanInstallError(f"Missing preservation directory: {preserve_dir}")

    audit = json.loads(audit_json.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_json.read_text(encoding="utf-8")) if manifest_json and manifest_json.is_file() else {}
    attestations = json.loads(attestations_json.read_text(encoding="utf-8")) if attestations_json and attestations_json.is_file() else {}

    # Normalize manifest mapping: {source_path: {local_relpath, sha256?, kind?}}
    preserved_map: dict[str, dict[str, Any]] = {}
    for item in manifest.get("items", []):
        if isinstance(item, dict) and item.get("source_path") and item.get("local_relpath"):
            preserved_map[str(item["source_path"])] = item

    # Normalize attestations: {source_path: {disposition, reason, operator}}
    attested_map: dict[str, dict[str, Any]] = {}
    for item in attestations.get("attestations", []):
        if isinstance(item, dict) and item.get("source_path"):
            attested_map[str(item["source_path"])] = item

    problems: list[str] = []
    verified_files: dict[str, str] = {}
    bundle_results: list[dict[str, Any]] = []
    checkout_results: list[dict[str, Any]] = []

    def _valid_attestation(src: str) -> dict[str, Any] | None:
        att = attested_map.get(src)
        if not att:
            return None
        if not att.get("operator") or not att.get("reason") or att.get("disposition") not in ("already_pushed", "reviewed_discard", "preserved_separately"):
            problems.append(f"invalid_attestation:{src}")
            return None
        return att

    # 1. Verify every discovered bundle from anywhere on the host (not just /tmp).
    for bundle in audit.get("bundles", []):
        src = str(bundle.get("path", ""))
        expected_sha = bundle.get("sha256")
        if bundle.get("error") or not expected_sha:
            att = _valid_attestation(src)
            if not att:
                problems.append(f"unreadable_source_bundle_unattested:{src}")
            bundle_results.append({"source_path": src, "status": "attested" if att else "missing"})
            continue

        entry = preserved_map.get(src)
        if entry is None:
            # Allow direct filename match inside preserve_dir ONLY if unambiguous & matching exact source sha256.
            candidate = preserve_dir / Path(src).name
            if candidate.is_file():
                entry = {"source_path": src, "local_relpath": candidate.name}

        if entry is not None:
            local_path = (preserve_dir / entry["local_relpath"]).resolve()
            if not local_path.is_relative_to(preserve_dir) or not local_path.is_file():
                problems.append(f"preserved_bundle_missing:{src}:{entry['local_relpath']}")
                bundle_results.append({"source_path": src, "status": "missing"})
                continue
            actual_sha = sha256_file(local_path)
            if actual_sha.lower() != str(expected_sha).lower():
                problems.append(f"bundle_sha256_mismatch:{src}:expected={expected_sha}:actual={actual_sha}")
                bundle_results.append({"source_path": src, "status": "sha256_mismatch"})
                continue
            ok_restore, restore_detail = _verify_git_bundle_restorable(local_path, base_repo=base_repo)
            if not ok_restore:
                problems.append(f"bundle_not_restorable:{src}:{restore_detail}")
                bundle_results.append({"source_path": src, "status": "corrupt", "detail": restore_detail})
                continue
            rel = local_path.relative_to(preserve_dir).as_posix()
            verified_files[rel] = actual_sha
            bundle_results.append({"source_path": src, "local_relpath": rel, "sha256": actual_sha, "status": "verified", "detail": restore_detail})
        else:
            att = _valid_attestation(src)
            if att:
                bundle_results.append({"source_path": src, "status": "attested", "disposition": att["disposition"]})
            else:
                problems.append(f"bundle_not_preserved:{src}")
                bundle_results.append({"source_path": src, "status": "missing"})

    # 2. Verify every checkout flagged needs_preservation or status != 'ok'.
    for checkout in audit.get("checkouts", []):
        if not checkout.get("needs_preservation") and checkout.get("status") == "ok":
            continue
        src = str(checkout.get("path", ""))
        entry = preserved_map.get(src)
        if entry is not None:
            local_path = (preserve_dir / entry["local_relpath"]).resolve()
            if not local_path.is_relative_to(preserve_dir) or not local_path.is_file():
                problems.append(f"preserved_checkout_missing:{src}:{entry['local_relpath']}")
                checkout_results.append({"source_path": src, "status": "missing"})
                continue
            actual_sha = sha256_file(local_path)
            if entry.get("sha256") and actual_sha.lower() != str(entry["sha256"]).lower():
                problems.append(f"checkout_artifact_sha256_mismatch:{src}")
                checkout_results.append({"source_path": src, "status": "sha256_mismatch"})
                continue
            detail = "hash_verified"
            if local_path.name.endswith(".bundle"):
                ok_restore, detail = _verify_git_bundle_restorable(local_path, base_repo=base_repo)
                if not ok_restore:
                    problems.append(f"checkout_bundle_not_restorable:{src}:{detail}")
                    checkout_results.append({"source_path": src, "status": "corrupt", "detail": detail})
                    continue
            elif local_path.name.endswith((".tar.gz", ".tgz", ".tar")):
                try:
                    with tarfile.open(local_path, "r:*") as tf:
                        members = tf.getnames()
                    if not members:
                        raise tarfile.TarError("empty archive")
                    detail = f"tar_members={len(members)}"
                except (OSError, tarfile.TarError) as exc:
                    problems.append(f"checkout_archive_corrupt:{src}:{exc}")
                    checkout_results.append({"source_path": src, "status": "corrupt"})
                    continue
            rel = local_path.relative_to(preserve_dir).as_posix()
            verified_files[rel] = actual_sha
            checkout_results.append({"source_path": src, "local_relpath": rel, "sha256": actual_sha, "status": "verified", "detail": detail})
        else:
            att = _valid_attestation(src)
            if att:
                checkout_results.append({"source_path": src, "status": "attested", "disposition": att["disposition"]})
            else:
                problems.append(f"checkout_not_preserved:{src}")
                checkout_results.append({"source_path": src, "status": "missing"})

    # 3. Verify approved SSH public keys if provided.
    ssh_result: dict[str, Any] = {"checked": False}
    if authorized_keys is not None:
        ok_keys, key_problems, key_count = _verify_ssh_authorized_keys(authorized_keys)
        problems.extend(key_problems)
        ssh_result = {"checked": True, "ok": ok_keys, "approved_key_count": key_count}
        if authorized_keys.is_file() and authorized_keys.resolve().is_relative_to(preserve_dir):
            rel = authorized_keys.resolve().relative_to(preserve_dir).as_posix()
            verified_files[rel] = sha256_file(authorized_keys.resolve())

    # Always include the audit JSON itself in SHA256SUMS if inside preserve_dir.
    if audit_json.resolve().is_relative_to(preserve_dir):
        verified_files[audit_json.resolve().relative_to(preserve_dir).as_posix()] = sha256_file(audit_json.resolve())

    # Write Mac- & Linux-compatible SHA256SUMS (two spaces between digest and path).
    sums_lines = [f"{digest}  {rel}\n" for rel, digest in sorted(verified_files.items())]
    sums_path = preserve_dir / "SHA256SUMS"
    sums_tmp = sums_path.with_suffix(".new")
    fd = os.open(sums_tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.writelines(sums_lines)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(sums_tmp, sums_path)
    finally:
        if sums_tmp.exists():
            sums_tmp.unlink()

    receipt = {
        "schema_version": 1,
        "ok": not problems,
        "preserve_dir": str(preserve_dir),
        "audit_json_sha256": sha256_file(audit_json),
        "bundles_total": len(audit.get("bundles", [])),
        "checkouts_requiring_preservation": len(checkout_results),
        "verified_files_count": len(verified_files),
        "ssh_keys": ssh_result,
        "bundles": bundle_results,
        "checkouts": checkout_results,
        "problems": problems,
    }
    receipt_path = preserve_dir / "preservation-receipt.json"
    rec_tmp = receipt_path.with_suffix(".new")
    fd = os.open(rec_tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(receipt, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(rec_tmp, receipt_path)
    finally:
        if rec_tmp.exists():
            rec_tmp.unlink()
    return receipt


def audit_credentials(deployment: Path) -> dict[str, Any]:
    """Verify external credentials are blank and external integrations disabled without leaking secrets."""
    dep = deployment.resolve()
    env_path = dep / ".env"
    receipt_path = dep / "receipt.json"
    if not env_path.is_file() or not receipt_path.is_file():
        raise CleanInstallError(f"Deployment missing .env or receipt.json: {dep}")
    env = read_dotenv(env_path)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    problems: list[str] = []

    for key in EXPECTED_BLANK_EXTERNAL_KEYS:
        if env.get(key, "") != "":
            problems.append(f"external_key_nonempty:{key}")
    for key, expected in EXPECTED_DISABLED_FLAGS.items():
        if env.get(key) != expected:
            problems.append(f"external_flag_unexpected:{key}={env.get(key)!r} (expected {expected!r})")
    for key in ("ROOTEDPSYCHE_BOARD_MEETINGS_HOST_PATH", "ROOTEDPSYCHE_BOARD_SUPPLEMENTS_HOST_PATH"):
        val = env.get(key, "")
        if not val or val.startswith("/mnt/") or not Path(val).is_dir():
            problems.append(f"board_fixture_invalid:{key}")
    for key in ("ERPNEXT_ADMIN_PASSWORD", "N8N_ENCRYPTION_KEY", "APPSMITH_ENCRYPTION_PASSWORD", "APPSMITH_ENCRYPTION_SALT"):
        if not env.get(key):
            problems.append(f"local_secret_missing:{key}")
    if env.get("DOCUMENSO_SMTP_HOST") != "mailpit":
        problems.append("documenso_smtp_not_mailpit")
    if env.get("COMPOSE_PROFILES", "") != "":
        problems.append("compose_profiles_not_empty")
    if receipt.get("mode") != "isolated-full-test":
        problems.append("receipt_mode_not_isolated_full_test")

    return {
        "ok": not problems,
        "deployment": str(dep),
        "hostname_suffix": receipt.get("hostname_suffix"),
        "checked_external_keys": len(EXPECTED_BLANK_EXTERNAL_KEYS),
        "checked_external_flags": len(EXPECTED_DISABLED_FLAGS),
        "problems": problems,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="action", required=True)

    p_imp = sub.add_parser("inspect-mp-db", help="Classify MushroomProcess DB as empty/initialized/needs_forward_migration/partial_or_unknown")
    p_imp.add_argument("--mp-repo", type=Path, required=True)
    p_imp.add_argument("--deployment", type=Path, default=None)
    p_imp.add_argument("--container", default=None)
    p_imp.add_argument("--no-require-roles", action="store_true")
    p_imp.add_argument("--docker-cmd", default="sudo docker")

    p_isg = sub.add_parser("inspect-sg-db", help="Classify SignatureGate DB as empty/initialized/needs_forward_migration/partial_or_unknown")
    p_isg.add_argument("--sg-repo", type=Path, required=True)
    p_isg.add_argument("--deployment", type=Path, default=None)
    p_isg.add_argument("--container", default=None)
    p_isg.add_argument("--docker-cmd", default="sudo docker")

    p_mp = sub.add_parser("mp-init", help="Initialize MushroomProcess schema via migration_manifest.py")
    p_mp.add_argument("--mp-repo", type=Path, required=True)
    p_mp.add_argument("--deployment", type=Path, default=None)
    p_mp.add_argument("--container", default=None)
    p_mp.add_argument("--provision-roles", action="store_true")
    p_mp.add_argument("--load-example-recipe", action="store_true")
    p_mp.add_argument("--docker-cmd", default="sudo docker")

    p_sg = sub.add_parser("sg-init", help="Initialize SignatureGate schema, seeds, and optional manager")
    p_sg.add_argument("--sg-repo", type=Path, required=True)
    p_sg.add_argument("--deployment", type=Path, default=None)
    p_sg.add_argument("--container", default=None)
    p_sg.add_argument("--admin-email", default=None)
    p_sg.add_argument("--admin-first-name", default=None)
    p_sg.add_argument("--admin-last-name", default=None)
    p_sg.add_argument("--docker-cmd", default="sudo docker")

    p_wp = sub.add_parser("wp-init", help="Idempotently initialize Dank & Rooted Psyche WordPress + verified offline WooCommerce")
    p_wp.add_argument("--deployment", type=Path, required=True)
    p_wp.add_argument("--woo-zip", type=Path, default=None)
    p_wp.add_argument("--woo-sha256", default=None)
    p_wp.add_argument("--skip-woo", action="store_true")
    p_wp.add_argument("--admin-user", default="test3admin")
    p_wp.add_argument("--docker-cmd", default="sudo docker")

    p_as = sub.add_parser("appsmith-verify", help="Verify canonical Appsmith exports, provenance hashes, and CE manual checklist")
    p_as.add_argument("--mp-repo", type=Path, required=True)
    p_as.add_argument("--sg-repo", type=Path, required=True)
    p_as.add_argument("--deployment", type=Path, default=None)

    p_host = sub.add_parser("audit-host", help="Owner-aware pre-reimage checkout, worktree, and bundle audit")
    p_host.add_argument("--home-root", type=Path, default=Path("/home"))
    p_host.add_argument("--bundle-dir", action="append", type=Path, default=None)

    p_pres = sub.add_parser("preserve-verify", help="Mac/Linux off-host preservation verifier (SHA-256 + git bundle restore proof)")
    p_pres.add_argument("--audit-json", type=Path, required=True)
    p_pres.add_argument("--preserve-dir", type=Path, required=True)
    p_pres.add_argument("--manifest-json", type=Path, default=None)
    p_pres.add_argument("--attestations-json", type=Path, default=None)
    p_pres.add_argument("--authorized-keys", type=Path, default=None)
    p_pres.add_argument("--base-repo", type=Path, default=None)

    p_cred = sub.add_parser("audit-credentials", help="Verify external credential isolation without printing secrets")
    p_cred.add_argument("--deployment", type=Path, required=True)

    args = parser.parse_args(argv)
    try:
        if args.action == "inspect-mp-db":
            result = inspect_mp_db(
                args.mp_repo,
                deployment=args.deployment,
                container=args.container,
                require_roles=not args.no_require_roles,
                docker_cmd=shlex.split(args.docker_cmd),
            )
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["state"] != "partial_or_unknown" else 1
        if args.action == "inspect-sg-db":
            result = inspect_sg_db(
                args.sg_repo,
                deployment=args.deployment,
                container=args.container,
                docker_cmd=shlex.split(args.docker_cmd),
            )
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["state"] != "partial_or_unknown" else 1
        if args.action == "mp-init":
            result = init_mushroomprocess(
                args.mp_repo,
                deployment=args.deployment,
                container=args.container,
                provision_roles=args.provision_roles,
                load_example_recipe=args.load_example_recipe,
                docker_cmd=shlex.split(args.docker_cmd),
            )
            print(json.dumps(result, indent=2, sort_keys=True))
        elif args.action == "sg-init":
            result = init_signaturegate(
                args.sg_repo,
                deployment=args.deployment,
                container=args.container,
                admin_email=args.admin_email,
                admin_first_name=args.admin_first_name,
                admin_last_name=args.admin_last_name,
                docker_cmd=shlex.split(args.docker_cmd),
            )
            print(json.dumps(result, indent=2, sort_keys=True))
        elif args.action == "wp-init":
            result = init_wordpress_woo(
                args.deployment,
                woo_zip=args.woo_zip,
                woo_sha256=args.woo_sha256,
                skip_woo=args.skip_woo,
                admin_user=args.admin_user,
                docker_cmd=shlex.split(args.docker_cmd),
            )
            print(json.dumps(result, indent=2, sort_keys=True))
        elif args.action == "appsmith-verify":
            result = verify_appsmith_artifacts(
                mp_repo=args.mp_repo,
                sg_repo=args.sg_repo,
                deployment=args.deployment,
            )
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["ok"] else 1
        elif args.action == "audit-host":
            result = audit_host_checkouts(home_root=args.home_root, bundle_dirs=args.bundle_dir)
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["ok"] else 1
        elif args.action == "preserve-verify":
            result = verify_preservation(
                audit_json=args.audit_json,
                preserve_dir=args.preserve_dir,
                manifest_json=args.manifest_json,
                attestations_json=args.attestations_json,
                authorized_keys=args.authorized_keys,
                base_repo=args.base_repo,
            )
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["ok"] else 1
        elif args.action == "audit-credentials":
            result = audit_credentials(args.deployment)
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["ok"] else 1
    except CleanInstallError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
