"""Trusted session-authorization records: format, provenance checks and the launch decision (stdlib only).

Trust model
-----------
A record is authoritative only because of *where it is*: a registry directory and files owned by a trusted issuer uid
(root by default) and not writable by group or others. Development workers cannot create or change one. The digest in a
record detects corruption; it is not authorization. Records are written by ``scripts/ai_session_authorize.py``, which
runs as the issuer and observes the workspace, launch environment and harness itself. Facts it cannot observe (billing
entitlement, allowance) are issuer attestations, labelled as such, timestamped and expiring.

The gates read the registry on every decision, so revocation and quota exhaustion take effect at the next launch,
prompt or attach. Session binding (which Omnigent session first used a record) lives in server-owned state that workers
cannot reach.
"""

import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import tomllib
import urllib.parse
import urllib.request

KIND = "rootedops.session_authorization"
SCHEMA_VERSION = 1
DEFAULT_REGISTRY = "/etc/rootedops-authz"
AUTHORIZATION_ID = re.compile(r"auth-[0-9a-f]{24}")
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{4,96}")
BILLING_STATUSES = ("subscription_included", "verified_free")
# Inference on hardware the operator owns. Never attested from a file: the issuer observes the endpoint and model.
LOCAL_BILLING = "local_inference"
LOCAL_HARNESS = "opencode-native"
QUALIFICATION = "qualification"
OPENCODE_PROJECT_CONFIG = ("opencode.json", "opencode.jsonc", ".opencode")
OPENCODE_CREDENTIAL_STORE = ".local/share/opencode"
EXECUTABLES = {
    "claude-native": "claude",
    "claude-sdk": "claude",
    "codex-native": "codex",
    "codex": "codex",
    "opencode-native": "opencode",
    "antigravity-native": "agy",
}
MAX_SKEW = dt.timedelta(minutes=5)
BILLING_MAX_AGE = dt.timedelta(hours=24)
# Names that can move inference onto a different or metered billing route, redirect harness config directories,
# substitute the harness executable or forward arbitrary environment variables. Names only; values are never read.
METERED_ENV = frozenset({
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS",
    "ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL", "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_SKIP_BEDROCK_AUTH", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_GATEWAY",
    "CLAUDE_CONFIG_DIR", "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_BASE_URL", "ANTHROPIC_FOUNDRY_API_KEY",
    "AWS_BEARER_TOKEN_BEDROCK", "AWS_ACCESS_KEY_ID", "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY",
    "CODEX_HOME", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "OPENROUTER_API_KEY", "OPENROUTER_BASE_URL",
    "GEMINI_API_KEY", "GEMINI_BASE_URL", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_PROJECT",
    "GOOGLE_CLOUD_QUOTA_PROJECT", "VERTEX_API_KEY", "AGY_ADC_AUTH", "CLOUDSDK_CONFIG", "CLOUDSDK_ACTIVE_CONFIG_NAME",
    "GROQ_API_KEY", "GROQ_BASE_URL", "XAI_API_KEY", "MISTRAL_API_KEY", "DEEPSEEK_API_KEY", "TOGETHER_API_KEY",
    "FIREWORKS_API_KEY", "CEREBRAS_API_KEY", "DATABRICKS_TOKEN", "DATABRICKS_HOST", "CURSOR_API_KEY",
    "COPILOT_GITHUB_TOKEN", "RUNCRATE_API_KEY", "AI_GATEWAY_API_KEY", "LLM_API_KEY", "LLM_BASE_URL",
    "CLOUDFLARE_API_KEY", "CLOUDFLARE_ACCOUNT_ID", "NVIDIA_API_KEY", "GOOGLE_GEMINI_BASE_URL",
    "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_ACCESS_TOKEN", "OPENCODE_API_KEY", "OPENCODE_AUTH_CONTENT", "OPENCODE_CONFIG",
    "OPENCODE_CONFIG_CONTENT", "OPENCODE_CONFIG_DIR", "OLLAMA_API_KEY", "OMNIGENT_CLAUDE_PATH", "OMNIGENT_CODEX_PATH",
    "OMNIGENT_PI_PATH", "OMNIGENT_CLAUDE_LAUNCHER", "OMNIGENT_BACKGROUND_TITLE_CLAUDE_MODEL",
    "OMNIGENT_RUNNER_ENV_PASSTHROUGH",
})
# CLI arguments a session may carry without changing model, provider or billing route. Anything else is refused.
SAFE_ARG_FLAGS = frozenset({"--permission-mode", "--dangerously-skip-permissions", "--sandbox", "--ask-for-approval",
                            "--full-auto", "--dangerously-bypass-approvals-and-sandbox", "--search"})

# Token variables that carry a subscription login rather than a metered key; an operator may allow one by name.
SUBSCRIPTION_TOKEN_ENV = frozenset({"CLAUDE_CODE_OAUTH_TOKEN", "CODEX_ACCESS_TOKEN"})

MESSAGES = {
    "registry_unavailable": "The RootedOps authorization registry is unavailable; execution is withheld.",
    "registry_untrusted": "The authorization registry is not owned by the trusted issuer; execution is withheld.",
    "workspace_not_provisioned": "Workspace not provisioned: no authorization covers this directory.",
    "host_not_eligible": "Host not eligible: this workspace is not authorized on this host.",
    "authorization_revoked": "The authorization for this workspace was revoked, superseded or archived.",
    "authorization_expired": "Billing evidence stale: the authorization has expired and must be re-issued.",
    "billing_stale": "Billing evidence stale: verify the billing route again.",
    "model_not_qualified": "Model not qualified: this harness and model are not authorized here.",
    "model_not_pinned": "Model not qualified: the session does not pin an exact model.",
    "agent_not_authorized": "Model not qualified: this agent is not authorized here.",
    "quota_exhausted": "Worker allowance exhausted. No other billing route will be used.",
    "quota_unknown": "Worker allowance is unknown or stale; unknown allowance is not available allowance.",
    "unexpected_metered_credential": "Unexpected metered credential in the launch environment.",
    "fallback_prohibited": "Automatic fallback or per-launch provider configuration is prohibited.",
    "session_mismatch": "This authorization belongs to another session.",
    "workspace_path_substituted": "The workspace path no longer resolves to the authorized directory.",
    "executable_changed": "The harness executable changed or was shadowed since authorization.",
    "local_provider_unverified": "The local inference endpoint or model could not be verified; nothing else is used.",
    "session_unknown": "The session cannot be identified; execution is withheld.",
    "gate_error": "The authorization check failed; execution is withheld.",
}


class Refused(Exception):
    def __init__(self, code, detail=""):
        self.code = code
        self.message = f"RootedOps [{code}]: {MESSAGES.get(code, code)}" + (f" ({detail})" if detail else "")
        super().__init__(self.message)


def parse_time(value):
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def utc_now():
    return dt.datetime.now(dt.timezone.utc)


def digest(record):
    body = {k: v for k, v in record.items() if k != "digest"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def trusted_uids(env=None):
    raw = (os.environ if env is None else env).get("ROOTEDOPS_AUTHZ_ISSUER_UIDS") or "0"
    return frozenset(int(x) for x in raw.split(",") if x.strip())


def allow_qualification(env=None):
    """True only when this isolated stack explicitly opts into qualification grants."""
    return ((os.environ if env is None else env).get("ROOTEDOPS_ALLOW_QUALIFICATION") or "").strip() == "1"


def _check_owner(path, uids, want_dir):
    try:
        info = os.lstat(path)
    except OSError:
        raise Refused("registry_unavailable") from None
    if stat.S_ISLNK(info.st_mode) or stat.S_ISDIR(info.st_mode) != want_dir:
        raise Refused("registry_untrusted", "not a plain file or directory")
    if info.st_uid not in uids or info.st_mode & 0o022:
        raise Refused("registry_untrusted", "owner or mode")


def load_registry(registry, uids):
    """Every trustworthy record. An untrusted or damaged entry makes the whole registry unusable (fail closed)."""
    registry = Path(registry)
    _check_owner(registry, uids, True)
    records = []
    for entry in sorted(registry.iterdir()):
        if entry.name.startswith(".") or entry.suffix != ".json":
            continue
        _check_owner(entry, uids, False)
        try:
            record = json.loads(entry.read_text())
            ok = (record["kind"] == KIND and record["schema_version"] == SCHEMA_VERSION
                  and record["authorization_id"] == entry.stem and AUTHORIZATION_ID.fullmatch(entry.stem)
                  and record["digest"] == digest(record))
        except (OSError, ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            raise Refused("registry_untrusted", f"damaged record {entry.name}")
        records.append(record)
    return records


def select(records, *, host_id, workspace):
    """The active record for exactly this host and canonical directory (no prefix or traversal matching)."""
    if not isinstance(workspace, str) or not workspace.startswith("/") or os.path.normpath(workspace) != workspace:
        raise Refused("workspace_not_provisioned", "not a canonical absolute path")
    here = [r for r in records if r.get("workspace") == workspace]
    if not here:
        raise Refused("workspace_not_provisioned")
    mine = [r for r in here if (r.get("host") or {}).get("host_id") == host_id]
    if not mine or not host_id:
        raise Refused("host_not_eligible")
    # Issuing supersedes earlier records, so state decides; timestamps only break a tie between active records.
    active = [r for r in mine if r.get("state") == "active"]
    if not active:
        raise Refused("authorization_revoked")
    return max(active, key=lambda r: (str(r.get("issued_at")), r["authorization_id"]))


def check_current(record, *, now=None):
    now = now or utc_now()
    issued, expires = parse_time(record.get("issued_at")), parse_time(record.get("expires_at"))
    if not issued or not expires or issued > now + MAX_SKEW or now >= expires:
        raise Refused("authorization_expired")
    environment = record.get("environment") or {}
    if environment.get("status") not in ("verified_absent", "verified_present"):
        raise Refused("unexpected_metered_credential", "the launch environment was never verified")
    quota = record.get("quota") or {}
    state = quota.get("state")
    if state == "exhausted":
        raise Refused("quota_exhausted")
    observed = parse_time(quota.get("observed_at"))
    fresh = observed and observed <= now + MAX_SKEW and \
        (now - observed).total_seconds() <= float(quota.get("max_age_seconds") or 0)
    if state == "bounded_manual":
        until = parse_time(quota.get("supervised_until"))
        if not (quota.get("explicitly_authorized") is True and until and now < until):
            raise Refused("quota_unknown", "the supervised window is not explicitly authorized or has ended")
    elif state != "available" or not fresh:
        raise Refused("quota_unknown")


def check_route(record, *, harness, model, agent_name=None, now=None, allow_qualification=False):
    now = now or utc_now()
    if record.get("purpose") == QUALIFICATION and not allow_qualification:
        raise Refused("model_not_qualified", "a qualification grant never authorizes ordinary sessions")
    if not model:
        raise Refused("model_not_pinned")
    routes = [r for r in record.get("routes", []) if r.get("harness") == harness and r.get("model") == model]
    if not routes:
        raise Refused("model_not_qualified", f"{harness}:{model}")
    if agent_name is not None:
        routes = [r for r in routes if r.get("agent_name") in (None, agent_name)]
        if not routes:
            raise Refused("agent_not_authorized", agent_name)
    route = routes[0]
    if route.get("billing_status") == LOCAL_BILLING:
        local = record.get("local_provider") or {}
        bounded = route.get("qualified") is True or (allow_qualification and record.get("purpose") == QUALIFICATION)
        if harness != LOCAL_HARNESS or model != f"{local.get('provider_id')}/{local.get('model')}" or not bounded:
            raise Refused("model_not_qualified", "not the exact local model of a bounded authorization")
    elif route.get("billing_status") not in BILLING_STATUSES or route.get("qualified") is not True:
        raise Refused("model_not_qualified", "billing status or qualification is missing")
    observed = parse_time(route.get("billing_observed_at"))
    if not observed or observed > now + MAX_SKEW or now - observed > BILLING_MAX_AGE:
        raise Refused("billing_stale")
    return route


def check_account(record, effective_uid):
    """The spawning process must belong to the Linux account the issuer authorized."""
    if record.get("uid") != effective_uid:
        raise Refused("host_not_eligible", "authorization belongs to another Linux account")


def check_environment(record, names):
    """``names`` are the variable *names* of an actual launch environment; None means it could not be inspected."""
    if names is None:
        raise Refused("unexpected_metered_credential", "the launch environment could not be inspected")
    allowed = set(record.get("credential_env_names_allowed") or [])
    extra = sorted(
        n for n in set(names)
        if (n in METERED_ENV or n.removeprefix("OMNIGENT_") in METERED_ENV)
        and n not in allowed and n.removeprefix("OMNIGENT_") not in allowed
    )
    if extra:
        raise Refused("unexpected_metered_credential", ", ".join(extra))


def check_terminal_args(args):
    previous_flag = False
    for arg in args or []:
        flag = arg.split("=", 1)[0]
        if flag in SAFE_ARG_FLAGS:
            previous_flag = "=" not in arg
        elif previous_flag and not arg.startswith("-"):
            previous_flag = False
        else:
            raise Refused("fallback_prohibited", f"launch argument {flag[:40]!r} may change the model or provider")


def _read_config(path, owner_uid):
    """Contents of a provider config file, or None when absent. Symlinks and foreign files are refused, unread."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        raise Refused("unexpected_metered_credential", f"cannot inspect {Path(path).name}") from None
    with os.fdopen(fd, "rb") as fh:
        info = os.fstat(fh.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid not in (owner_uid, 0) or info.st_size > 1 << 20:
            raise Refused("unexpected_metered_credential", f"cannot inspect {Path(path).name}")
        return fh.read().decode(errors="replace")


def check_provider_config(record, *, home, workspace, owner_uid):
    """Refuse harness configuration files that would change the model provider or billing route. Only key names and
    the presence of settings are examined; no value is returned and no credential store is opened."""
    allowed = set(record.get("credential_env_names_allowed") or [])
    for base, name in ((home, ".claude/settings.json"), (home, ".claude/settings.local.json"),
                       (workspace, ".claude/settings.json"), (workspace, ".claude/settings.local.json")):
        path = Path(base) / name
        text = _read_config(path, owner_uid)
        if text is None:
            continue
        try:
            data = json.loads(text)
            if not isinstance(data, dict):
                raise ValueError("not an object")
            env_map = data.get("env")
            if env_map is not None and not isinstance(env_map, dict):
                raise ValueError("env must be an object")
            keys = set((env_map or {}).keys())
        except (ValueError, AttributeError):
            raise Refused("unexpected_metered_credential", f"cannot parse {name}") from None
        bad = sorted(k for k in keys if (k in METERED_ENV or k.removeprefix("OMNIGENT_") in METERED_ENV)
                     and k not in allowed and k.removeprefix("OMNIGENT_") not in allowed)
        login_method = data.get("forceLoginMethod")
        bad_login = login_method is not None and str(login_method).strip().lower() != "claudeai"
        if bad or data.get("apiKeyHelper") or data.get("awsAuthRefresh") or data.get("awsCredentialExport") \
                or data.get("model") or bad_login:
            raise Refused("unexpected_metered_credential", f"{name} configures {', '.join(bad) or 'another login or model'}")
    for base in (home, workspace):
        text = _read_config(Path(base) / ".codex/config.toml", owner_uid)
        if text is None:
            continue
        try:
            parsed = tomllib.loads(text)
        except ValueError:
            raise Refused("unexpected_metered_credential", "cannot parse .codex/config.toml") from None
        if any(k in parsed for k in ("model_provider", "openai_base_url", "chatgpt_base_url",
                                     "preferred_auth_method", "model", "model_providers", "profiles")):
            raise Refused("unexpected_metered_credential", ".codex/config.toml selects a model provider or profile")
    if any(r.get("harness") == LOCAL_HARNESS for r in record.get("routes") or []):
        for name in OPENCODE_PROJECT_CONFIG:
            if os.path.lexists(os.path.join(workspace, name)):
                raise Refused("unexpected_metered_credential", f"the workspace carries OpenCode configuration ({name})")


def check_executable(record, *, search_path=None):
    """The harness executable recorded at issuance must still match its path and SHA-256, and not be shadowed on PATH."""
    exe = record.get("executable")
    if not isinstance(exe, dict) or not isinstance(exe.get("path"), str) or not isinstance(exe.get("sha256"), str):
        raise Refused("executable_changed", "authorization carries no harness executable identity")
    path = exe["path"]
    if not path.startswith("/") or os.path.realpath(path) != path:
        raise Refused("executable_changed", "recorded executable path is not canonical")
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            raise Refused("executable_changed", "recorded executable is not a regular file")
        hasher = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                hasher.update(chunk)
    except OSError:
        raise Refused("executable_changed", "recorded executable cannot be read") from None
    if hasher.hexdigest() != exe["sha256"]:
        raise Refused("executable_changed", "harness executable digest changed since authorization")
    if search_path:
        for route in record.get("routes") or []:
            bin_name = EXECUTABLES.get(route.get("harness"))
            if not bin_name:
                continue
            found = shutil.which(bin_name, path=search_path)
            if found and os.path.realpath(found) != path:
                raise Refused("executable_changed", f"{bin_name} on PATH resolves to another executable")


def check_clone(record, workspace):
    """The directory must still hold the independent clone the issuer inspected, not a replacement at its path."""
    expected = (record.get("clone") or {}).get("git_dir")
    dot_git = os.path.join(workspace, ".git")
    try:
        info = os.lstat(dot_git)
    except OSError:
        info = None
    if not info or not stat.S_ISDIR(info.st_mode) or expected != [info.st_dev, info.st_ino] or \
            any(os.path.lexists(os.path.join(dot_git, n)) for n in ("commondir", "objects/info/alternates")) or \
            os.path.islink(os.path.join(dot_git, "objects")):
        raise Refused("workspace_path_substituted", "the authorized clone was replaced or now shares objects")


def private_endpoint(url):
    """The base URL of a loopback or private-network endpoint, or a refusal."""
    parts = urllib.parse.urlsplit(url or "")
    try:
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.path not in ("", "/") \
                or parts.query or parts.fragment:
            raise ValueError
        for info in socket.getaddrinfo(parts.hostname, parts.port or 80):
            address = ipaddress.ip_address(info[4][0])
            if not (address.is_private or address.is_loopback) or address.is_link_local:
                raise ValueError
    except (OSError, ValueError):
        raise Refused("local_provider_unverified", "the endpoint is not a private-network address") from None
    return f"{parts.scheme}://{parts.netloc}"


def observe_local_model(base_url, model, *, timeout=15):
    """The installed model's digest, after checking that the server itself has cloud features disabled. Lists only."""
    base = private_endpoint(base_url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # never through any proxy

    def get(path):
        with opener.open(base + path, timeout=timeout) as response:
            return json.loads(response.read(1 << 20))

    if model.endswith(("cloud", ":cloud")):
        raise Refused("local_provider_unverified", "hosted models are not local")
    try:
        if (get("/api/status").get("cloud") or {}).get("disabled") is not True:
            raise Refused("local_provider_unverified", "the server has not disabled cloud models (OLLAMA_NO_CLOUD)")
        found = [m for m in get("/api/tags").get("models") or [] if m.get("name") == model]
    except (OSError, ValueError, AttributeError):
        raise Refused("local_provider_unverified", "the endpoint did not answer") from None
    if len(found) != 1 or found[0].get("remote_host") or found[0].get("remote_model") or not found[0].get("digest"):
        raise Refused("local_provider_unverified", "the exact model is not installed locally")
    return found[0]["digest"]


def check_local_provider(record):
    local = record.get("local_provider") or {}
    if observe_local_model(local.get("base_url"), str(local.get("model"))) != local.get("digest"):
        raise Refused("local_provider_unverified", "the installed model changed since authorization")


def check_local_isolation(*, home, workspace):
    """A local session must have no stored provider credential to use and no project config to widen providers."""
    for name in OPENCODE_PROJECT_CONFIG:
        if os.path.lexists(os.path.join(workspace, name)):
            raise Refused("unexpected_metered_credential", f"the workspace carries OpenCode configuration ({name})")
    store = Path(home) / OPENCODE_CREDENTIAL_STORE
    if store.exists() and any(n.name == "auth.json" or n.suffix == ".db" for n in store.iterdir()):
        raise Refused("unexpected_metered_credential", "this HOME holds an OpenCode credential store")


def claim(state_dir, record, session_id):
    """Bind a record to the first session that uses it. Atomic: concurrent claimants cannot both win."""
    if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
        raise Refused("session_unknown")
    pinned = record.get("session_id")
    if pinned is not None and pinned != session_id:
        raise Refused("session_mismatch")
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if pinned is None:  # a renewal of the same directory stays with the session that already used it
        for earlier in record.get("continues") or []:
            old = state_dir / f"{earlier}.claim"
            if AUTHORIZATION_ID.fullmatch(str(earlier)) and old.exists() and old.read_text().strip() != session_id:
                raise Refused("session_mismatch", "this directory belongs to an earlier session")
    path = state_dir / f"{record['authorization_id']}.claim"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        # A concurrent winner may not have finished writing yet; an empty claim is never treated as ours.
        if path.read_text().strip() != session_id:
            raise Refused("session_mismatch") from None
        return
    try:
        os.write(fd, session_id.encode())
    finally:
        os.close(fd)
