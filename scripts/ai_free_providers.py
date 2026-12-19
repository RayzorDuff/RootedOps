#!/usr/bin/env python3
"""Repository-managed OpenCode 2.x free inference provider configuration (#195).

Manages account-local ``~/.config/opencode/opencode.json`` without storing
secret values, introducing paid intermediary services, or overwriting existing
OpenRouter / Dell / user provider entries.

Design guarantees:

* Uses the OpenCode 2.x schema (``providers``, ``settings.baseURL``, ``env``,
  ``limit.{context,output}``, ``capabilities.{tools,input,output}``, and
  ``policies`` with ``provider.use`` instead of legacy v1 keys).
* Providers remain disabled (``effect: "deny"``) until explicitly enabled AND
  their required credential environment variable(s) exist locally.
* Never reads, echoes, logs, or writes credential values; checks presence only.
* Enforces zero-cost allowlists: paid models (for example OpenRouter models
  without ``:free`` or verified zero pricing) are rejected.
* Distinguishes dynamic routers (``openrouter/free``) from exact pinned models.
* Atomic ``0600`` writes with timestamped backup and explicit ``rollback``.
* Routine status/inventory consumes zero inference tokens. Bounded catalog
  metadata checks use read-only ``GET`` endpoints only; live synthetic probes
  require explicit ``--confirm-zero-cost`` opt-in.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_CATALOG = Path(__file__).resolve().parents[1] / "docs" / "ai" / "free-inference-providers.json"
OPENCODE_SCHEMA = "https://opencode.ai/config.json"
TARGET_OPENCODE_VERSION = "2.0.32"
ALLOWED_OPENCODE_PACKAGES = frozenset({
    "@opencode/ai/providers/google",
    "@opencode/ai/providers/openrouter",
    "@opencode/ai/providers/openai-compatible",
    "@opencode/ai/providers/groq",
})
ENV_PLACEHOLDER = re.compile(r"\{env:[A-Z][A-Z0-9_]*\}|\$\{[A-Z][A-Z0-9_]*\}")
SECRET_KEY_NAMES = frozenset({"apiKey", "api_key", "token", "bearer", "authorization", "secret", "password"})
SECRET_VALUE_RE = re.compile(
    r"(?:sk-or-v1-[A-Za-z0-9]{16,}|gsk_[A-Za-z0-9]{16,}|nvapi-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,})"
)
ENV_VAR_RE = re.compile(r"[A-Z][A-Z0-9_]{2,63}")
# OpenCode substitutes ``{file:/abs/path}`` with the file's content at load time.
# Only absolute, normalised paths without whitespace or traversal are accepted.
FILE_REFERENCE = re.compile(r"\{file:(/[A-Za-z0-9._/@+-]{1,4095})\}")
# Literal ``apiKey`` values known to carry no secret (OpenAI-compatible local
# servers such as the Dell Ollama endpoint require a non-empty dummy key).
NON_SECRET_PLACEHOLDERS = frozenset({"local-only"})
SECRETS_DIR_NAME = ".config/opencode-secrets"
OPENROUTER_FREE_ROUTER = "openrouter/free"
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
MAX_RESPONSE = 8 * 1024 * 1024
TIMEOUT = 15


class ProviderConfigError(ValueError):
    """Fail-closed validation or IO error for free provider configuration."""

    def __init__(self, code: str, detail: str, **facts):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.facts = facts

    def as_dict(self) -> dict:
        out = {"error": self.code, "detail": self.detail}
        if self.facts:
            out["facts"] = self.facts
        return out


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def default_config_path(home: Path | None = None) -> Path:
    root = home or Path.home()
    return root / ".config" / "opencode" / "opencode.json"


def backup_dir_for(config_path: Path) -> Path:
    return config_path.parent / "backups"


def load_catalog(path: Path | None = None) -> dict:
    src = Path(path or DEFAULT_CATALOG)
    data = json.loads(src.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ProviderConfigError("catalog_invalid", "free provider catalog schema_version must be 1")
    providers = data.get("providers")
    if not isinstance(providers, list) or not providers:
        raise ProviderConfigError("catalog_invalid", "free provider catalog requires a non-empty providers list")
    seen = set()
    for p in providers:
        pid = p.get("provider_id")
        if not isinstance(pid, str) or not pid or pid in seen:
            raise ProviderConfigError("catalog_invalid", f"invalid or duplicate provider_id: {pid!r}")
        seen.add(pid)
        if p.get("opencode_package") not in ALLOWED_OPENCODE_PACKAGES:
            raise ProviderConfigError("catalog_invalid", f"unsupported package for {pid}")
        for var in p.get("env_vars", []):
            if not isinstance(var, str) or not ENV_VAR_RE.fullmatch(var):
                raise ProviderConfigError("catalog_invalid", f"invalid env var name for {pid}: {var!r}")
    return data


def detect_opencode_cli() -> dict:
    """Detect installed opencode CLI version without altering anything."""
    exe = shutil.which("opencode")
    if not exe:
        return {"installed": False, "path": None, "version": None, "target_version": TARGET_OPENCODE_VERSION}
    try:
        proc = subprocess.run(
            [exe, "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
        raw = (proc.stdout or proc.stderr or "").strip()
        match = re.search(r"(\d+\.\d+\.\d+(?:[-.][0-9A-Za-z]+)*)", raw)
        version = match.group(1) if match else None
        return {
            "installed": True,
            "path": exe,
            "version": version,
            "target_version": TARGET_OPENCODE_VERSION,
            "matches_target": version == TARGET_OPENCODE_VERSION,
        }
    except (OSError, subprocess.SubprocessError):
        return {"installed": True, "path": exe, "version": None, "target_version": TARGET_OPENCODE_VERSION}


def stored_opencode_provider_ids(home: Path | None = None) -> set[str]:
    """Provider IDs in this account's OpenCode credential store (names only, values never read out).

    Omnigent 0.24.0 seeds this store into every per-session OpenCode server, so a
    key saved with ``opencode auth login`` reaches native sessions without env
    passthrough. The legacy ``auth.json`` and the v2 ``opencode.db`` are checked.
    """
    base = Path(os.environ.get("XDG_DATA_HOME") or (home or Path.home()) / ".local" / "share") / "opencode"
    ids: set[str] = set()
    try:
        data = json.loads((base / "auth.json").read_text(encoding="utf-8"))
        if isinstance(data, dict):
            ids |= {str(k) for k, v in data.items() if v}
    except (OSError, ValueError):
        pass
    db = base / "opencode.db"
    if db.is_file():
        import sqlite3
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            try:
                tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                for table in ("credential", "credentials", "auth"):
                    if table in tables:
                        cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
                        col = next((c for c in ("provider_id", "providerID", "provider", "id") if c in cols), None)
                        if col:
                            ids |= {str(r[0]) for r in con.execute(f"SELECT {col} FROM {table}") if r[0]}
            finally:
                con.close()
        except sqlite3.Error:
            pass
    return ids


def parse_file_reference(value) -> Path | None:
    """Return the referenced path of an exact ``{file:/abs/path}`` value, else None."""
    if not isinstance(value, str):
        return None
    m = FILE_REFERENCE.fullmatch(value.strip())
    if not m:
        return None
    path = m.group(1)
    if any(part in ("", ".", "..") for part in path.split("/")[1:]):
        return None
    return Path(path)


def check_key_file(path: Path, *, uid: int | None = None) -> dict:
    """Validate a referenced key file without reading it: owner, mode, type, size.

    The file must be a regular non-symlink owned by this account with no group
    or other permissions, inside a parent directory that is also private.
    """
    uid = os.getuid() if uid is None else uid
    out = {"path": str(path), "ok": False, "reason": None}
    try:
        st = os.lstat(path)
    except OSError:
        return dict(out, reason="key_file_missing")
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return dict(out, reason="key_file_not_regular")
    if st.st_uid != uid:
        return dict(out, reason="key_file_foreign_owner")
    if stat.S_IMODE(st.st_mode) & 0o077:
        return dict(out, reason="key_file_mode_too_open")
    if st.st_size == 0:
        return dict(out, reason="key_file_empty")
    try:
        pst = os.lstat(path.parent)
    except OSError:
        return dict(out, reason="key_dir_missing")
    if stat.S_ISLNK(pst.st_mode) or pst.st_uid != uid or stat.S_IMODE(pst.st_mode) & 0o077:
        return dict(out, reason="key_dir_not_private")
    return dict(out, ok=True)


def configured_key_reference(config: dict | None, provider_id: str) -> Path | None:
    providers = (config or {}).get("providers") or {}
    entry = providers.get(provider_id) if isinstance(providers, dict) else None
    settings = entry.get("settings") if isinstance(entry, dict) else None
    return parse_file_reference(settings.get("apiKey")) if isinstance(settings, dict) else None


def credential_presence(provider: dict, env: dict | None = None, stored: set[str] | None = None,
                        config: dict | None = None) -> dict:
    """Check, in order: an account-local ``{file:}`` reference in the provider's
    settings, the account's OpenCode credential store, then environment
    variables. Never reads or returns credential values."""
    ref = configured_key_reference(config, provider["provider_id"])
    if ref is not None:
        check = check_key_file(ref)
        return {"required_env_vars": list(provider.get("env_vars") or []), "env_var_present": {},
                "credential_available": check["ok"],
                "credential_source": "opencode_file_reference" if check["ok"] else "file_reference_invalid",
                "credential_reference_problem": check["reason"]}
    if stored is not None and provider["provider_id"] in stored:
        return {"required_env_vars": list(provider.get("env_vars") or []), "env_var_present": {},
                "credential_available": True, "credential_source": "opencode_credential_store"}
    source = os.environ if env is None else env
    vars_required = list(provider.get("env_vars") or [])
    present = {}
    for name in vars_required:
        val = source.get(name)
        present[name] = bool(isinstance(val, str) and val.strip())
    all_present = bool(vars_required) and all(present.values())
    return {
        "required_env_vars": vars_required,
        "env_var_present": present,
        "credential_available": all_present,
        "credential_source": ("env:" + ",".join(vars_required)) if all_present else "absent",
    }


def check_omnigent_env_passthrough(catalog: dict, env: dict | None = None) -> dict:
    """Report Omnigent v0.24.0 opencode_native env-passthrough gaps (no secret values)."""
    finding = catalog.get("omnigent_env_passthrough_finding") or {}
    missing = list(finding.get("missing_for_free_providers") or [])
    source = os.environ if env is None else env
    configured_raw = source.get("OMNIGENT_RUNNER_ENV_PASSTHROUGH", "")
    configured = {item.strip() for item in configured_raw.split(",") if item.strip()}
    still_missing = [name for name in missing if name not in configured]
    return {
        "omnigent_version": finding.get("omnigent_version"),
        "source_file": finding.get("source_file"),
        "required_for_free_providers": missing,
        "configured_in_passthrough": sorted(configured & set(missing)),
        "dropped_by_default": still_missing,
        "remediation": finding.get("remediation"),
    }


def is_zero_cost_model_id(provider: dict, model_id: str, *, verified_zero_price: set[str] | None = None) -> bool:
    """Check whether *model_id* passes zero-cost enforcement for *provider*."""
    pid = provider["provider_id"]
    allowlist = {m["id"] for m in provider.get("free_models", []) if m.get("free_verified") is True}
    if verified_zero_price:
        allowlist |= verified_zero_price
    if pid == "openrouter":
        return model_id == OPENROUTER_FREE_ROUTER or model_id.endswith(":free") or model_id in allowlist
    if provider.get("paid_models_present"):
        catalog_ids = {m["id"] for m in provider.get("free_models", [])}
        return model_id in catalog_ids or model_id in allowlist
    return True


def is_dynamic_router(provider_id: str, model_id: str) -> bool:
    """Distinguish OpenRouter's dynamic free-model router from an exact pinned model."""
    bare = model_id.split("/", 1)[1] if provider_id == "openrouter" and model_id.startswith("openrouter/") else model_id
    return provider_id == "openrouter" and (model_id == OPENROUTER_FREE_ROUTER or bare == OPENROUTER_FREE_ROUTER)


def _scan_for_secrets(obj, path: str = "$") -> list[str]:
    issues = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in SECRET_KEY_NAMES and isinstance(v, str) and v.strip():
                # Allow pure env placeholders like ${VAR_NAME}, exact absolute
                # {file:/path} references and the known non-secret apiKey
                # placeholders; anything else is treated as a credential.
                value = v.strip()
                if not (ENV_PLACEHOLDER.fullmatch(value) or parse_file_reference(value) is not None
                        or (k == "apiKey" and value in NON_SECRET_PLACEHOLDERS)):
                    issues.append(f"{path}.{k}: hardcoded secret-like key rejected")
            issues.extend(_scan_for_secrets(v, f"{path}.{k}"))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            issues.extend(_scan_for_secrets(item, f"{path}[{i}]"))
    elif isinstance(obj, str) and SECRET_VALUE_RE.search(obj):
        issues.append(f"{path}: value matches a provider API key pattern")
    return issues


def validate_base_url(url: str) -> None:
    """Require HTTPS (or loopback HTTP for local endpoints like Dell Ollama)."""
    if not isinstance(url, str) or not url:
        raise ProviderConfigError("base_url_invalid", "baseURL must be a non-empty string")
    # Allow ${ENV_VAR} placeholder in path segments (e.g. Cloudflare account ID).
    sanitized = ENV_PLACEHOLDER.sub("placeholder", url)
    parts = urllib.parse.urlsplit(sanitized)
    if parts.scheme == "https" and parts.netloc:
        return
    if parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost", "::1"):
        return
    raise ProviderConfigError("base_url_insecure", "non-loopback provider baseURL must use https", url=url)


def validate_opencode_config(config: dict, catalog: dict | None = None) -> list[str]:
    """Validate an OpenCode 2.x config dict. Returns a list of error strings (empty = valid)."""
    errors: list[str] = []
    if not isinstance(config, dict):
        return ["root config must be a JSON object"]
    if config.get("$schema") not in (None, OPENCODE_SCHEMA):
        errors.append(f"unexpected $schema: {config.get('$schema')!r}")
    for legacy in ("provider", "enabled_providers", "disabled_providers"):
        if legacy in config:
            errors.append(f"legacy v1 top-level key {legacy!r} is not supported; use OpenCode 2.x keys")
    errors.extend(_scan_for_secrets(config))

    providers = config.get("providers")
    if providers is not None and not isinstance(providers, dict):
        errors.append("providers must be an object")
        providers = {}
    catalog_by_id = {p["provider_id"]: p for p in (catalog or {}).get("providers", [])}

    for pid, entry in (providers or {}).items():
        if not isinstance(entry, dict):
            errors.append(f"providers.{pid} must be an object")
            continue
        env_list = entry.get("env")
        if env_list is not None:
            if not isinstance(env_list, list) or not all(
                isinstance(x, str) and ENV_VAR_RE.fullmatch(x) for x in env_list
            ):
                errors.append(f"providers.{pid}.env must list valid environment variable names")
        settings = entry.get("settings")
        if settings is not None:
            if not isinstance(settings, dict):
                errors.append(f"providers.{pid}.settings must be an object")
            elif "baseURL" in settings:
                try:
                    validate_base_url(settings["baseURL"])
                except ProviderConfigError as exc:
                    errors.append(f"providers.{pid}.settings.baseURL: {exc.detail}")
        models = entry.get("models")
        if models is not None:
            if not isinstance(models, dict):
                errors.append(f"providers.{pid}.models must be an object")
            else:
                cat_prov = catalog_by_id.get(pid)
                for mid, mdef in models.items():
                    if not isinstance(mdef, dict):
                        errors.append(f"providers.{pid}.models.{mid} must be an object")
                        continue
                    limit = mdef.get("limit")
                    if limit is not None:
                        if not isinstance(limit, dict):
                            errors.append(f"providers.{pid}.models.{mid}.limit must be an object")
                        else:
                            for lk in ("context", "output", "input"):
                                if lk in limit and (
                                    not isinstance(limit[lk], int) or isinstance(limit[lk], bool) or limit[lk] <= 0
                                ):
                                    errors.append(
                                        f"providers.{pid}.models.{mid}.limit.{lk} must be a positive integer"
                                    )
                    caps = mdef.get("capabilities")
                    if caps is not None and not isinstance(caps, dict):
                        errors.append(f"providers.{pid}.models.{mid}.capabilities must be an object")
                    if cat_prov is not None and cat_prov.get("paid_models_present"):
                        actual_id = mdef.get("modelID") or mid
                        if not is_zero_cost_model_id(cat_prov, actual_id):
                            errors.append(
                                f"providers.{pid}.models.{mid}: rejected by zero-cost policy ({actual_id!r})"
                            )

    model_pin = config.get("model")
    if model_pin is not None:
        if not isinstance(model_pin, str) or "/" not in model_pin:
            errors.append(f"model pin must use exact provider/model format: {model_pin!r}")

    policies = config.get("policies")
    if policies is not None:
        if not isinstance(policies, list):
            errors.append("policies must be a list")
        else:
            for idx, rule in enumerate(policies):
                if not isinstance(rule, dict):
                    errors.append(f"policies[{idx}] must be an object")
                    continue
                if rule.get("effect") not in ("allow", "deny"):  # the OpenCode schema has no "ask"
                    errors.append(f"policies[{idx}].effect invalid: {rule.get('effect')!r}")
                if not isinstance(rule.get("action"), str) or not isinstance(rule.get("resource"), str):
                    errors.append(f"policies[{idx}] requires string action and resource")
    return errors


def build_provider_block(provider: dict, *, only_verified_free: bool = False) -> dict:
    """Build one OpenCode 2.x ``providers.<id>`` block without embedding any secrets."""
    models = {}
    for m in provider.get("free_models", []):
        if only_verified_free and not m.get("free_verified"):
            continue
        models[m["id"]] = {
            "name": m["name"],
            "modelID": m["id"],
            "limit": {
                "context": int(m["context_limit"]),
                "output": int(m["output_limit"]),
            },
            "capabilities": {
                "tools": bool(m.get("tools", False)),
                "input": ["text"],
                "output": ["text"],
            },
        }
    block: dict = {
        "name": provider["display_name"],
        "env": list(provider.get("env_vars") or []),
        "package": provider["opencode_package"],
        "settings": {"baseURL": provider["base_url"]},
        "models": models,
    }
    return block


def merge_config(
    existing: dict | None,
    catalog: dict,
    *,
    enabled_providers: set[str] | None = None,
    env: dict | None = None,
    stored: set[str] | None = None,
    only_verified_free: bool = False,
    preserve_existing_managed: bool = True,
) -> tuple[dict, dict]:
    """Merge catalog free providers idempotently into an existing OpenCode 2.x config.

    Preserves unrelated user providers (for example existing OpenRouter or Dell
    Ollama configurations), MCP servers, plugins and default model. Providers
    are enabled via ``policies`` ONLY when explicitly requested AND a
    credential is present for this account (a valid ``{file:}`` reference, the
    OpenCode credential store in *stored*, or environment variables); otherwise
    they stay denied. ``status`` and ``apply`` use the same detection.
    """
    enabled_req = set(enabled_providers or ())
    if existing is None:
        base: dict = {}
    elif isinstance(existing, dict):
        base = json.loads(json.dumps(existing))
    else:
        raise ProviderConfigError("existing_config_invalid", "existing opencode.json must be a JSON object")

    base.setdefault("$schema", OPENCODE_SCHEMA)
    providers = dict(base.get("providers") or {})
    policies = list(base.get("policies") or [])
    report: dict = {"preserved": [], "added": [], "updated": [], "enabled": [], "disabled": [], "blocked": []}

    catalog_ids = {p["provider_id"] for p in catalog["providers"]}
    for pid in sorted(providers):
        if pid not in catalog_ids:
            report["preserved"].append(pid)

    # Remove prior RootedOps-managed provider.use entries for catalog providers only.
    policies = [
        r for r in policies
        if not (
            isinstance(r, dict)
            and r.get("action") == "provider.use"
            and r.get("resource") in catalog_ids
        )
    ]

    for prov in catalog["providers"]:
        pid = prov["provider_id"]
        creds = credential_presence(prov, env, stored, base)
        block = build_provider_block(prov, only_verified_free=only_verified_free)
        if pid in providers and preserve_existing_managed:
            # Preserve existing functioning provider config (e.g. working OpenRouter setup).
            report["preserved"].append(pid)
        elif pid in providers:
            providers[pid] = block
            report["updated"].append(pid)
        else:
            providers[pid] = block
            report["added"].append(pid)

        if pid in enabled_req and creds["credential_available"]:
            policies.append({"action": "provider.use", "resource": pid, "effect": "allow"})
            report["enabled"].append(pid)
        else:
            policies.append({"action": "provider.use", "resource": pid, "effect": "deny"})
            if pid in enabled_req and not creds["credential_available"]:
                report["blocked"].append({"provider_id": pid,
                                          "reason": creds.get("credential_reference_problem") or "missing_credentials",
                                          "required_env_vars": creds["required_env_vars"]})
            else:
                report["disabled"].append(pid)

    base["providers"] = providers
    base["policies"] = policies
    errors = validate_opencode_config(base, catalog)
    if errors:
        raise ProviderConfigError("config_invalid", "merged configuration failed validation", errors=errors)
    return base, report


def read_json_if_exists(path: Path) -> dict | None:
    if not path.exists():
        return None
    if path.is_symlink():
        raise ProviderConfigError("config_symlink_refused", f"refusing symlinked config: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProviderConfigError("config_unreadable", f"could not parse {path}: {exc}") from None
    if not isinstance(data, dict):
        raise ProviderConfigError("config_invalid", f"{path} must hold a JSON object")
    return data


def atomic_write_config(config_path: Path, config: dict, *, backup: bool = True) -> dict:
    """Write ``opencode.json`` atomically with mode ``0600`` and optional backup."""
    if config_path.is_symlink():
        raise ProviderConfigError("config_symlink_refused", f"refusing symlinked target: {config_path}")
    config_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup_path = None
    if backup and config_path.is_file():
        bdir = backup_dir_for(config_path)
        bdir.mkdir(mode=0o700, parents=True, exist_ok=True)
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = bdir / f"opencode.json.{stamp}.bak"
        shutil.copy2(config_path, backup_path)
        os.chmod(backup_path, 0o600)
    payload = json.dumps(config, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix="opencode.json.", dir=str(config_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, config_path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return {"config_path": str(config_path), "backup_path": str(backup_path) if backup_path else None}


def rollback_config(config_path: Path, backup_path: Path) -> dict:
    """Restore a previously saved ``0600`` backup atomically."""
    if not backup_path.is_file() or backup_path.is_symlink():
        raise ProviderConfigError("backup_invalid", f"backup file not found or symlinked: {backup_path}")
    data = read_json_if_exists(backup_path)
    errors = validate_opencode_config(data)
    if errors:
        raise ProviderConfigError("backup_invalid", "backup failed validation", errors=errors)
    res = atomic_write_config(config_path, data, backup=False)
    res["restored_from"] = str(backup_path)
    return res


def probe_openrouter_public_catalog(*, opener=urllib.request.urlopen, timeout: int = TIMEOUT) -> dict:
    """Read-only, unauthenticated, zero-token OpenRouter public free-model catalog check."""
    out = {
        "provider_id": "openrouter",
        "probe": "public_models_catalog_only",
        "observed_at": utc_now(),
        "tokens_consumed": 0,
        "reachable": False,
        "free_tool_models": [],
        "error": None,
    }
    req = urllib.request.Request(
        OPENROUTER_MODELS_URL,
        headers={"Accept": "application/json", "User-Agent": "rootedops-free-providers"},
        method="GET",
    )
    try:
        with opener(req, timeout=timeout) as resp:
            body = resp.read(MAX_RESPONSE + 1)
        if len(body) > MAX_RESPONSE:
            raise ProviderConfigError("response_too_large", "catalog response exceeded limit")
        payload = json.loads(body.decode("utf-8"))
        models = payload.get("data")
        if not isinstance(models, list):
            raise ValueError("catalog missing data list")
        free = []
        for m in models:
            if not isinstance(m, dict):
                continue
            pricing = m.get("pricing") or {}
            if str(pricing.get("prompt")) == "0" and str(pricing.get("completion")) == "0":
                sp = m.get("supported_parameters") or []
                free.append({
                    "id": m.get("id"),
                    "context_length": m.get("context_length"),
                    "max_output_tokens": (m.get("top_provider") or {}).get("max_completion_tokens"),
                    "tools": "tools" in sp,
                    "dynamic_router": m.get("id") == OPENROUTER_FREE_ROUTER,
                })
        out["reachable"] = True
        out["free_tool_models"] = sorted(
            [m for m in free if m["tools"] or m["dynamic_router"]],
            key=lambda x: str(x["id"]),
        )
        out["free_model_count"] = len(free)
    except (urllib.error.URLError, OSError, TimeoutError, ValueError, ProviderConfigError) as exc:
        out["error"] = exc.code if isinstance(exc, ProviderConfigError) else type(exc).__name__
    return out


def status_report(catalog: dict, config_path: Path, env: dict | None = None) -> dict:
    """Zero-token local readiness report (never reveals credential values)."""
    existing = None
    config_error = None
    validation_errors: list[str] = []
    if config_path.exists():
        try:
            existing = read_json_if_exists(config_path)
            validation_errors = validate_opencode_config(existing, catalog)
        except ProviderConfigError as exc:
            config_error = exc.as_dict()
    file_mode = None
    if config_path.exists() and not config_path.is_symlink():
        file_mode = oct(stat.S_IMODE(config_path.stat().st_mode))
    providers_out = []
    stored = stored_opencode_provider_ids() if env is None else set()
    for prov in catalog["providers"]:
        creds = credential_presence(prov, env, stored, existing)
        providers_out.append({
            "provider_id": prov["provider_id"],
            "registry_id": prov["registry_id"],
            "priority": prov["priority"],
            "cost_tier": prov["cost_tier"],
            "paid_models_present": prov["paid_models_present"],
            "quota_scope": prov["quota_scope"],
            "max_data_classification": prov["privacy"]["max_data_classification"],
            "credential_available": creds["credential_available"],
            "credential_source": creds["credential_source"],
            "credential_reference_problem": creds.get("credential_reference_problem"),
            "env_var_present": creds["env_var_present"],
            "free_model_count": len(prov.get("free_models", [])),
            "configured_in_opencode": bool(existing and prov["provider_id"] in (existing.get("providers") or {})),
            "qualification": prov.get("qualification", "not_evaluated"),
            # Independent properties: none implies another.
            "properties": {
                "authentication": "credential_present" if creds["credential_available"] else "credential_absent",
                "availability": "not_probed",
                "quota": {"scope": prov["quota_scope"], "state": "unknown_until_observed",
                          "zero_cost_rule": prov.get("zero_cost_rule")},
                "model_qualification": prov.get("qualification", "not_evaluated"),
                "privacy_authorization": {
                    "max_data_classification": prov["privacy"]["max_data_classification"],
                    "trains_on_data": prov["privacy"].get("trains_on_data"),
                    "terms_review_required": bool(prov.get("terms_review_required")),
                    "operator_authorization": "required"},
            },
        })
    effects = {}
    for rule in (existing or {}).get("policies") or []:
        if isinstance(rule, dict) and rule.get("action") == "provider.use" and isinstance(rule.get("resource"), str):
            effects[rule["resource"]] = rule.get("effect")
    configured = []
    for pid, entry in sorted(((existing or {}).get("providers") or {}).items()):
        models = entry.get("models") if isinstance(entry, dict) else None
        configured.append({"provider_id": pid, "policy_effect": effects.get(pid, "unset"),
                           "model_ids": sorted(models) if isinstance(models, dict) else []})
    for row in providers_out:
        row["policy_effect"] = effects.get(row["provider_id"], "unset")
    try:
        account = pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        account = None
    return {
        "kind": "rootedops.opencode_provider_status",
        "linux_account": account,
        "observed_at": utc_now(),
        "tokens_consumed": 0,
        "default_model": (existing or {}).get("model"),
        "configured_providers": configured,
        "opencode_cli": detect_opencode_cli(),
        "config_path": str(config_path),
        "config_exists": config_path.exists(),
        "config_mode": file_mode,
        "config_error": config_error,
        "validation_errors": validation_errors,
        "omnigent_env_passthrough": check_omnigent_env_passthrough(catalog, env),
        "providers": providers_out,
    }


def set_key_reference(existing: dict | None, catalog: dict, provider_id: str, key_file: Path, *,
                      home: Path | None = None) -> tuple[dict, dict]:
    """Point ``providers.<id>.settings.apiKey`` at an account-local key file.

    The key file must already exist inside ``~/.config/opencode-secrets``
    (mode 0700) with mode 0600 and be owned by this account; it is never read.
    Every other setting, provider, saved credential and policy is preserved and
    the provider's ``provider.use`` policy is NOT changed: activation stays an
    explicit ``apply --enable`` step.
    """
    home = home or Path.home()
    key_file = Path(os.path.abspath(key_file))
    secrets_dir = Path(os.path.abspath(home / SECRETS_DIR_NAME))
    if key_file.parent != secrets_dir:
        raise ProviderConfigError("key_file_location", f"key file must be directly inside {secrets_dir}",
                                  key_file=str(key_file))
    reference = "{file:%s}" % key_file
    if parse_file_reference(reference) != key_file:
        raise ProviderConfigError("key_file_path_invalid", "key file path has unsupported characters",
                                  key_file=str(key_file))
    check = check_key_file(key_file)
    if not check["ok"]:
        raise ProviderConfigError(check["reason"], "key file is not a private account-local file",
                                  key_file=str(key_file))
    base = json.loads(json.dumps(existing)) if existing else {}
    if not isinstance(base, dict):
        raise ProviderConfigError("existing_config_invalid", "existing opencode.json must be a JSON object")
    base.setdefault("$schema", OPENCODE_SCHEMA)
    providers = dict(base.get("providers") or {})
    catalog_by_id = {p["provider_id"]: p for p in catalog["providers"]}
    report = {"provider_id": provider_id, "reference": reference, "action": None}
    if provider_id in providers:
        entry = dict(providers[provider_id])
        report["action"] = "updated"
    elif provider_id in catalog_by_id:
        entry = build_provider_block(catalog_by_id[provider_id], only_verified_free=True)
        report["action"] = "added_from_catalog"
    else:
        raise ProviderConfigError("provider_unknown", "provider is neither configured nor in the catalog",
                                  provider_id=provider_id)
    settings = dict(entry.get("settings") or {})
    if settings.get("apiKey") == reference:
        report["action"] = "unchanged"
    settings["apiKey"] = reference
    entry["settings"] = settings
    providers[provider_id] = entry
    base["providers"] = providers
    errors = validate_opencode_config(base, catalog)
    if errors:
        raise ProviderConfigError("config_invalid", "configuration failed validation", errors=errors)
    return base, report


def set_default_model(existing: dict | None, catalog: dict, model: str) -> tuple[dict, dict]:
    """Set OpenCode's default ``model`` to an exact, zero-cost, enabled ``provider/model``.

    Refuses a provider whose ``provider.use`` policy is not ``allow`` and any
    model the zero-cost policy rejects, so a fresh session can never start on
    OpenCode's hosted default or a paid model by accident.
    """
    if not isinstance(model, str) or "/" not in model:
        raise ProviderConfigError("model_invalid", "default model must be exact provider/model", model=model)
    pid, mid = model.split("/", 1)
    base = json.loads(json.dumps(existing)) if existing else {}
    providers = base.get("providers") or {}
    if pid not in providers:
        raise ProviderConfigError("provider_not_configured", "provider is not configured", provider_id=pid)
    allowed = {r.get("resource") for r in base.get("policies") or []
               if isinstance(r, dict) and r.get("action") == "provider.use" and r.get("effect") == "allow"}
    denied = {r.get("resource") for r in base.get("policies") or []
              if isinstance(r, dict) and r.get("action") == "provider.use" and r.get("effect") == "deny"}
    catalog_by_id = {p["provider_id"]: p for p in catalog["providers"]}
    if pid in catalog_by_id:
        if pid not in allowed or pid in denied:
            raise ProviderConfigError("provider_not_enabled", "enable the provider explicitly first",
                                      provider_id=pid)
        if not is_zero_cost_model_id(catalog_by_id[pid], mid):
            raise ProviderConfigError("paid_model_rejected", "model is not on the zero-cost allowlist",
                                      model=model)
    models = providers[pid].get("models") if isinstance(providers[pid], dict) else None
    if isinstance(models, dict) and models and mid not in models:
        raise ProviderConfigError("model_not_configured", "model is not in the provider's model list",
                                  model=model)
    previous = base.get("model")
    base["model"] = model
    errors = validate_opencode_config(base, catalog)
    if errors:
        raise ProviderConfigError("config_invalid", "configuration failed validation", errors=errors)
    return base, {"model": model, "previous_model": previous, "action": "unchanged" if previous == model else "set"}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    p.add_argument("--config", type=Path, default=default_config_path())
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="report CLI, config, credential presence and passthrough gaps (zero tokens)")
    sub.add_parser("validate", help="validate existing opencode.json against v2 schema and zero-cost policy")

    apply_p = sub.add_parser("apply", help="idempotently merge catalog providers into opencode.json")
    apply_p.add_argument("--enable", action="append", default=[], help="provider_id to enable if creds exist")
    apply_p.add_argument("--only-verified-free", action="store_true")
    apply_p.add_argument("--overwrite-managed", action="store_true",
                         help="replace existing definitions for catalog provider IDs only")
    apply_p.add_argument("--dry-run", action="store_true")

    ref_p = sub.add_parser("set-key-reference",
                           help="reference an account-local 0600 key file from providers.<id>.settings.apiKey")
    ref_p.add_argument("--provider", required=True)
    ref_p.add_argument("--key-file", type=Path, required=True,
                       help="file directly inside ~/.config/opencode-secrets (never read or printed)")
    ref_p.add_argument("--dry-run", action="store_true")

    dm_p = sub.add_parser("set-default-model", help="set the exact zero-cost default provider/model")
    dm_p.add_argument("--model", required=True)
    dm_p.add_argument("--dry-run", action="store_true")

    rb = sub.add_parser("rollback", help="restore a saved opencode.json backup")
    rb.add_argument("--backup", type=Path, required=True)

    probe_p = sub.add_parser("probe-models", help="bounded read-only public catalog probe (zero tokens)")
    probe_p.add_argument("--provider", choices=("openrouter",), default="openrouter")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        catalog = load_catalog(args.catalog)
        if args.command == "status":
            out = status_report(catalog, args.config)
        elif args.command == "validate":
            data = read_json_if_exists(args.config)
            if data is None:
                raise ProviderConfigError("config_missing", f"config file not found: {args.config}")
            errs = validate_opencode_config(data, catalog)
            out = {"valid": not errs, "config_path": str(args.config), "errors": errs}
            print(json.dumps(out, indent=2, sort_keys=True))
            return 0 if not errs else 2
        elif args.command == "apply":
            existing = read_json_if_exists(args.config)
            merged, report = merge_config(
                existing,
                catalog,
                enabled_providers=set(args.enable),
                stored=stored_opencode_provider_ids(),
                only_verified_free=args.only_verified_free,
                preserve_existing_managed=not args.overwrite_managed,
            )
            if args.dry_run:
                out = {"dry_run": True, "report": report, "config": merged}
            else:
                written = atomic_write_config(args.config, merged, backup=True)
                out = {"dry_run": False, "report": report, **written}
        elif args.command in ("set-key-reference", "set-default-model"):
            existing = read_json_if_exists(args.config)
            if args.command == "set-key-reference":
                merged, report = set_key_reference(existing, catalog, args.provider, args.key_file)
            else:
                merged, report = set_default_model(existing, catalog, args.model)
            if args.dry_run or report["action"] == "unchanged":
                # The dry-run output names the reference path, never the key.
                out = {"dry_run": args.dry_run, "report": report, "written": False}
            else:
                written = atomic_write_config(args.config, merged, backup=True)
                out = {"dry_run": False, "report": report, "written": True, **written}
        elif args.command == "rollback":
            out = rollback_config(args.config, args.backup)
        elif args.command == "probe-models":
            out = probe_openrouter_public_catalog()
        else:
            raise ProviderConfigError("command_unknown", args.command)
    except ProviderConfigError as exc:
        print(json.dumps(exc.as_dict(), indent=2, sort_keys=True), file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
