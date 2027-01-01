#!/usr/bin/env python3
"""GitHub App credential broker (#317 / PR #328) and issue lifecycle (#318 / PR #327) recovery tooling.

Integrates broker configuration/policy backup, secret-exclusion enforcement, post-restore
validation, synthetic clean-host fixtures, and interrupted-assignment recovery guidance
into the existing RootedOps recovery architecture without creating a parallel secret store.

Strict security invariants:
- Never commits, exports, logs, or restores the GitHub App private key material.
- Never restores expired or live installation tokens (/run/rootedops-github-broker/tokens.json).
- Never restores stale active assignments or leases (broker.db assignments / lifecycle_assignments).
- Never restores personal gh OAuth credentials (~/.config/gh/hosts.yml) or obsolete SSH deploy
  keys as a fallback for broker-managed worker assignments.
- Missing external GitHub App credentials never block unrelated clean-host installations.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = Path("/etc/rootedops/github-broker/config.json")
DEFAULT_STATE_DIR = Path("/var/lib/rootedops-github-broker")
DEFAULT_RUN_DIR = Path("/run/rootedops-github-broker")
DEFAULT_SYSTEMD_UNIT = Path("/etc/systemd/system/rootedops-github-broker.service")
DEFAULT_LIBEXEC_DIR = Path("/usr/local/libexec/rootedops-github")
DEFAULT_GH_SHIM = Path("/usr/local/bin/gh")

BACKUP_SCHEMA_VERSION = 1


def _broker():
    """The broker itself, so the database name, schema and policy format are never restated here."""
    spec = importlib.util.spec_from_file_location("omnigent_github_broker_for_recovery",
                                                  Path(__file__).resolve().parent / "omnigent_github_broker.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BROKER = _broker()
STATE_DB = BROKER.STATE_DB
POLICY_KIND = "rootedops.github_broker_policy"
LAUNCHER = "/usr/local/libexec/rootedops-github/omnigent_github_host.py"
DROPIN = ".config/systemd/user/omnigent-host.service.d/rootedops-github.conf"
OMNIGENT_VENV = ".local/opt/omnigent-v0.24.0/bin/python"
INSTALLED_PROGRAMS = ("omnigent_github_broker.py", "omnigent_github_client.py", "omnigent_github_host.py",
                      "omnigent_gh_access.py", "omnigent_github_launch.py",
                      "agentworks_capacity.py", "agentworks_admission.py", "agentworks_sessions.py",
                      "agentworks_reclaim.py", "agentworks_retirement.py")
INSTALLED_LINKS = {
    "usr/local/libexec/rootedops-github/git-credential-rootedops": "omnigent_github_client.py",
    "usr/local/libexec/rootedops-github/shims/gh": "omnigent_github_client.py",
    "usr/local/bin/rootedops-workspace": "omnigent_github_client.py",
    "usr/local/bin/rootedops-github": "omnigent_github_broker.py",
}

# Exact 5-bucket classification for all 15 broker recovery items (RootedOps #317 / PR #328).
BROKER_RECOVERY_INVENTORY: tuple[dict[str, str], ...] = (
    {
        "item": "broker_executables",
        "paths": "/usr/local/libexec/rootedops-github/{omnigent_github_broker.py,omnigent_github_client.py,omnigent_github_host.py,omnigent_gh_access.py,omnigent_github_launch.py,agentworks_capacity.py,agentworks_admission.py,agentworks_sessions.py,agentworks_reclaim.py,agentworks_retirement.py}, /usr/local/bin/{rootedops-github,rootedops-workspace}",
        "classification": "reconstructed_from_git",
        "mechanism": "scripts/install_omnigent_github_broker.sh install from the pinned RootedOps checkout; verify-installed compares each file",
    },
    {
        "item": "systemd_service_definition",
        "paths": "/etc/systemd/system/rootedops-github-broker.service",
        "classification": "reconstructed_from_git",
        "mechanism": "config/omnigent/rootedops-github-broker.service installed by install_omnigent_github_broker.sh",
    },
    {
        "item": "broker_configuration",
        "paths": "/etc/rootedops/github-broker/config.json",
        "classification": "restored_non_secret_config",
        "mechanism": "Non-secret config (app_id, installation_id, private_key path reference only, worker_accounts, operator_accounts) captured in meta/github-broker-backup.json; root:root 0600",
    },
    {
        "item": "github_app_and_installation_ids",
        "paths": "config.json (app_id, installation_id)",
        "classification": "restored_non_secret_config",
        "mechanism": "Restored with non-secret config.json and revalidated live via rootedops-github health",
    },
    {
        "item": "authorized_operator_and_worker_accounts",
        "paths": "config.json (operator_accounts, worker_accounts) + host Linux accounts",
        "classification": "restored_non_secret_config",
        "mechanism": "Linux accounts provisioned with distinct UIDs (no overlap between operators and workers); names restored in config.json",
    },
    {
        "item": "repository_authorization_policy",
        "paths": "/var/lib/rootedops-github-broker/broker.sqlite3 (repositories table)",
        "classification": "restored_non_secret_config",
        "mechanism": "Exported via rootedops-github export-policy into meta/github-broker-backup.json; re-imported via import-policy which re-discovers and verifies exact GitHub repository IDs",
    },
    {
        "item": "permission_profiles",
        "paths": "scripts/omnigent_github_broker.py (BASE, CAPABILITIES, ALIASES)",
        "classification": "reconstructed_from_git",
        "mechanism": "Code-defined profiles (read, contents, pulls, issues, checks, actions, workflows, develop, review) reconstructed from pinned Git checkout; workflows is authorized per repository and granted per assignment",
    },
    {
        "item": "worker_host_launcher_configuration",
        "paths": "~/.config/systemd/user/omnigent-host.service.d/rootedops-github.conf (one launcher for Claude Code, Codex, OpenCode and Antigravity); ~/.omnigent/config.yaml host identity",
        "classification": "restored_non_secret_config",
        "mechanism": "Drop-in rendered by render-host-dropin and checked by verify-worker-host; the host id and name in config.yaml are restored with the account and never regenerated",
    },
    {
        "item": "git_credential_helper_configuration",
        "paths": "/usr/local/libexec/rootedops-github/git-credential-rootedops",
        "classification": "reconstructed_from_git",
        "mechanism": "Symlink reconstructed by install_omnigent_github_broker.sh; per-workspace git config recreated by rootedops-workspace setup",
    },
    {
        "item": "native_gh_shim",
        "paths": "/usr/local/libexec/rootedops-github/shims/gh -> /usr/local/bin/gh",
        "classification": "reconstructed_from_git",
        "mechanism": "Explicitly enabled by scripts/install_omnigent_github_broker.sh --enable-gh-shim",
    },
    {
        "item": "workspace_authentication_configuration",
        "paths": "<workspace>/.git/rootedops-github.json + repo-local credential.helper / core.sshCommand=/bin/false",
        "classification": "recreated_dynamically",
        "mechanism": "Recreated dynamically by ai_workspace_cleanup.py / rootedops-workspace setup when provisioning or adopting managed workspaces",
    },
    {
        "item": "audit_metadata",
        "paths": "/var/lib/rootedops-github-broker/broker.sqlite3 (audit table summary)",
        "classification": "restored_non_secret_config",
        "mechanism": "Sanitized audit summary (event count, latest seq/timestamp) recorded in backup metadata; historical audit archives stay off-host and are not required to boot broker",
    },
    {
        "item": "github_app_private_key",
        "paths": "/etc/rootedops/github-app/private-key.pem",
        "classification": "restored_approved_secret_source",
        "mechanism": "Protected operator secret store only (root:root, mode 0600, root-owned parents); NEVER committed to Git, NEVER placed in ordinary backup tarballs or manifests",
    },
    {
        "item": "assignment_and_lease_state",
        "paths": "/var/lib/rootedops-github-broker/broker.sqlite3 (assignments table), /run/rootedops-github-broker/tokens.json",
        "classification": "intentionally_excluded",
        "mechanism": "Never restored on a rebuilt host; prevents reactivating stale assignments or expired tokens. Open fresh assignments via rootedops-github assign / ai_issue_lifecycle.py",
    },
    {
        "item": "runtime_sockets_and_temporary_files",
        "paths": "/run/rootedops-github-broker/broker.sock, ~/.cache/rootedops-github/",
        "classification": "recreated_dynamically",
        "mechanism": "Recreated dynamically by systemd RuntimeDirectory and managed harness launch",
    },
)

# Durable vs excluded classification for #318 issue-driven lifecycle (PR #327).
LIFECYCLE_RECOVERY_INVENTORY: tuple[dict[str, str], ...] = (
    {
        "item": "project_registry",
        "paths": "orchestration SQLite (lifecycle_projects table)",
        "classification": "restored_non_secret_config",
        "mechanism": "Durable non-secret project onboarding entries (repository, allowed profiles, branch rules, git_auth mode)",
    },
    {
        "item": "completion_receipts_and_archive_evidence",
        "paths": "orchestration SQLite (events: delivery_accepted / rootedops.completion_receipt) + off-host archive",
        "classification": "restored_non_secret_config",
        "mechanism": "Durable sanitized completion & publication receipts retained for audit and cleanup eligibility",
    },
    {
        "item": "active_lifecycle_assignments_and_leases",
        "paths": "orchestration SQLite (lifecycle_assignments active rows, shared quota reservations)",
        "classification": "intentionally_excluded",
        "mechanism": "Never auto-reactivated on a rebuilt host; interrupted work is checkpointed locally first, then reauthorized with a fresh assignment",
    },
    {
        "item": "personal_gh_oauth_and_obsolete_deploy_keys",
        "paths": "~/.config/gh/hosts.yml, ~/.ssh/id_* deploy keys + git insteadOf aliases",
        "classification": "intentionally_excluded",
        "mechanism": "Explicitly excluded as normal worker authentication; must never be silently restored as a fallback for managed assignments",
    },
)

SECRET_VALUE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pem_private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("github_token", re.compile(r"\b(?:ghs|gho|ghp|ghu|ghr)_[A-Za-z0-9_]{20,}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("jwt_bearer", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
)

FORBIDDEN_SECRET_KEYS = frozenset({
    "private_key_pem",
    "private_key_bytes",
    "token",
    "tokens",
    "access_token",
    "installation_token",
    "bearer_token",
    "oauth_token",
    "gh_token",
    "password",
    "client_secret",
    "assignments",
    "active_assignments",
})


class BrokerRecoveryError(RuntimeError):
    """Sanitized, actionable broker recovery error (never contains secret values)."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_digest(data: Any) -> str:
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def atomic_write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def assert_no_secrets(obj: Any, *, path: str = "$") -> None:
    """Recursively verify that no PEM key, GitHub token, JWT, or excluded assignment state appears."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in FORBIDDEN_SECRET_KEYS:
                raise BrokerRecoveryError("secret_or_excluded_field", f"Forbidden field {k!r} at {path}.{k}")
            assert_no_secrets(v, path=f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            assert_no_secrets(item, path=f"{path}[{idx}]")
    elif isinstance(obj, str):
        for label, pat in SECRET_VALUE_PATTERNS:
            if pat.search(obj):
                raise BrokerRecoveryError("secret_material_detected", f"Detected {label} at {path}")


def broker_source_status(repo_root: Path = ROOT) -> dict[str, Any]:
    """Check whether the broker and lifecycle files exist in the target checkout."""
    repo = Path(repo_root).resolve()
    broker_files = (
        "scripts/omnigent_github_broker.py",
        "scripts/omnigent_github_client.py",
        "scripts/omnigent_github_host.py",
        "scripts/omnigent_gh_access.py",
        "scripts/omnigent_github_launch.py",
        "scripts/agentworks_capacity.py",
        "scripts/agentworks_admission.py",
        "scripts/agentworks_sessions.py",
        "scripts/agentworks_reclaim.py",
        "scripts/agentworks_retirement.py",
        "scripts/install_omnigent_github_broker.sh",
        "config/omnigent/rootedops-github-broker.service",
        "config/omnigent/github-broker.json.example",
    )
    lifecycle_files = ("scripts/ai_issue_lifecycle.py",)
    missing_broker = [f for f in broker_files if not (repo / f).is_file()]
    missing_lifecycle = [f for f in lifecycle_files if not (repo / f).is_file()]
    return {
        "repo_root": str(repo),
        "broker_source_present": not missing_broker,
        "missing_broker_files": missing_broker,
        "lifecycle_source_present": not missing_lifecycle,
        "missing_lifecycle_files": missing_lifecycle,
    }


def verify_installed(repo_root: Path = ROOT, install_root: Path = Path("/")) -> dict[str, Any]:
    """Compare the installed programs, unit and links with the pinned checkout."""
    repo, root = Path(repo_root), Path(install_root)
    libexec = root / "usr/local/libexec/rootedops-github"
    expected = [(repo / "scripts" / name, libexec / name) for name in INSTALLED_PROGRAMS]
    expected.append((repo / "config/omnigent/rootedops-github-broker.service",
                     root / "etc/systemd/system/rootedops-github-broker.service"))
    problems = []
    for source, target in expected:
        try:
            if target.is_symlink() or target.read_bytes() != source.read_bytes():
                problems.append(f"installed_file_differs:{target}")
        except OSError:
            problems.append(f"installed_file_missing:{target}")
    for link, target in INSTALLED_LINKS.items():
        path = root / link
        if not (path.is_symlink() and os.readlink(path).endswith(("rootedops-github/" + target,
                                                                 "rootedops-github/shims/gh"))):
            problems.append(f"installed_link_missing:{path}")
    return {"ok": not problems, "problems": problems}


def _host_settings(home: Path) -> dict[str, str]:
    """server, host_id and name from the worker's Omnigent configuration (no credentials are read)."""
    try:
        text = (home / ".omnigent/config.yaml").read_text(encoding="utf-8")
    except OSError:
        return {}
    found = {}
    for key, pattern in (("server", r"^server:\s*(\S+)"), ("host_id", r"^\s+host_id:\s*(\S+)"),
                         ("name", r"^\s+name:\s*(\S+)")):
        match = re.search(pattern, text, re.MULTILINE)
        if match:
            found[key] = match.group(1).strip("'\"")
    return found


def render_host_dropin(home: Path, server: str | None = None) -> str:
    server = server or _host_settings(Path(home)).get("server")
    if not server or not re.fullmatch(r"https?://[A-Za-z0-9.\-:/_\[\]]+", server):
        raise BrokerRecoveryError("server_unknown", "Name the Omnigent server URL with --server")
    return f"[Service]\nExecStart=\nExecStart={home}/{OMNIGENT_VENV} -P {LAUNCHER} --server {server}\n"


def verify_worker_host(home: Path) -> dict[str, Any]:
    """The worker's host service runs the managed launcher under Omnigent 0.24.0 with its own identity."""
    home = Path(home)
    settings = _host_settings(home)
    problems = [f"host_identity_missing:{home}:{key}" for key in ("host_id", "name") if key not in settings]
    try:
        actual = (home / DROPIN).read_text(encoding="utf-8")
    except OSError:
        problems.append(f"host_dropin_missing:{home / DROPIN}")
    else:
        starts = [line[len("ExecStart="):].split() for line in actual.splitlines()
                  if line.startswith("ExecStart=") and line != "ExecStart="]
        command = starts[-1] if starts else []
        if command[:3] != [f"{home}/{OMNIGENT_VENV}", "-P", LAUNCHER]:
            problems.append(f"host_dropin_not_managed_launcher:{home / DROPIN}")
        elif settings.get("server") and command[3:] != ["--server", settings["server"]]:
            problems.append(f"host_dropin_server_differs:{home / DROPIN}")
    return {"ok": not problems, "problems": problems, "host": {k: settings.get(k) for k in ("host_id", "name")}}


def _check_private_file(path: Path, *, require_root: bool = True, check_parents: bool = False) -> list[str]:
    problems: list[str] = []
    if not path.exists():
        return [f"missing:{path}"]
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        return [f"not_regular_file:{path}"]
    if st.st_mode & 0o077:
        problems.append(f"unsafe_mode:{path}:{oct(st.st_mode & 0o777)}")
    if require_root and st.st_uid != 0:
        problems.append(f"not_root_owned:{path}:uid={st.st_uid}")
    if check_parents:
        cur = path.parent
        while True:
            pst = os.lstat(cur)
            if pst.st_mode & 0o022:
                problems.append(f"writable_parent:{cur}:{oct(pst.st_mode & 0o777)}")
            if require_root and pst.st_uid != 0:
                problems.append(f"non_root_parent:{cur}:uid={pst.st_uid}")
            if cur == cur.parent:
                break
            cur = cur.parent
    return problems


def _read_config(config_path: Path, *, require_root: bool = True) -> dict[str, Any]:
    problems = _check_private_file(config_path, require_root=require_root, check_parents=False)
    if problems:
        raise BrokerRecoveryError("invalid_config_permissions", ", ".join(problems))
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BrokerRecoveryError("unreadable_config", f"Cannot parse {config_path}: {type(exc).__name__}") from None
    if not isinstance(raw, dict):
        raise BrokerRecoveryError("invalid_config", "Broker config must be a JSON object")
    assert_no_secrets(raw, path="config")
    for key in ("app_id", "installation_id", "private_key", "worker_accounts"):
        if not raw.get(key):
            raise BrokerRecoveryError("incomplete_config", f"Broker config missing required key {key!r}")
    workers = list(raw.get("worker_accounts") or [])
    operators = list(raw.get("operator_accounts") or [])
    overlap = sorted(set(workers) & set(operators))
    if overlap:
        raise BrokerRecoveryError("account_overlap", f"Accounts cannot be both worker and operator: {', '.join(overlap)}")
    launch = {}
    if raw.get("launch"):  # approval settings and the provider's public key; neither is a secret
        launch["launch"] = raw["launch"]
        try:
            launch["launch_public_key_pem"] = Path(raw["launch"]["public_key"]).read_text(encoding="ascii")
        except (OSError, KeyError, ValueError):
            raise BrokerRecoveryError("launch_key_unreadable",
                                      "The launch section names a public key that cannot be read") from None
    return launch | {
        "app_id": int(raw["app_id"]),
        "installation_id": int(raw["installation_id"]),
        "private_key_path": str(raw["private_key"]),
        "worker_accounts": sorted(str(a) for a in workers),
        "operator_accounts": sorted(str(a) for a in operators),
    }


def _read_broker_db_policy(state_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read ONLY non-secret repositories policy and sanitized audit summary from the broker database."""
    db_path = state_dir / STATE_DB
    if not db_path.is_file():
        return ({"kind": POLICY_KIND, "repositories": {}},
                {"available": False, "event_count": 0, "latest_seq": None, "latest_at": None})
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        repos: dict[str, Any] = {}
        cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='repositories'")
        if cur.fetchone():
            for name, rec_json in conn.execute("SELECT name, record FROM repositories ORDER BY name"):
                rec = json.loads(rec_json)
                repos[str(name)] = {
                    "id": rec.get("id"),
                    "accounts": sorted(rec.get("accounts") or []),
                    "capabilities": sorted(rec.get("capabilities") or []),
                }
        audit_summary: dict[str, Any] = {"available": False, "event_count": 0, "latest_seq": None, "latest_at": None}
        cur_a = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='audit'")
        if cur_a.fetchone():
            row = conn.execute("SELECT count(*), max(seq), max(at) FROM audit").fetchone()
            audit_summary = {
                "available": True,
                "event_count": int(row[0] or 0),
                "latest_seq": row[1],
                "latest_at": row[2],
            }
        return {"kind": POLICY_KIND, "repositories": repos}, audit_summary
    finally:
        conn.close()


def _read_lifecycle_durable_state(orchestration_db: Path | None) -> dict[str, Any]:
    """Capture ONLY durable non-secret #318 project registry & completion receipt digests (never active leases)."""
    if orchestration_db is None or not orchestration_db.is_file():
        return {"captured": False, "projects": {}, "completion_receipt_count": 0}
    conn = sqlite3.connect(f"file:{orchestration_db}?mode=ro", uri=True)
    try:
        projects: dict[str, Any] = {}
        cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='lifecycle_projects'")
        if cur.fetchone():
            for key, rec_json in conn.execute("SELECT project_key, record FROM lifecycle_projects ORDER BY project_key"):
                rec = json.loads(rec_json)
                projects[str(key)] = {
                    "repository": rec.get("repository"),
                    "repository_id": rec.get("repository_id"),
                    "git_auth": rec.get("git_auth"),
                    "profiles": sorted(rec.get("profiles") or []),
                    "default_branch": rec.get("default_branch"),
                }
        receipt_count = 0
        cur_ev = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='events'")
        if cur_ev.fetchone():
            row = conn.execute("SELECT count(*) FROM events WHERE kind = 'delivery_accepted'").fetchone()
            receipt_count = int(row[0] or 0)
        return {
            "captured": True,
            "projects": projects,
            "completion_receipt_count": receipt_count,
            "excluded_tables": ["lifecycle_assignments", "reservations"],
        }
    finally:
        conn.close()


def capture_backup(
    *,
    config_path: Path = DEFAULT_CONFIG_PATH,
    state_dir: Path = DEFAULT_STATE_DIR,
    output_path: Path,
    orchestration_db: Path | None = None,
    require_root: bool = True,
) -> dict[str, Any]:
    """Capture sanitized non-secret broker configuration, repository policy, and durable lifecycle metadata."""
    cfg = _read_config(config_path, require_root=require_root)
    policy, audit_summary = _read_broker_db_policy(state_dir)
    lifecycle = _read_lifecycle_durable_state(orchestration_db)

    payload: dict[str, Any] = {
        "schema_version": BACKUP_SCHEMA_VERSION,
        "captured_utc": utc_now(),
        "config": cfg,
        "policy": policy,
        "audit_summary": audit_summary,
        "lifecycle": lifecycle,
        "excluded_by_policy": [
            "github_app_private_key_material",
            "runtime_installation_tokens",
            "broker_active_assignments_and_leases",
            "lifecycle_active_assignments",
            "worker_personal_gh_oauth_credentials",
            "legacy_ssh_deploy_keys",
        ],
    }
    assert_no_secrets(payload)
    payload["payload_sha256"] = canonical_digest({k: v for k, v in payload.items() if k != "payload_sha256"})
    atomic_write_private(output_path, json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return {"ok": True, "output": str(output_path), "payload_sha256": payload["payload_sha256"],
            "repository_count": len(policy["repositories"]), "project_count": len(lifecycle["projects"])}


def validate_backup_file(path: Path) -> dict[str, Any]:
    """Validate a captured meta/github-broker-backup.json archive and fail closed on any secret leak."""
    if not path.is_file() or path.is_symlink():
        raise BrokerRecoveryError("missing_backup", f"Broker backup file missing or symlink: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BrokerRecoveryError("invalid_backup_json", f"Cannot parse broker backup: {type(exc).__name__}") from None
    if not isinstance(data, dict) or data.get("schema_version") != BACKUP_SCHEMA_VERSION:
        raise BrokerRecoveryError("unsupported_schema", f"Unsupported broker backup schema_version: {data.get('schema_version')!r}")
    assert_no_secrets(data)
    expected_sha = data.get("payload_sha256")
    actual_sha = canonical_digest({k: v for k, v in data.items() if k != "payload_sha256"})
    if expected_sha != actual_sha:
        raise BrokerRecoveryError("digest_mismatch", "Broker backup payload_sha256 does not match content")
    cfg = data.get("config") or {}
    for k in ("app_id", "installation_id", "private_key_path", "worker_accounts"):
        if not cfg.get(k):
            raise BrokerRecoveryError("incomplete_backup_config", f"Broker backup missing config.{k}")
    policy = data.get("policy") or {}
    if policy.get("kind") != POLICY_KIND or not isinstance(policy.get("repositories"), dict):
        raise BrokerRecoveryError("invalid_backup_policy", "Broker backup missing policy.repositories mapping")
    return {
        "ok": True,
        "payload_sha256": actual_sha,
        "app_id": cfg["app_id"],
        "installation_id": cfg["installation_id"],
        "repository_count": len(policy["repositories"]),
    }


def validate_private_key(
    key_path: Path,
    *,
    require_root: bool = True,
    runner=subprocess.run,
) -> tuple[bool, list[str]]:
    """Verify private key permissions and cryptographic PEM structure without reading/printing key bytes."""
    problems = _check_private_file(key_path, require_root=require_root, check_parents=require_root)
    if problems:
        return False, problems
    res = runner(["openssl", "pkey", "-in", str(key_path), "-check", "-noout"], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        return False, [f"invalid_private_key_pem:{key_path}"]
    return True, []


def scan_worker_hygiene(
    *,
    worker_homes: list[Path] | None = None,
    managed_workspaces: list[Path] | None = None,
    state_dir: Path = DEFAULT_STATE_DIR,
    run_dir: Path = DEFAULT_RUN_DIR,
    after_restore: bool = False,
) -> dict[str, Any]:
    """Audit restored/rebuilt worker environment for forbidden tokens, stale assignments, gh OAuth, or SSH fallback."""
    findings: list[str] = []

    tokens_file = run_dir / "tokens.json"
    if after_restore and tokens_file.exists():
        findings.append(f"stale_runtime_tokens_present:{tokens_file}")

    db_path = state_dir / STATE_DB
    if after_restore and db_path.is_file():
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='assignments'")
            if cur.fetchone():
                active = conn.execute(
                    "SELECT count(*) FROM assignments WHERE state IN ('active', 'suspended')"
                ).fetchone()[0]
                if active:
                    findings.append(f"stale_assignments_restored:count={active}")
        finally:
            conn.close()

    for home in worker_homes or []:
        gh_hosts = home / ".config/gh/hosts.yml"
        if gh_hosts.exists():
            findings.append(f"personal_gh_oauth_present:{gh_hosts}")
        gitconfig = home / ".gitconfig"
        if gitconfig.is_file():
            try:
                text = gitconfig.read_text(encoding="utf-8", errors="replace")
                if "git@github-" in text and "insteadOf" in text:
                    findings.append(f"legacy_deploy_key_insteadof_present:{gitconfig}")
            except OSError:
                findings.append(f"unreadable_gitconfig:{gitconfig}")

    for ws in managed_workspaces or []:
        git_dir = ws / ".git"
        if git_dir.is_file():
            raw = git_dir.read_text(encoding="utf-8", errors="replace").strip()
            if raw.startswith("gitdir:"):
                git_dir = (ws / raw[7:].strip()).resolve()
        marker = git_dir / "rootedops-github.json"
        if not marker.is_file():
            findings.append(f"missing_broker_workspace_marker:{ws}")
            continue
        if (ws / ".git").is_dir():
            cfg_res = subprocess.run(
                ["git", "-C", str(ws), "config", "--local", "--get", "core.sshCommand"],
                capture_output=True, text=True, check=False,
            )
            if cfg_res.stdout.strip() != "/bin/false":
                findings.append(f"ssh_fallback_not_disabled:{ws}")
            http_res = subprocess.run(
                ["git", "-C", str(ws), "config", "--local", "--get", "credential.useHttpPath"],
                capture_output=True, text=True, check=False,
            )
            if http_res.stdout.strip().lower() != "true":
                findings.append(f"credential_use_http_path_disabled:{ws}")

    return {"ok": not findings, "findings": findings}


def verify_broker(
    *,
    repo_root: Path = ROOT,
    config_path: Path = DEFAULT_CONFIG_PATH,
    state_dir: Path = DEFAULT_STATE_DIR,
    run_dir: Path = DEFAULT_RUN_DIR,
    after_restore: bool = False,
    synthetic: bool = False,
    check_live_health: bool = False,
    worker_homes: list[Path] | None = None,
    managed_workspaces: list[Path] | None = None,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Read-only verification of broker installation, config, private key, hygiene, and optional live health."""
    src = broker_source_status(repo_root)
    try:
        configured = config_path.exists()
    except PermissionError:
        return {"ok": False, "status": "config_unreadable", "source_status": src,
                "error": "the broker configuration directory cannot be read; run as root"}
    if not configured:
        return {
            "ok": True,
            "status": "unconfigured",
            "reason": "Broker configuration absent; external GitHub App credentials not configured on this host",
            "source_status": src,
            "requires_external_credentials": True,
        }

    problems: list[str] = []
    require_root = not synthetic
    try:
        cfg = _read_config(config_path, require_root=require_root)
    except BrokerRecoveryError as exc:
        return {"ok": False, "status": "config_invalid", "error": str(exc), "source_status": src}

    key_ok, key_problems = validate_private_key(Path(cfg["private_key_path"]), require_root=require_root, runner=runner)
    if not key_ok:
        problems.extend(key_problems)

    hygiene = scan_worker_hygiene(
        worker_homes=worker_homes,
        managed_workspaces=managed_workspaces,
        state_dir=state_dir,
        run_dir=run_dir,
        after_restore=after_restore,
    )
    if not hygiene["ok"]:
        problems.extend(hygiene["findings"])

    policy, audit_summary = _read_broker_db_policy(state_dir)
    live_health = None
    if check_live_health:
        if not src["broker_source_present"]:
            problems.append("dependency_pending_pr328:broker_source_absent")
        else:
            try:
                res = runner(["rootedops-github", "health"], capture_output=True, text=True, check=False)
            except OSError:
                res = subprocess.CompletedProcess([], 127, "", "")
            if res.returncode != 0:
                problems.append(f"live_health_failed:exit={res.returncode}")
            else:
                try:
                    live_health = json.loads(res.stdout)
                except ValueError:
                    problems.append("live_health_unreadable_json")
                else:
                    if live_health.get("app_id") != cfg["app_id"] or live_health.get("installation_id") != cfg["installation_id"]:
                        problems.append("live_health_app_installation_mismatch")

    ok = not problems
    status = "verified" if ok else "failed"
    return {
        "ok": ok,
        "status": status,
        "synthetic": synthetic,
        "after_restore": after_restore,
        "source_status": src,
        "config": cfg,
        "repository_count": len(policy["repositories"]),
        "audit_summary": audit_summary,
        "hygiene": hygiene,
        "live_health": live_health,
        "problems": problems,
        "state_digest": canonical_digest({
            "status": status,
            "config": cfg,
            "policy": policy,
            "problems": sorted(problems),
        }),
    }


def prepare_synthetic_fixture(output_dir: Path, *, runner=subprocess.run) -> dict[str, Any]:
    """Create a self-contained, credential-free synthetic broker fixture for isolated Test3 testing."""
    root = output_dir.resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)
    etc_broker = root / "etc/github-broker"
    etc_app = root / "etc/github-app"
    state_dir = root / "state"
    run_dir = root / "run"
    for d in (etc_broker, etc_app, state_dir, run_dir):
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(d, 0o700)

    key_path = etc_app / "synthetic-test-key.pem"
    res = runner(["openssl", "genrsa", "-out", str(key_path), "2048"], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise BrokerRecoveryError("synthetic_key_failed", "openssl genrsa failed for synthetic fixture")
    os.chmod(key_path, 0o600)

    config_path = etc_broker / "config.json"
    cfg = {
        "app_id": 999001,
        "installation_id": 999002,
        "private_key": str(key_path),
        "worker_accounts": ["ai-dank", "ai-rooted", "ai-edanks"],
        "operator_accounts": ["rootedops"],
        "state_dir": str(state_dir),
        "run_dir": str(run_dir),
    }
    atomic_write_private(config_path, json.dumps(cfg, indent=2, sort_keys=True) + "\n")

    # The broker's own schema, with one synthetic authorized repository and no assignments.
    db_path = state_dir / STATE_DB
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(BROKER.SCHEMA)
        repo_rec = {"id": 9990001, "accounts": ["ai-dank", "ai-rooted"], "capabilities": ["read", "contents", "pulls", "issues"]}
        conn.execute(
            "INSERT OR REPLACE INTO repositories (name, record) VALUES (?, ?)",
            ("example-org/synthetic-repo", json.dumps(repo_rec, sort_keys=True)),
        )
        conn.execute(
            "INSERT INTO audit (at, event, detail) VALUES (?, ?, ?)",
            (utc_now(), "synthetic_fixture_created", json.dumps({"synthetic": True})),
        )
        conn.commit()
    finally:
        conn.close()
    os.chmod(db_path, 0o600)

    backup_json = root / "github-broker-backup.json"
    cap = capture_backup(config_path=config_path, state_dir=state_dir, output_path=backup_json, require_root=False)
    val = validate_backup_file(backup_json)
    ver = verify_broker(config_path=config_path, state_dir=state_dir, run_dir=run_dir, after_restore=True, synthetic=True, runner=runner)
    return {
        "ok": bool(cap["ok"] and val["ok"] and ver["ok"]),
        "fixture_root": str(root),
        "config_path": str(config_path),
        "private_key_path": str(key_path),
        "state_dir": str(state_dir),
        "run_dir": str(run_dir),
        "backup_path": str(backup_json),
        "backup_sha256": val["payload_sha256"],
        "verify_status": ver["status"],
    }


def recover_interrupted_plan(*, task_id: str, workspace: str, repository: str, account: str) -> dict[str, Any]:
    """Emit the two-phase interrupted-assignment recovery contract preserving recovery vs publication separation."""
    return {
        "ok": True,
        "task_id": task_id,
        "account": account,
        "workspace": workspace,
        "repository": repository,
        "policy": "Recover interrupted work locally first (no GitHub credentials required); publish/resume only under fresh operator authorization and newly minted broker tokens.",
        "phase_1_local_recovery_no_credentials": [
            f"python3 scripts/ai_manual_task_recovery.py inspect --workspace {workspace}",
            f"python3 scripts/ai_manual_task_recovery.py checkpoint --workspace {workspace} --task-id {task_id} "
            "--harness HARNESS --session-id SESSION --recovery-branch recovery/NAME  (dry run; add --apply)",
            "Confirm no stale broker tokens or personal ~/.config/gh/hosts.yml credentials exist in the worker account.",
        ],
        "phase_2_fresh_authorization_for_publication_or_resume": [
            "rootedops-github health",
            f"rootedops-github assign <new-assignment-id> --account {account} --workspace {workspace} --repository {repository}=develop,issues --task {task_id}",
            "rootedops-github bind <new-assignment-id> <new-omnigent-session-id>",
            "Publish verified recovery checkpoint branch only with explicit operator approval; never reuse pre-rebuild tokens or obsolete SSH deploy keys.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p_inv = sub.add_parser("inventory", help="Print classified broker & #318 lifecycle recovery inventory")
    p_inv.add_argument("--repo", type=Path, default=ROOT)

    p_cap = sub.add_parser("capture-backup", help="Capture sanitized non-secret broker config & repository policy")
    p_cap.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    p_cap.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    p_cap.add_argument("--orchestration-db", type=Path, default=None)
    p_cap.add_argument("--output", type=Path, required=True)
    p_cap.add_argument("--allow-non-root", action="store_true")

    p_val = sub.add_parser("validate-backup", help="Validate a captured github-broker-backup.json and reject secret leaks")
    p_val.add_argument("backup_file", type=Path)

    p_ver = sub.add_parser("verify", help="Verify broker configuration, private key permissions, and post-restore hygiene")
    p_ver.add_argument("--repo", type=Path, default=ROOT)
    p_ver.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    p_ver.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    p_ver.add_argument("--run-dir", type=Path, default=DEFAULT_RUN_DIR)
    p_ver.add_argument("--after-restore", action="store_true")
    p_ver.add_argument("--synthetic", action="store_true")
    p_ver.add_argument("--check-live-health", action="store_true")
    p_ver.add_argument("--worker-home", action="append", type=Path, default=[])
    p_ver.add_argument("--workspace", action="append", type=Path, default=[])

    p_syn = sub.add_parser("prepare-synthetic", help="Generate credential-free synthetic broker fixture for Test3")
    p_syn.add_argument("--output-dir", type=Path, required=True)

    p_ins = sub.add_parser("verify-installed", help="Compare installed broker files with the pinned checkout")
    p_ins.add_argument("--repo", type=Path, default=ROOT)
    p_ins.add_argument("--install-root", type=Path, default=Path("/"))

    p_host = sub.add_parser("verify-worker-host", help="Check a worker's Omnigent host launcher drop-in")
    p_host.add_argument("--home", type=Path, required=True)

    p_drop = sub.add_parser("render-host-dropin", help="Print a worker's host launcher drop-in")
    p_drop.add_argument("--home", type=Path, required=True)
    p_drop.add_argument("--server")

    p_pol = sub.add_parser("extract-policy", help="Write a validated backup's policy for import-policy")
    p_pol.add_argument("backup_file", type=Path)
    p_pol.add_argument("--output", type=Path, required=True)

    p_rec = sub.add_parser("recover-interrupted-plan", help="Emit two-phase interrupted worker assignment recovery plan")
    p_rec.add_argument("--task-id", required=True)
    p_rec.add_argument("--workspace", required=True)
    p_rec.add_argument("--repository", required=True)
    p_rec.add_argument("--account", required=True)

    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.command == "inventory":
            out = {
                "ok": True,
                "source_status": broker_source_status(args.repo),
                "broker_inventory": list(BROKER_RECOVERY_INVENTORY),
                "lifecycle_inventory": list(LIFECYCLE_RECOVERY_INVENTORY),
            }
        elif args.command == "capture-backup":
            out = capture_backup(
                config_path=args.config,
                state_dir=args.state_dir,
                output_path=args.output,
                orchestration_db=args.orchestration_db,
                require_root=not args.allow_non_root,
            )
        elif args.command == "validate-backup":
            out = validate_backup_file(args.backup_file)
        elif args.command == "verify-installed":
            out = verify_installed(args.repo, args.install_root)
        elif args.command == "verify-worker-host":
            out = verify_worker_host(args.home)
        elif args.command == "render-host-dropin":
            print(render_host_dropin(args.home, args.server), end="")
            return 0
        elif args.command == "extract-policy":
            validate_backup_file(args.backup_file)
            policy = json.loads(args.backup_file.read_text(encoding="utf-8"))["policy"]
            atomic_write_private(args.output, json.dumps(policy, indent=2, sort_keys=True) + "\n")
            out = {"ok": True, "output": str(args.output), "repository_count": len(policy["repositories"])}
        elif args.command == "verify":
            out = verify_broker(
                repo_root=args.repo,
                config_path=args.config,
                state_dir=args.state_dir,
                run_dir=args.run_dir,
                after_restore=args.after_restore,
                synthetic=args.synthetic,
                check_live_health=args.check_live_health,
                worker_homes=args.worker_home,
                managed_workspaces=args.workspace,
            )
        elif args.command == "prepare-synthetic":
            out = prepare_synthetic_fixture(args.output_dir)
        elif args.command == "recover-interrupted-plan":
            out = recover_interrupted_plan(
                task_id=args.task_id,
                workspace=args.workspace,
                repository=args.repository,
                account=args.account,
            )
        else:
            raise BrokerRecoveryError("unknown_command", str(args.command))
    except BrokerRecoveryError as exc:
        print(json.dumps({"ok": False, "error": exc.code, "message": exc.message}, indent=2, sort_keys=True))
        return 1

    print(json.dumps(out, indent=2, sort_keys=True))
    return 0 if out.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
