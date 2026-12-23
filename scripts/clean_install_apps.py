#!/usr/bin/env python3
"""Clean-install application initialization, pre-reimage audit, and isolation checks.

Replaces fragile multi-stream shell pipelines with tested, single-stdin-stream
operations for:
- ``mp-init``: MushroomProcess manifest-ordered PostgreSQL schema bootstrap,
  relative ``\\ir`` include bundling, restricted role provisioning, and
  companion role verification.
- ``sg-init``: SignatureGate empty-database guard, authoritative ``db/schema.sql``,
  terminology seeds, and optional initial Directory Manager bootstrap.
- ``audit-host``: Owner-aware pre-reimage inventory of repositories, linked
  worktrees (``.git`` files), dirty/unpushed/detached refs, and ``*.bundle``
  archives, failing closed on any git inspection error.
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
import shlex
import subprocess
import sys
import tarfile
from typing import Any

INCLUDE_RE = re.compile(r"^\s*\\ir?\s+([^\s;]+)", re.MULTILINE)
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


MP_CONTAINER_SCRIPT = r"""set -euo pipefail
dir=$(mktemp -d)
chmod 700 "$dir"
trap 'rm -rf -- "$dir"' EXIT
tar -xf - -C "$dir"
psql_cmd=(psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB")
existing=$("${psql_cmd[@]}" -Atc "SELECT to_regclass('public.lots') IS NOT NULL")
[[ "$existing" == f ]] || { echo "ERROR: MushroomProcess schema already initialized (public.lots exists)" >&2; exit 1; }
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
if [[ -f "$dir/ROLE_PASSWORDS.tsv" ]]; then
  while IFS=$'\t' read -r role_name role_pw; do
    [[ -n "$role_name" && -n "$role_pw" ]] || continue
    "${psql_cmd[@]}" -v "role_name=$role_name" -v "role_pw=$role_pw" <<'SQL' >/dev/null
SELECT format('ALTER ROLE %I LOGIN PASSWORD %L', :'role_name', :'role_pw') \gexec
SQL
  done < "$dir/ROLE_PASSWORDS.tsv"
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
        role_ops = [
            "schema/pgsql/operations/066_shipping_provision.sql",
            "schema/pgsql/operations/074_catalog_provision.sql",
        ]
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
            for rname, rpw in effective_pws.items():
                if not re.fullmatch(r"[a-z0-9_]+", rname) or "\n" in rpw or "\t" in rpw or "\r" in rpw:
                    raise CleanInstallError(f"Unsafe role name or multiline password for {rname!r}")
            lines = [f"{r}\t{pw}" for r, pw in sorted(effective_pws.items())]
            extras["ROLE_PASSWORDS.tsv"] = ("\n".join(lines) + "\n").encode("utf-8")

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
        raise CleanInstallError(f"MushroomProcess initialization failed (exit {proc.returncode}): {stderr.strip()}")
    stdout = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else (proc.stdout or "")
    return {
        "status": "initialized",
        "manifest_files": len(rebuild_files),
        "bundled_files_including_includes": len(all_files),
        "roles_provisioned": provision_roles,
        "role_logins_configured": sorted(effective_pws),
        "example_recipe_loaded": load_example_recipe,
        "output": stdout.strip(),
    }


SG_CONTAINER_SCRIPT = r"""set -euo pipefail
dir=$(mktemp -d)
chmod 700 "$dir"
trap 'rm -rf -- "$dir"' EXIT
tar -xf - -C "$dir"
psql_cmd=(psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB")
existing=$("${psql_cmd[@]}" -Atc "SELECT to_regclass('public.members') IS NOT NULL")
[[ "$existing" == f ]] || { echo "ERROR: SignatureGate schema already initialized (public.members exists)" >&2; exit 1; }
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
                    digest = hashlib.sha256(bpath.read_bytes()).hexdigest()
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

    p_host = sub.add_parser("audit-host", help="Owner-aware pre-reimage checkout, worktree, and bundle audit")
    p_host.add_argument("--home-root", type=Path, default=Path("/home"))
    p_host.add_argument("--bundle-dir", action="append", type=Path, default=None)

    p_cred = sub.add_parser("audit-credentials", help="Verify external credential isolation without printing secrets")
    p_cred.add_argument("--deployment", type=Path, required=True)

    args = parser.parse_args(argv)
    try:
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
        elif args.action == "audit-host":
            result = audit_host_checkouts(home_root=args.home_root, bundle_dirs=args.bundle_dir)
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
