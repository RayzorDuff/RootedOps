#!/usr/bin/env python3
"""Read-only native worker identity and allowance inventory, without inference."""

import argparse
import asyncio
import datetime as dt
import hashlib
import hmac
import json
import os
from pathlib import Path
import pwd
import re
import signal
import stat
import subprocess
import sys

PROFILES = {
    "ai-edanks": ("codex", "antigravity"),
    "ai-dank": ("codex", "antigravity"),
    "ai-rooted": ("codex", "antigravity", "claude"),
}
TIMEOUT = 35
# Optional operator-issued key for private quota-domain identifiers. The same
# key is installed in every worker account so shared pools still correlate.
QUOTA_DOMAIN_KEY = ".config/rootedops/quota-domain.key"
UNKEYED_SCHEME = "sha256-unkeyed"
INVALID_KEY_SCHEME = "invalid_key"
MAX_RESPONSE = 1024 * 1024


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def utc_reset(value):
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat()
        if isinstance(value, str) and value:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                return parsed.astimezone(dt.timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        pass
    return None


def fraction(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
        return value
    return None


def domain(provider, *parts, key=None):
    if not all(isinstance(p, str) and p for p in parts):
        return None
    payload = json.dumps([provider, *parts]).encode()
    if key is not None:
        return hmac.new(key, payload, hashlib.sha256).hexdigest()
    return hashlib.sha256(payload).hexdigest()


def quota_domain_key(account, home):
    """Return (key, scheme). No key file: legacy unkeyed digest.

    The key must be a private regular file owned by the worker (not a link,
    no group/other access, 32-1024 bytes). A present but unacceptable key
    disables quota domains rather than silently falling back to unkeyed.
    """
    path = Path(home) / QUOTA_DOMAIN_KEY
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None, UNKEYED_SCHEME
    except OSError:
        return None, INVALID_KEY_SCHEME
    try:
        owner = pwd.getpwnam(account).pw_uid
        if not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_mode & 0o077 \
                or not 32 <= info.st_size <= 1024:
            return None, INVALID_KEY_SCHEME
        key = path.read_bytes().strip()
    except (KeyError, OSError):
        return None, INVALID_KEY_SCHEME
    if len(key) < 32:
        return None, INVALID_KEY_SCHEME
    key_id = hmac.new(key, b"rootedops-quota-domain-key-id", hashlib.sha256).hexdigest()[:16]
    return key, "hmac-sha256:" + key_id


def group_state(windows):
    values = [w["remaining_fraction"] for w in windows]
    if any(v == 0 for v in values):
        return "exhausted"
    if not values or any(v is None for v in values):
        return "unknown"
    return "available"


def codex_usage(data):
    groups = []
    buckets = data.get("rateLimitsByLimitId")
    if not isinstance(buckets, dict) or not buckets:
        default = data.get("rateLimits")
        buckets = {"codex": default} if isinstance(default, dict) else {}
    for key, bucket in buckets.items():
        if not isinstance(bucket, dict):
            continue
        windows = []
        for label in ("primary", "secondary"):
            item = bucket.get(label)
            if not isinstance(item, dict):
                continue
            used = item.get("usedPercent")
            used_fraction = fraction(used / 100) if isinstance(used, (int, float)) and not isinstance(used, bool) else None
            windows.append({
                "window": label,
                "duration_minutes": item.get("windowDurationMins"),
                "remaining_fraction": 1 - used_fraction if used_fraction is not None else None,
                "reset_at": utc_reset(item.get("resetsAt")),
            })
        state = group_state(windows)
        if bucket.get("rateLimitReachedType") or bucket.get("spendControlReached"):
            state = "blocked"
        groups.append({"id": key, "state": state, "windows": windows})
    state = "unknown"
    if data.get("ordinaryUsageAllowed") is False:
        state = "blocked"
    elif groups and any(g["state"] == "available" for g in groups):
        state = "available" if data.get("ordinaryUsageAllowed") is True else "unknown"
    elif groups and all(g["state"] in ("blocked", "exhausted") for g in groups):
        state = "blocked"
    return state, groups


def agy_usage(data):
    if data.get("status") != "SUCCESS":
        return "unknown", []
    command = data.get("command")
    if not isinstance(command, dict) or command.get("name") != "usage":
        return "unknown", []
    payload = command.get("data")
    if not isinstance(payload, dict) or not isinstance(payload.get("groups"), list):
        return "unknown", []
    groups = []
    for group in payload["groups"]:
        if not isinstance(group, dict) or not isinstance(group.get("buckets"), list):
            continue
        windows = []
        for bucket in group["buckets"]:
            if not isinstance(bucket, dict):
                continue
            windows.append({
                "id": bucket.get("id"),
                "window": bucket.get("window"),
                "remaining_fraction": fraction(bucket.get("remaining_fraction")),
                "reset_at": utc_reset(bucket.get("reset_time")),
            })
        groups.append({"name": group.get("name"), "description": group.get("description"),
                       "windows": windows, "state": group_state(windows)})
    state = "available" if any(g["state"] == "available" for g in groups) else "unknown"
    if groups and all(g["state"] == "exhausted" for g in groups):
        state = "exhausted"
    return state, groups


def native_environment(account, home):
    # Do not inherit API keys, custom provider URLs or other users' configuration.
    return {"HOME": home, "USER": account, "LOGNAME": account,
            "PATH": home + "/.local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"}


def run_native(args, env, home, *, include_stderr=False):
    result = subprocess.run(args, cwd=home, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=TIMEOUT)
    if len(result.stdout) + len(result.stderr) > MAX_RESPONSE:
        raise ValueError("oversized response")
    output = result.stdout + (b"\n" + result.stderr if include_stderr else b"")
    return result.returncode, output.decode("utf-8", errors="strict")


def checked(args, env, home):
    code, output = run_native(args, env, home)
    if code:
        raise RuntimeError("native command unsuccessful")
    return output


async def codex_rpc(env, home):
    proc = await asyncio.create_subprocess_exec(
        str(Path(home) / ".local/bin/codex"), "app-server",
        cwd=home, env=env, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        limit=MAX_RESPONSE, start_new_session=True,
    )

    async def send(message):
        proc.stdin.write((json.dumps(message) + "\n").encode())
        await proc.stdin.drain()

    async def receive(request_id):
        for _ in range(256):
            line = await proc.stdout.readline()
            if not line:
                raise RuntimeError("app server disconnected")
            response = json.loads(line)
            if response.get("id") == request_id:
                if "error" in response or not isinstance(response.get("result"), dict):
                    raise RuntimeError("RPC rejected")
                return response["result"]
        raise RuntimeError("response limit exceeded")

    async def request(request_id, method, params=None):
        msg = {"id": request_id, "method": method}
        if params is not None:
            msg["params"] = params
        await send(msg)
        return await asyncio.wait_for(receive(request_id), TIMEOUT)

    try:
        await request(1, "initialize", {"clientInfo": {
            "name": "rootedops_inventory", "title": "RootedOps Inventory", "version": "0.1.0"}})
        await send({"method": "initialized", "params": {}})
        account = await request(2, "account/read", {"refreshToken": False})
        if not isinstance(account.get("account"), dict) or account["account"].get("type") != "chatgpt":
            return account, None
        try:
            limits = await request(3, "account/rateLimits/read")
        except (RuntimeError, ValueError, TimeoutError, OSError):
            limits = None
        return account, limits
    finally:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except TimeoutError:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()


def base_record(account, provider):
    return {
        "resource_id": account + "-" + provider, "linux_account": account,
        "provider": provider, "observed_at": utc_now(),
        "authenticated": None, "email": None, "plan": None,
        "quota_domain": None, "quota_state": "unknown", "quota_groups": [],
        "model_ids": None, "qualification": "not_evaluated",
        "status": "unknown", "source": None,
    }


def collect(account, provider, env, home):
    record = base_record(account, provider)
    key, record["quota_domain_scheme"] = quota_domain_key(account, home)

    def qdomain(*parts):
        if record["quota_domain_scheme"] == INVALID_KEY_SCHEME:
            return None
        return domain(provider, *parts, key=key)
    try:
        if provider == "codex":
            record["source"] = "codex_app_server"
            record["version"] = checked([home + "/.local/bin/codex", "--version"], env, home).strip()
            auth, limits = asyncio.run(codex_rpc(env, home))
            identity = auth.get("account")
            if not isinstance(identity, dict) or identity.get("type") != "chatgpt":
                record["authenticated"] = False if identity is None else None
                record["status"] = "unsupported_or_unauthenticated"
                return record
            record.update(authenticated=True, email=identity.get("email"), plan=identity.get("planType"))
            routing = auth.get("workspaceRouting")
            account_id = routing.get("chatgptAccountId") if isinstance(routing, dict) else None
            limit_id = limits.get("accountId") if isinstance(limits, dict) else None
            if account_id and limit_id and account_id != limit_id:
                record["status"] = "identity_mismatch"
                return record
            record["quota_domain"] = qdomain(account_id or limit_id)
            if limits is not None:
                record["quota_state"], record["quota_groups"] = codex_usage(limits)
            record["status"] = "ok" if record["quota_state"] != "unknown" else "quota_unknown"
        elif provider == "antigravity":
            record["source"] = "agy_cli"
            exe = home + "/.local/bin/agy"
            record["version"] = checked([exe, "--version"], env, home).strip()
            code, output = run_native([exe, "login", "--status"], env, home, include_stderr=True)
            match = re.search(r"^Signed in as ([^\s]+) \(Google OAuth\)\.?$", output, re.M)
            if code or not match:
                record["status"] = "auth_unverified"
                return record
            record.update(authenticated=True, email=match.group(1))
            record["quota_domain"] = qdomain(record["email"].casefold())
            payload = json.loads(checked([exe, "usage", "--json"], env, home))
            record["quota_state"], record["quota_groups"] = agy_usage(payload)
            try:
                output = checked([exe, "models"], env, home)
                record["model_ids"] = [line.split()[0] for line in output.splitlines() if line.strip()]
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                pass
            record["status"] = "ok" if record["quota_state"] != "unknown" else "quota_unknown"
        else:
            record["source"] = "claude_auth_status"
            exe = home + "/.local/bin/claude"
            if not os.path.isfile(exe):
                exe = "/usr/bin/claude"
            record["version"] = checked([exe, "--version"], env, home).strip()
            _, output = run_native([exe, "auth", "status"], env, home)
            data = json.loads(output)
            record["authenticated"] = data.get("loggedIn") if isinstance(data.get("loggedIn"), bool) else None
            if record["authenticated"] and data.get("authMethod") == "claude.ai":
                record.update(email=data.get("email"), plan=data.get("subscriptionType"),
                              organization=data.get("orgName"), login_expires_at=utc_reset(data.get("loginExpiresAt")))
                record["quota_domain"] = qdomain(data.get("orgId"), data.get("email"))
                record["status"] = "quota_unknown"
                record["quota_reason"] = ("team_allowance_query_not_supported"
                                          if record["plan"] == "team" else "allowance_query_not_supported")
            else:
                record["status"] = "unsupported_or_unauthenticated"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, TimeoutError, TypeError, AttributeError):
        # Do not echo native stderr, prompts, raw account payloads or credentials.
        record["status"] = "probe_failed"
    return record


def local(account):
    info = pwd.getpwuid(os.geteuid())
    if info.pw_name != account:
        raise SystemExit("Worker identity mismatch")
    os.chdir(info.pw_dir)
    env = native_environment(account, info.pw_dir)
    return [collect(account, p, env, info.pw_dir) for p in PROFILES[account]]


DEFAULT_FREE_PROVIDER_CATALOG = (
    Path(__file__).resolve().parents[1] / "docs" / "ai" / "free-inference-providers.json"
)


USAGE_STATES = ("unknown", "observed", "stale", "exhausted", "rate_limited")
USAGE_MAX_AGE_SECONDS = 3600
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
# Documented GET /api/v1/key fields that carry no secret. Names vary between
# OpenRouter documentation pages, so absent fields stay absent (never zero).
OPENROUTER_USAGE_FIELDS = ("usage", "usage_daily", "usage_weekly", "usage_monthly", "limit",
                           "limit_remaining", "limit_reset", "is_free_tier", "free_model_daily_requests")


def _free_providers_module():
    """The provider manager owns credential detection; reuse it when present."""
    path = Path(__file__).resolve().parent / "ai_free_providers.py"
    if not path.is_file():
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("ai_free_providers", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def usage_record(provider_id, *, quota_scope, quota_domain, observation=None, provider_report=None,
                 cooldown=None, now=None):
    """Build the per-resource usage contract without inventing allowance.

    *observation* holds locally observed counters (requests, input/output
    tokens, rate-limit failures) from RootedOps launch receipts or harness logs;
    *provider_report* holds fields a provider returned from a documented
    read-only query. Missing data stays ``None`` and ``state`` stays
    ``unknown``; old data becomes ``stale``; nothing here is ever "available".
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    obs = observation if isinstance(observation, dict) else {}
    observed_at = utc_reset(obs.get("observed_at"))
    failures = [f for f in (obs.get("rate_limit_failures") or []) if isinstance(f, dict)][-20:]
    local_obs = {
        "requests": _number(obs.get("requests")),
        "input_tokens": _number(obs.get("input_tokens")),
        "output_tokens": _number(obs.get("output_tokens")),
        "window_start": utc_reset(obs.get("window_start")),
        "observed_at": observed_at,
        "source": obs.get("source") if isinstance(obs.get("source"), str) else None,
    }
    failures = [{"at": utc_reset(f.get("at")), "status": f.get("status") if isinstance(f.get("status"), int) else None,
                 "kind": f.get("kind") if f.get("kind") in ("rate_limit", "quota_exhausted", "auth", "other") else "other",
                 "retry_after_seconds": _number(f.get("retry_after_seconds"))} for f in failures]
    state = "unknown"
    stamps = [observed_at, (provider_report or {}).get("observed_at")]
    latest = max((t for t in stamps if t), default=None)
    if latest:
        age = (now - dt.datetime.fromisoformat(latest.replace("Z", "+00:00"))).total_seconds()
        state = "observed" if age <= USAGE_MAX_AGE_SECONDS else "stale"
    # Provider credit figures (for example OpenRouter's USD ``limit_remaining``)
    # are reported as-is but never converted into a free-tier allowance.
    if any(f["kind"] == "quota_exhausted" for f in failures):
        state = "exhausted"
    if cooldown:
        state = "rate_limited"
    return {
        "state": state,
        "quota_scope": quota_scope,
        "quota_domain": quota_domain,
        "provider_reported": provider_report,
        "local_observed": local_obs,
        "rate_limit_failures": failures,
        "reset_at": cooldown or utc_reset(obs.get("reset_at")),
        "free_allowance_remaining": None,  # no documented source yet; never estimated
    }


def query_openrouter_key_usage(key_file, *, opener=None, timeout=15):
    """Opt-in, zero-token read of OpenRouter's documented ``GET /api/v1/key``.

    Reads the account-local key file only to authenticate this request; the
    key, its label and any other unlisted field are never returned.
    """
    import urllib.error
    import urllib.request
    out = {"provider": "openrouter", "query": "GET /api/v1/key", "observed_at": None,
           "tokens_consumed": 0, "error": None}
    try:
        st = os.lstat(key_file)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                or stat.S_IMODE(st.st_mode) & 0o077):
            out["error"] = "key_file_not_private"
            return out
        with open(key_file, encoding="utf-8") as handle:
            key = handle.read(4096).strip()
        req = urllib.request.Request(OPENROUTER_KEY_URL, method="GET", headers={
            "Authorization": "Bearer " + key, "Accept": "application/json",
            "User-Agent": "rootedops-worker-inventory"})
        del key
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as resp:
            body = resp.read(MAX_RESPONSE + 1)
        if len(body) > MAX_RESPONSE:
            raise ValueError("response too large")
        data = json.loads(body.decode("utf-8")).get("data")
        if not isinstance(data, dict):
            raise ValueError("missing data object")
        for field in OPENROUTER_USAGE_FIELDS:
            if field in data and (data[field] is None or isinstance(data[field], (int, float, bool, str))):
                out[field] = data[field]
        out["observed_at"] = utc_now()
    except urllib.error.HTTPError as exc:
        out["error"] = f"http_{exc.code}"
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        out["error"] = type(exc).__name__
    return out


def collect_api_providers(catalog_path=None, *, env=None, account=None, home=None, rate_limits=None,
                          usage_observations=None, opencode_config=None, stored=None,
                          provider_usage=None):
    """Collect read-only, zero-token API inference resource records.

    API-backed providers are represented separately from Linux accounts and
    native subscription-backed harnesses (``resource_kind: "api_inference"``).
    Never reads or returns credential values and never invents remaining quota
    percentages. Unknown allowances stay ``unknown``.
    """
    src = Path(catalog_path or DEFAULT_FREE_PROVIDER_CATALOG)
    catalog = json.loads(src.read_text(encoding="utf-8"))
    source_env = os.environ if env is None else env
    limits_by_provider = rate_limits if isinstance(rate_limits, dict) else {}
    usage_by_provider = usage_observations if isinstance(usage_observations, dict) else {}
    reported_by_provider = provider_usage if isinstance(provider_usage, dict) else {}
    fp = _free_providers_module()
    key = None
    scheme = UNKEYED_SCHEME
    if account and home:
        key, scheme = quota_domain_key(account, home)
    records = []
    for prov in catalog.get("providers", []):
        pid = prov["provider_id"]
        env_vars = list(prov.get("env_vars") or [])
        if fp is not None:
            # Same detection as provider enablement: file reference, store, env.
            creds = fp.credential_presence(prov, source_env, stored, opencode_config)
            cred_available = creds["credential_available"]
            cred_source = creds["credential_source"]
        else:
            present = {name: bool(isinstance(source_env.get(name), str) and source_env.get(name).strip())
                       for name in env_vars}
            cred_available = bool(env_vars) and all(present.values())
            cred_source = ("env:" + ",".join(env_vars)) if cred_available else "absent"
        qscope = prov.get("quota_scope")
        qdomain = None
        if scheme != INVALID_KEY_SCHEME and qscope:
            qdomain = domain(pid, qscope, key=key)
        rl = limits_by_provider.get(pid) or {}
        cooldown = utc_reset(rl.get("cooldown_until"))
        retry_after = rl.get("retry_after_seconds")
        if isinstance(retry_after, bool) or not isinstance(retry_after, (int, float)) or retry_after < 0:
            retry_after = None
        reachability = rl.get("reachability")
        if reachability not in ("reachable", "unreachable", "unknown"):
            reachability = "unknown"
        models = [m["id"] for m in prov.get("free_models", []) if isinstance(m, dict) and m.get("id")]
        records.append({
            "resource_id": "api-" + pid,
            "resource_kind": "api_inference",
            "provider": pid,
            "registry_id": prov.get("registry_id"),
            "observed_at": utc_now(),
            "provenance": "local_env_and_catalog",
            "credential_available": cred_available,
            "credential_source": cred_source,
            "auth_status": "configured_unverified" if cred_available else "missing_credentials",
            "config_status": "disabled_by_default" if not prov.get("enabled_default") else "enabled",
            "authenticated": None,
            "entitlement": prov.get("zero_cost_rule"),
            "cost_tier": prov.get("cost_tier"),
            "paid_models_present": bool(prov.get("paid_models_present")),
            "quota_domain": qdomain,
            "quota_domain_scheme": scheme,
            "shared_quota_group": qscope,
            "quota_state": "rate_limited" if cooldown else "unknown",
            "quota_groups": [],
            "budgets": prov.get("budgets"),
            "rate_limit": {
                "cooldown_until": cooldown,
                "retry_after_seconds": retry_after,
                "last_observed_at": utc_reset(rl.get("last_observed_at")),
            },
            "model_ids": models,
            "usage": usage_record(pid, quota_scope=qscope, quota_domain=qdomain,
                                  observation=usage_by_provider.get(pid),
                                  provider_report=reported_by_provider.get(pid), cooldown=cooldown),
            "reachability": reachability,
            "max_data_classification": (prov.get("privacy") or {}).get("max_data_classification", "public"),
            "qualification": prov.get("qualification", "not_evaluated"),
            "tokens_consumed": 0,
            "status": "quota_unknown" if cred_available else "missing_credentials",
            "source": "free_provider_catalog",
        })
    return records


def routing_snapshot(records, *, api_resources=None):
    """Keep scheduler fields only; never send runtime email or organization names."""
    keys = ("resource_id", "linux_account", "provider", "observed_at", "authenticated",
            "plan", "quota_domain", "quota_domain_scheme", "quota_state", "quota_groups", "model_ids",
            "qualification", "status", "source", "version", "quota_reason", "login_expires_at")
    out = {"schema_version": 1, "observed_at": utc_now(),
           "resources": [{k: row[k] for k in keys if k in row} for row in records]}
    if api_resources is not None:
        out["api_resources"] = api_resources
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--account", action="append", choices=PROFILES)
    ap.add_argument("--self", action="store_true",
                    help="query only the current dedicated worker, without sudo")
    ap.add_argument("--routing", action="store_true",
                    help="omit email and organization from versioned JSON; still private")
    ap.add_argument("--include-api-providers", action="store_true",
                    help="also emit zero-token API-backed inference provider records (separate list)")
    ap.add_argument("--usage-observations", type=Path,
                    help="JSON object of locally observed usage per API provider id (requests, tokens, "
                         "rate_limit_failures); never contacts a provider")
    ap.add_argument("--query-provider-usage", action="store_true",
                    help="opt-in documented zero-token usage queries (OpenRouter GET /api/v1/key) using "
                         "this account's {file:} key reference")
    ap.add_argument("--local-worker", choices=PROFILES, help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.self:
        if args.account or args.local_worker:
            ap.error("--self cannot be combined with account selection")
        account = pwd.getpwuid(os.geteuid()).pw_name
        if account not in PROFILES:
            ap.error("--self requires a configured dedicated worker identity")
        records = local(account)
    elif args.local_worker:
        if args.usage_observations or args.query_provider_usage:
            ap.error("usage options apply to --include-api-providers only")
        print(json.dumps(local(args.local_worker)))
        return 0
    elif os.geteuid() == 0:
        ap.error("run as a trusted non-root operator with existing sudo authorization")
    else:
        records = []
        source = Path(__file__).read_bytes()
        for account in args.account or PROFILES:
            try:
                # Stream reviewed source to the target account: no permission to access
                # the production checkout is required. Never grant sudo to workers.
                result = subprocess.run(
                    ["sudo", "-n", "-H", "-u", account, "--", "/usr/bin/python3", "-",
                     "--local-worker", account], input=source, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, timeout=360,
                )
                if result.returncode or len(result.stdout) > MAX_RESPONSE:
                    raise RuntimeError("worker probe failed")
                rows = json.loads(result.stdout)
                expected = [(account, p) for p in PROFILES[account]]
                if [(r.get("linux_account"), r.get("provider")) for r in rows] != expected:
                    raise RuntimeError("worker identity mismatch")
                records.extend(rows)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, TypeError, AttributeError, KeyError):
                for provider in PROFILES[account]:
                    row = base_record(account, provider)
                    row["status"] = "worker_probe_failed"
                    records.append(row)
    api_resources = None
    if args.include_api_providers:
        info = pwd.getpwuid(os.geteuid())
        fp = _free_providers_module()
        oc_config, stored, observations, reported = None, None, None, {}
        if fp is not None:
            try:
                oc_config = fp.read_json_if_exists(fp.default_config_path(Path(info.pw_dir)))
            except fp.ProviderConfigError:
                oc_config = None
            stored = fp.stored_opencode_provider_ids(Path(info.pw_dir))
        if args.usage_observations:
            observations = json.loads(args.usage_observations.read_text(encoding="utf-8"))
            if not isinstance(observations, dict):
                ap.error("--usage-observations must hold a JSON object keyed by provider id")
        if args.query_provider_usage and fp is not None:
            ref = fp.configured_key_reference(oc_config, "openrouter")
            if ref is not None:
                reported["openrouter"] = query_openrouter_key_usage(ref)
        api_resources = collect_api_providers(account=info.pw_name, home=info.pw_dir, stored=stored,
                                              opencode_config=oc_config, usage_observations=observations,
                                              provider_usage=reported)
    if args.routing:
        snapshot = routing_snapshot(records, api_resources=api_resources)
    else:
        snapshot = {"schema_version": 1, "observed_at": utc_now(), "resources": records}
        if api_resources is not None:
            snapshot["api_resources"] = api_resources
    print(json.dumps(snapshot, indent=2))
    return 1 if any(r["status"] in ("probe_failed", "worker_probe_failed", "identity_mismatch", "auth_unverified") for r in records) else 0


if __name__ == "__main__":
    raise SystemExit(main())
