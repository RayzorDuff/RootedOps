#!/usr/bin/env python3
"""Fail-closed billing protection for Omnigent worker launches (no inference, no network by default).

A launch is allowed only when every check below passes; anything unknown is a refusal, never a pass:

* the route's billing status is *verified* (fresh, for this provider and exact model), never merely absent;
* the exact model is pinned and qualified (no dynamic router such as ``openrouter/free``, no catalog default);
* no credential that would move the harness onto a metered API is present in the launch environment, and a
  free route carries only its own provider's credential;
* an exhausted worker stays exhausted: no automatic switch to another route or to a paid one;
* a restored (non-production) environment holds no production billing credential.

Only environment-variable *names* and whether they are non-empty are ever read; values are never stored or
returned. ``collect_openrouter`` is the single network helper (two read-only GETs) and is called only by an
operator with ``--live``; tests inject an opener.

Estimated API-equivalent cost is telemetry. It is never treated as a subscription charge or as spend.
"""

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import stat
import sys
import urllib.error
import urllib.request

DECISION_KIND = "rootedops.billing_guard_decision"
EVIDENCE_MAX_AGE_SECONDS = 24 * 3600
VERIFIED_STATUSES = {"verified_free", "subscription_included"}

# Credentials that turn a subscription or free harness into a metered one if it merely exists in the environment.
METERED_CREDENTIALS = {
    "claude-native": {
        "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS",
        "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_SKIP_BEDROCK_AUTH", "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_GATEWAY", "CLAUDE_CONFIG_DIR",
        "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_BASE_URL", "ANTHROPIC_FOUNDRY_API_KEY",
        "AWS_BEARER_TOKEN_BEDROCK",
    },
    "codex-native": {
        "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY", "CODEX_HOME", "AZURE_OPENAI_API_KEY",
        "AZURE_OPENAI_ENDPOINT",
    },
    "antigravity-native": {
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_QUOTA_PROJECT", "VERTEX_API_KEY", "AGY_ADC_AUTH",
    },
    # OpenCode forwards OPENAI_/ANTHROPIC_/OPENCODE_ variables to its harness (Omnigent 0.24.0); a free worker carries none.
    "opencode-native": {
        "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_BASE_URL", "ANTHROPIC_BASE_URL",
        "CODEX_API_KEY", "AZURE_OPENAI_API_KEY", "OPENCODE_API_KEY", "OPENCODE_AUTH_CONTENT", "OPENCODE_CONFIG",
        "OPENCODE_CONFIG_CONTENT", "OPENCODE_CONFIG_DIR", "OLLAMA_API_KEY",
    },
}
PROVIDER_CREDENTIALS = {
    "google": {"GEMINI_API_KEY"}, "groq": {"GROQ_API_KEY"}, "openrouter": {"OPENROUTER_API_KEY"},
    "cloudflare-workers-ai": {"CLOUDFLARE_API_KEY", "CLOUDFLARE_ACCOUNT_ID"}, "nvidia": {"NVIDIA_API_KEY"},
}
ALL_PROVIDER_CREDENTIALS = set().union(*PROVIDER_CREDENTIALS.values())
# OpenRouter's Free Models Router selects only among zero-price models, so it is a verified free-only route
# (docs/ai/free-inference-providers.json: free_verified, live_public_catalog_zero_price). Every other router
# (``openrouter/auto``, ``:nitro``, ``:floor``, ``:online`` and any unknown one) can pick a paid model, so
# free-only behaviour cannot be established and an exact qualified model is required instead.
FREE_ONLY_ROUTERS = frozenset({"openrouter/free", "openrouter/openrouter/free"})
ROUTER_SUFFIXES = (":nitro", ":floor", ":online", ":exacto")
ROUTER_NAMES = frozenset({"openrouter/auto", "openrouter/openrouter/auto", "auto"})
# Routing-policy provider ids are not catalog ids; map them so evidence and credentials line up.
PROVIDER_ALIASES = {"openrouter-free": "openrouter", "groq-free": "groq", "gemini-api": "google",
                    "gemini": "google", "runcrate-free": "runcrate"}
# Environment names that identify production billing; a restored environment must not carry them.
PRODUCTION_BILLING_MARKERS = ("STRIPE_", "PAYPAL_", "ECWID_", "WOO_", "ERPNEXT_API", "PRODUCTION_")


def canonical_provider(provider):
    return PROVIDER_ALIASES.get(provider, provider)


def route_kind(model):
    """``exact`` | ``free_only_router`` | ``unrestricted_router`` for a model identifier."""
    if not isinstance(model, str) or not model:
        return "unspecified"
    if model in FREE_ONLY_ROUTERS:
        return "free_only_router"
    bare = model.split("/")[-1]
    if model in ROUTER_NAMES or bare == "auto" or model.endswith(ROUTER_SUFFIXES):
        return "unrestricted_router"
    return "exact"


def _paid_model(worker, model, kind):
    """True when a free worker on a mixed provider names a model outside its verified zero-cost set."""
    if kind == "free_only_router" or worker.get("cost_tier") not in ("free", None) \
            or not worker.get("paid_models_present"):
        return False
    provider = canonical_provider(worker.get("provider"))
    if provider == "openrouter":
        return not str(model).endswith(":free")
    allowlist = worker.get("free_model_allowlist")
    return not (isinstance(allowlist, list) and model in allowlist)


def _now(now):
    return now or dt.datetime.now(dt.timezone.utc)


def _parse(value):
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def present_names(env):
    """Names of variables that hold a non-empty value; values are discarded here."""
    return sorted(k for k, v in (env or {}).items() if isinstance(v, str) and v.strip())


def decide_launch(*, worker, model, environment, billing_evidence, qualified_models, quota=None,
                  requested_route=None, restored_environment=False, now=None):
    """Return ``{"allowed": bool, "reasons": [...], ...}``; reasons are machine codes with details."""
    now = _now(now)
    reasons = []

    def refuse(code, detail, **facts):
        reasons.append({"code": code, "detail": detail, **facts})

    if environment is None:  # not inspected is not the same as verified empty
        refuse("environment_unobserved", "the launch environment was not inspected")
        environment = {}
    harness, provider = worker.get("harness"), canonical_provider(worker.get("provider"))
    route = f"{provider}/{model}" if provider else str(model)
    kind = route_kind(model)
    # 1. billing status must be verified, fresh and about this exact route
    ev = billing_evidence if isinstance(billing_evidence, dict) else {}
    status, checked = ev.get("status"), _parse(ev.get("verified_at"))
    if status is None or status == "unknown":
        refuse("billing_status_unknown", "billing status is unknown; unknown is never treated as free")
    elif status not in VERIFIED_STATUSES:
        refuse("billing_status_not_free", "the route is not verified free or subscription-included", status=status)
    elif checked is None or (now - checked).total_seconds() > EVIDENCE_MAX_AGE_SECONDS or checked > now:
        refuse("billing_evidence_stale", "billing evidence is missing a time, in the future, or older than 24 hours")
    if ev and (canonical_provider(ev.get("provider")) != provider or ev.get("model") != model):
        refuse("billing_evidence_mismatch", "evidence is for another provider or model",
               evidence_provider=ev.get("provider"), evidence_model=ev.get("model"))
    # 2. exact, qualified model
    if not isinstance(model, str) or not model:
        refuse("model_unspecified", "an exact model is required; the harness default is never used")
    elif kind == "unrestricted_router":
        refuse("unrestricted_router_refused", "this router can select a paid model, so free-only behaviour "
               "cannot be established; pin an exact qualified model", model=model)
    elif (qualified_models or {}).get(f"{harness}:{model}", {}).get("status") != "qualified":
        refuse("model_not_qualified", "the exact model (or free-only router) is not qualified for this harness "
               "and cannot be auto-dispatched", model=model, harness=harness)
    elif _paid_model(worker, model, kind):
        refuse("paid_model_rejected", "a free worker on a mixed provider may only run its verified free models",
               model=model, provider=provider)
    elif kind == "free_only_router" and status != "verified_free":
        refuse("free_only_router_needs_verified_free", "a router is dispatched only on verified free billing",
               model=model, status=status)
    # 3. credentials that would change the billing route
    names = set(present_names(environment))
    allowed = set(PROVIDER_CREDENTIALS.get(provider, ())) if status == "verified_free" else set()
    if not (provider and harness):
        refuse("route_incomplete", "the worker's provider and harness must be known")
    blocked_vars = METERED_CREDENTIALS.get(harness, set()) | ALL_PROVIDER_CREDENTIALS
    unexpected = sorted(
        n for n in names
        if (n in blocked_vars or n.removeprefix("OMNIGENT_") in blocked_vars)
        and n not in allowed and n.removeprefix("OMNIGENT_") not in allowed
    )
    if unexpected:
        refuse("unexpected_credentials", "credentials for another or metered route are present in the launch "
               "environment", names=unexpected)
    # 4. no silent route change or paid fallback
    if requested_route is not None and requested_route != route:
        refuse("route_change_refused", "a different route was requested than the verified one",
               verified=route, requested=requested_route)
    if isinstance(quota, dict):
        qstate = quota.get("state")
        if qstate == "exhausted":
            refuse("quota_exhausted_no_fallback", "the worker's allowance is exhausted; there is no automatic fallback")
        elif qstate not in ("available", "bounded_manual"):
            refuse("quota_unavailable_no_fallback",
                   "worker allowance is unknown or unavailable; unknown allowance is never available",
                   quota_state=qstate)
    # 5. restored environments
    if restored_environment:
        prod = sorted(n for n in names if n.startswith(PRODUCTION_BILLING_MARKERS))
        if prod:
            refuse("production_credentials_in_restored_environment",
                   "a restored environment must not hold production billing credentials", names=prod)
    return {"kind": DECISION_KIND, "allowed": not reasons, "route": route, "route_kind": kind,
            "billing_status": status, "reasons": reasons,
            "checked_at": now.replace(microsecond=0).isoformat()}


# ------------------------------------------------ launch-environment collection

def relevant_name(name):
    return (name in ALL_PROVIDER_CREDENTIALS or any(name in v for v in METERED_CREDENTIALS.values())
            or name.startswith(PRODUCTION_BILLING_MARKERS) or name.startswith(("ANTHROPIC_", "OPENAI_", "OPENCODE_")))


def environment_names_of_process(pid, *, proc_root="/proc"):
    """Names (never values) of billing-relevant variables set for a process of this same account.

    Reads ``/proc/PID/environ``, which the kernel only permits for the same user; a process of another account
    raises ``PermissionError`` and the caller must treat the environment as unknown (the guard then refuses
    nothing by itself, so the orchestrator must not authorize without this evidence).
    """
    raw = Path(proc_root, str(int(pid)), "environ").read_bytes()
    names = set()
    for item in raw.split(b"\0"):
        key, sep, value = item.partition(b"=")
        if sep and value.strip():
            name = key.decode("ascii", "replace")
            if relevant_name(name):
                names.add(name)
    return sorted(names)


# ------------------------------------------------------------ usage telemetry

def normalize_claude_usage(obs):
    """Validate an operator- or collector-supplied Claude usage observation (window percentages only).

    Any window that is not reported stays ``None`` (unknown); nothing is estimated. ``api_equivalent_cost_usd``
    is carried as informational telemetry and is explicitly not a charge.
    """
    if not isinstance(obs, dict) or obs.get("source") not in ("cli_json", "read_only_api", "local_telemetry",
                                                              "native_usage_screen"):
        raise ValueError("usage observation needs a supported source")
    out = {"source": obs["source"], "observed_at": obs.get("observed_at"), "windows": {}}
    for name in ("five_hour", "weekly"):
        w = (obs.get("windows") or {}).get(name)
        pct = w.get("used_percent") if isinstance(w, dict) else None
        valid = isinstance(pct, (int, float)) and not isinstance(pct, bool) and 0 <= pct <= 100
        out["windows"][name] = {"used_percent": pct if valid else None, "resets_at": (w or {}).get("resets_at")
                                if valid else None}
    out["billing_basis"] = "subscription"
    out["extra_usage_credits"] = "disabled" if obs.get("extra_usage") in (False, "disabled") else "unknown"
    out["api_equivalent_cost_usd"] = obs.get("api_equivalent_cost_usd")
    out["api_equivalent_cost_note"] = "estimate of API list price; not a subscription charge and not spend"
    return out


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def summarize_openrouter(credits, key, activity=None, *, usage_scope_note=None):
    """Interpret the read-only OpenRouter payloads; anything not returned stays ``None`` or is listed unresolved.

    ``activity`` is ``GET /api/v1/activity`` (needs a management key): daily rows with ``usage`` in USD and
    ``requests`` per model. Without it, historical consumption and free-request counts are reported as unknown.
    """
    c = (credits or {}).get("data") or {}
    k = (key or {}).get("data") or {}
    total, used = _num(c.get("total_credits")), _num(c.get("total_usage"))
    remaining = round(total - used, 6) if total is not None and used is not None else None
    # Free models: 20 requests/minute; 50/day until at least 10 credits were ever purchased, then 1,000/day.
    free_daily = None if total is None else (1000 if total >= 10 else 50)
    rows = [r for r in (activity or {}).get("data") or [] if isinstance(r, dict)]
    spend = round(sum(_num(r.get("usage")) or 0 for r in rows), 6) if rows else None
    free_requests = sum(int(_num(r.get("requests")) or 0) for r in rows
                        if str(r.get("model", "")).endswith(":free") or str(r.get("model", "")).endswith("/free")
                        ) if rows else None
    paid_rows = sorted({r.get("model") for r in rows if (_num(r.get("usage")) or 0) > 0}) if rows else None
    unattributed = (round(used - spend, 6) if used is not None and spend is not None and abs(used - spend) > 0.01
                    else None)
    return {
        "purchased_credits_total": total, "usage_total": used, "remaining_credits": remaining,
        "negative_balance_blocks_free_models": None if remaining is None else remaining < 0,
        "free_requests_per_day_cap": free_daily, "free_requests_per_minute_cap": 20,
        "key": {"label_present": bool(k.get("label")), "usage": _num(k.get("usage")),
                "usage_daily": _num(k.get("usage_daily")), "usage_monthly": _num(k.get("usage_monthly")),
                "limit": _num(k.get("limit")), "limit_remaining": _num(k.get("limit_remaining")),
                "is_free_tier": k.get("is_free_tier")},
        "activity": None if not rows else {"days_covered": len({r.get("date") for r in rows}),
                                           "spend_usd": spend, "free_model_requests": free_requests,
                                           "models_with_spend": paid_rows,
                                           "unattributed_account_usage_usd": unattributed},
        "quota_scope": "account-wide: extra keys share the free-model pool and the credit balance",
        "unresolved": [n for n, v in (("remaining_credits", remaining), ("key_usage", _num(k.get("usage"))),
                                      ("historical_consumption", spend), ("free_request_count", free_requests))
                       if v is None],
        "note": usage_scope_note,
    }


def read_key_file(path, *, uid=None):
    """Read an account-local key file (0600, same owner, regular, small). The value is never logged."""
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != (os.getuid() if uid is None else uid) \
            or st.st_mode & 0o077 or st.st_size > 4096:
        raise ValueError("key file must be a private regular file owned by this account")
    return Path(path).read_text().strip()


def _get_json(path, token, opener, timeout):
    req = urllib.request.Request("https://openrouter.ai" + path, method="GET",
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    try:
        with opener(req, timeout=timeout) as resp:
            return "ok", json.loads(resp.read(1 << 20).decode())
    except urllib.error.HTTPError as exc:
        return {401: "key_rejected", 402: "payment_required", 403: "requires_management_key",
                404: "not_found", 429: "rate_limited"}.get(exc.code, f"http_{exc.code}"), None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return f"failed_{type(exc).__name__}", None


def collect_openrouter(env, *, opener=urllib.request.urlopen, timeout=15, key_file=None):
    """Read-only GETs (credits, key, activity); never an inference or a purchase.

    The key comes from ``key_file`` (an OpenCode ``{file:}`` key) or ``OPENROUTER_API_KEY``; a separate
    ``OPENROUTER_MANAGEMENT_KEY`` enables the activity history. Each endpoint reports its own status so a 403 on
    activity still yields the balance. Run as the worker account that holds the key; the key is never output.
    """
    token = read_key_file(key_file) if key_file else (env or {}).get("OPENROUTER_API_KEY", "").strip()
    if not token:
        raise ValueError("no OpenRouter key: give --key-file or set OPENROUTER_API_KEY for this read-only collection")
    manager = (env or {}).get("OPENROUTER_MANAGEMENT_KEY", "").strip() or token
    plan = (("credits", "/api/v1/credits", manager), ("key", "/api/v1/key", token),
            ("activity", "/api/v1/activity", manager))
    status, payload = {}, {}
    for name, path, secret in plan:
        status[name], payload[name] = _get_json(path, secret, opener, timeout)
    if all(v != "ok" for v in status.values()):
        raise ValueError("read-only collection failed for every endpoint: " + json.dumps(status, sort_keys=True))
    out = summarize_openrouter(payload["credits"], payload["key"], payload["activity"])
    out.update(kind="rootedops.openrouter_usage_observation", source="read_only_api",
               collected_at=dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
               endpoints=status, inference_requests=0, purchases=0)
    return out


# ------------------------------------------------ provider coexistence

def coexistence_report(catalog, enabled):
    """Can these free providers be enabled together without a paid fallback or a shared hidden pool?"""
    by_id = {p["provider_id"]: p for p in catalog["providers"]}
    problems, pools = [], {}
    for pid in enabled:
        p = by_id.get(pid)
        if p is None:
            problems.append({"code": "provider_unknown", "provider": pid})
            continue
        if not p.get("zero_cost_rule"):
            problems.append({"code": "zero_cost_rule_missing", "provider": pid})
        pinned = [m for m in p.get("free_models", []) if not m.get("dynamic_router")]
        if p.get("paid_models_present") and not pinned:
            problems.append({"code": "no_pinned_free_model", "provider": pid,
                             "detail": "a mixed provider needs an exact free allowlist"})
        if any(m.get("dynamic_router") for m in p.get("free_models", [])):
            problems.append({"code": "dynamic_router_present", "provider": pid, "severity": "info",
                             "detail": "the router entry is never dispatched; only pinned models are"})
        pools.setdefault(p.get("quota_scope"), []).append(pid)
    return {"enabled": list(enabled), "fallback_policy": "none: a worker is bound to one provider/model; "
            "exhaustion stops it and the orchestrator reassigns by explicit approval, never by provider switch",
            "problems": [x for x in problems if x.get("severity") != "info"],
            "info": [x for x in problems if x.get("severity") == "info"],
            "shared_quota_pools": {k: v for k, v in pools.items() if len(v) > 1}}


def acceptance_plan(catalog, provider_id):
    """Bounded operator commands for one provider; each states the allowance it consumes. Printed, never run."""
    p = next(x for x in catalog["providers"] if x["provider_id"] == provider_id)
    cfg = "python3 scripts/ai_free_providers.py"
    steps = [
        {"command": f"{cfg} status", "inference_requests": 0, "purpose": "CLI, config and credential presence only"},
        {"command": f"{cfg} validate", "inference_requests": 0, "purpose": "existing opencode.json against the "
         "v2 schema and the zero-cost policy"},
        {"command": f"{cfg} apply --enable {provider_id} --only-verified-free --dry-run", "inference_requests": 0,
         "purpose": "show the exact configuration change; nothing written"},
    ]
    if provider_id == "openrouter":
        steps.append({"command": f"{cfg} probe-models --provider openrouter", "inference_requests": 0,
                      "purpose": "public catalog: confirm the pinned :free model is still zero-priced"})
        steps.append({"command": "python3 scripts/ai_billing_guard.py openrouter-usage --live",
                      "inference_requests": 0, "purpose": "read-only credit/usage balance (operator, one key)"})
    steps += [
        {"command": f"{cfg} apply --enable {provider_id} --only-verified-free", "inference_requests": 0,
         "purpose": "write the provider (still disabled unless the credential exists); backup is automatic"},
        {"command": None, "manual": "one Omnigent OpenCode session on a pinned model of this provider that "
         "answers a fixed one-line prompt", "inference_requests": 1,
         "requires": [p["zero_cost_rule"], "billing evidence status verified_free for this provider and model "
                      "recorded first (decide must allow the launch)", "operator present"]},
    ]
    return {"provider": provider_id, "steps": steps,
            "stop_if": ["any step reports a charge, a paid model, or an unexpected credential"]}


# ------------------------------------------------------------------ CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("decide", help="evaluate one launch from a JSON request on stdin (no network)")
    d.add_argument("--env-names-from-environ", action="store_true",
                   help="use this process's environment (names only) instead of the request's environment_names")
    e = sub.add_parser("environment", help="names of billing-relevant variables in a same-account process")
    e.add_argument("--pid", type=int, required=True, help="the Omnigent runner or harness process")
    o = sub.add_parser("openrouter-usage", help="read-only credit/usage collection (operator only)")
    o.add_argument("--live", action="store_true", required=True)
    o.add_argument("--key-file", help="account-local key file (for example ~/.config/opencode-secrets/NAME)")
    c = sub.add_parser("coexistence")
    c.add_argument("--catalog", default=str(Path(__file__).resolve().parents[1] / "docs/ai/free-inference-providers.json"))
    c.add_argument("providers", nargs="+")
    args = ap.parse_args(argv)
    if args.cmd == "decide":
        req = json.load(sys.stdin)
        if args.env_names_from_environ:
            env = os.environ
        elif "environment_names" not in req or req["environment_names"] is None:
            env = None
        else:
            env = {n: "x" for n in req["environment_names"]}
        out = decide_launch(worker=req["worker"], model=req.get("model"), environment=env,
                            billing_evidence=req.get("billing_evidence"), qualified_models=req.get("qualified_models"),
                            quota=req.get("quota"), requested_route=req.get("requested_route"),
                            restored_environment=bool(req.get("restored_environment")))
        print(json.dumps(out, indent=2, sort_keys=True))
        return 0 if out["allowed"] else 5
    if args.cmd == "environment":
        print(json.dumps({"pid": args.pid, "environment_names": environment_names_of_process(args.pid)}, indent=2))
        return 0
    if args.cmd == "openrouter-usage":
        print(json.dumps(collect_openrouter(os.environ, key_file=args.key_file), indent=2, sort_keys=True))
        return 0
    cat = json.loads(Path(args.catalog).read_text())
    print(json.dumps(coexistence_report(cat, args.providers), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
