#!/usr/bin/env python3
"""Free-worker activation: live public-catalog evidence, exact blockers, and account-specific operator commands.

Nothing here uses a key, spends inference allowance or changes a worker. ``evidence`` reads only public model
catalogs; ``report`` joins that with the routing policy, the managed-agent catalog and whatever production-host
evidence the operator supplies, and prints *why* each candidate is not yet registered; ``commands`` prints the exact
commands the operator runs as the worker account for the credential-sensitive steps and the single bounded canary.
"""

import argparse
import datetime as dt
import importlib.util
import json
from pathlib import Path
import sys
import urllib.request

_HERE = Path(__file__).resolve().parent
ROOT = _HERE.parent


def _load(name, filename):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _HERE / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


agents = _load("ai_omnigent_agents", "ai_omnigent_agents.py")
guard = _load("ai_billing_guard", "ai_billing_guard.py")

EVIDENCE_KIND = "rootedops.free_worker_catalog_evidence"
OPENROUTER_MODELS = "https://openrouter.ai/api/v1/models"
ZEN_MODELS = "https://opencode.ai/zen/v1/models"

# target -> (agent name, public source, public model id, provider-catalog id)
TARGETS = {
    "gemini-free": ("ro-opencode-gemini-free", None, "gemini-3.8-flash", "google"),
    "big-pickle": ("ro-opencode-free", "zen", "big-pickle", None),
    "openrouter-router": ("ro-opencode-openrouter-free", "openrouter", "openrouter/free", "openrouter"),
    "openrouter-gemma-4-31b": ("ro-opencode-openrouter-gemma-4-31b", "openrouter", "google/gemma-4-31b-it:free",
                               "openrouter"),
    "openrouter-gemma-4-26b": ("ro-opencode-openrouter-gemma-4-26b", "openrouter", "google/gemma-4-26b-a4b-it:free",
                               "openrouter"),
    "groq-free": ("ro-opencode-groq-free", None, "openai/gpt-oss-120b", "groq"),
}
# What only the operator (or a key-bearing read-only query) can establish for providers with no public catalog.
NEEDS_KEY_FOR_CATALOG = {"gemini-free": "GEMINI_API_KEY", "groq-free": "GROQ_API_KEY"}


def _fetch(url, opener=urllib.request.urlopen, timeout=20):
    request = urllib.request.Request(url, headers={"Accept": "application/json",
                                                   "User-Agent": "rootedops-catalog-check/1"})  # generic; no contact data
    with opener(request, timeout=timeout) as resp:
        return json.loads(resp.read(8 << 20).decode())


def public_evidence(opener=urllib.request.urlopen, now=None):
    """Zero-price and tool-support of public catalog entries (two unauthenticated GETs; no inference)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    models = {}
    try:
        for m in _fetch(OPENROUTER_MODELS, opener).get("data", []):
            price = m.get("pricing") or {}
            zero = all(str(price.get(k, "x")) in ("0", "0.0", "0.00") for k in ("prompt", "completion"))
            models[f"openrouter:{m.get('id')}"] = {"zero_price": zero, "context": m.get("context_length"),
                                                   "tools": "tools" in (m.get("supported_parameters") or [])}
    except (OSError, ValueError):
        models["openrouter:_error"] = {"error": "catalog_unreachable"}
    try:
        for m in _fetch(ZEN_MODELS, opener).get("data", []):
            text = (m.get("cost") or {}).get("text") or {}
            zero = (text.get("input") or {}).get("price") == 0 and (text.get("output") or {}).get("price") == 0
            models[f"zen:{m.get('id')}"] = {"zero_price": zero, "context": (m.get("limit") or {}).get("context"),
                                            "tools": ((m.get("capabilities") or {}).get("tools") or {}).get("supported")}
    except (OSError, ValueError):
        models["zen:_error"] = {"error": "catalog_unreachable"}
    return {"kind": EVIDENCE_KIND, "observed_at": now.replace(microsecond=0).isoformat(),
            "method": "unauthenticated public catalogs; no key, no inference, no purchase", "models": models}


def _blocker(code, detail, owner, **facts):
    return {"code": code, "detail": detail, "resolved_by": owner, **facts}


def report(*, catalog, policy, providers, public, evidence=None, qualified=None, billing=None, now=None):
    """Per-target blockers. ``evidence`` is ``{"inventories": [...], "provider_status": [...], "acceptance": {...}}``."""
    now = now or dt.datetime.now(dt.timezone.utc)
    evidence = evidence or {}
    ev = agents.Evidence(inventories=evidence.get("inventories", ()), provider_status=evidence.get("provider_status", ()),
                         acceptance=evidence.get("acceptance"))
    plan = agents.plan(catalog, policy, providers, ev, now=now)
    rows = {r["agent_name"]: ("register", r) for r in plan["register"]}
    rows.update({r["agent_name"]: ("withheld", r) for r in plan["withheld"]})
    workers = {w["worker_id"]: w for w in policy["workers"]}
    out = {}
    for target, (agent, source, model_id, provider_id) in TARGETS.items():
        entry = next(a for a in catalog["agents"] if a["agent_name"] == agent)
        blockers = []
        for wid in entry.get("workers", []):
            w = workers[wid]
            if not w.get("host_name"):
                blockers.append(_blocker("worker_unassigned", f"{wid} is not assigned to a worker account", "operator"))
            if w.get("status", "active") != "active":
                blockers.append(_blocker(f"worker_status_{w['status']}", f"{wid} is {w['status']} in the routing policy",
                                         "operator"))
            if not w.get("model"):
                blockers.append(_blocker("worker_model_not_pinned", f"{wid} pins no exact model", "development"))
        state, row = rows[agent]
        if state == "withheld":
            for r in row["reasons"]:
                if r != "no_ready_host":
                    detail = entry.get("picker_rollout_reason") or "managed-agent registration gate"
                    blockers.append(_blocker(r, detail, "operator"))
            for h in row["hosts"]:
                for r in h["reasons"]:
                    blockers.append(_blocker(r, f"on host {h['host']}", "operator", host=h["host"]))
        if source:
            pub = (public or {}).get("models", {}).get(f"{source}:{model_id}")
            if pub is None or "error" in (pub or {}):
                blockers.append(_blocker("public_catalog_unavailable", "the public catalog was not reachable or lacks "
                                         "the model", "evidence"))
            elif not pub["zero_price"]:
                blockers.append(_blocker("public_catalog_not_free", f"{model_id} is priced in the public catalog",
                                         "provider"))
            if pub is not None and "error" not in pub and pub.get("tools") is False:
                blockers.append(_blocker("public_catalog_no_tools", f"{model_id} reports no tool support", "provider"))
        elif target in NEEDS_KEY_FOR_CATALOG:
            blockers.append(_blocker("catalog_needs_key", "the provider's model list requires "
                                     f"{NEEDS_KEY_FOR_CATALOG[target]}; query it read-only as the worker account",
                                     "operator"))
        if (qualified or {}).get(f"opencode-native:{entry['model']}", {}).get("status") != "qualified":
            blockers.append(_blocker("qualification_missing", "no recorded qualification for this exact model "
                                     "(edit/test containment on a synthetic repository)", "operator"))
        if not (billing or {}).get(f"{entry['provider']}:{entry['model']}"):
            blockers.append(_blocker("billing_evidence_missing", "no verified_free billing evidence for the exact "
                                     "route; the guard refuses launch without it", "operator"))
        if provider_id:
            prov = next(p for p in providers["providers"] if p["provider_id"] == provider_id)
            blockers.append(_blocker("privacy_public_data_only", prov["privacy"]["note"], "policy", informational=True)
                            if isinstance(prov.get("privacy"), dict) else
                            _blocker("privacy_public_data_only", str(prov.get("privacy")), "policy", informational=True))
            for item in providers.get("verification", {}).get("unverified", []):
                key = {"google": "Gemini", "groq": "Groq", "openrouter": "OpenRouter"}[provider_id]
                if item.startswith(key) or key in item.split(" ")[0:3]:
                    blockers.append(_blocker("operator_verification_required", item, "operator"))
        pub_entry = (public or {}).get("models", {}).get(f"{source}:{model_id}") if source else None
        host_rows = row.get("hosts") or []
        host_reasons = {r for h in host_rows for r in h.get("reasons", ())}
        has_status_ev = bool(host_rows) and any("no_provider_status_evidence" not in h.get("reasons", ()) for h in host_rows)
        installed_state = ("unknown" if not has_status_ev else
                           False if "opencode_not_installed" in host_reasons else True)
        if not provider_id:
            authenticated_state = "not_required"
        elif not has_status_ev:
            authenticated_state = "unknown"
        elif any(r in host_reasons for r in ("provider_not_configured", "missing_credentials")):
            authenticated_state = False
        else:
            authenticated_state = True
        if source:
            if pub_entry is None or "error" in pub_entry:
                available_state = "unknown"
            elif not pub_entry.get("zero_price") or pub_entry.get("tools") is False:
                available_state = False
            elif not has_status_ev:
                available_state = "unknown"
            elif any(h.get("facts", {}).get("available_now") == "yes" for h in host_rows):
                available_state = True
            elif any(r in host_reasons for r in ("provider_not_enabled", "provider_not_configured",
                                                 "opencode_not_installed", "missing_credentials")):
                available_state = False
            else:
                available_state = "unknown"
        else:
            available_state = "unknown"
        exec_qualified = (qualified or {}).get(f"opencode-native:{entry['model']}", {}).get("status") == "qualified"
        billing_rec = (billing or {}).get(f"{entry['provider']}:{entry['model']}")
        billing_qualified = (
            bool(billing_rec)
            and (not isinstance(billing_rec, dict) or billing_rec.get("status") == "verified_free")
            and (not source or (isinstance(pub_entry, dict) and pub_entry.get("zero_price") is True))
        )
        out[target] = {"agent": agent, "model": entry["model"], "registered_now": state == "register",
                       "states": {"installed": installed_state, "authenticated": authenticated_state,
                                  "available": available_state, "execution_qualified": exec_qualified,
                                  "billing_qualified": billing_qualified},
                       "public_catalog": pub_entry if source else "requires_key",
                       "blockers": [b for b in blockers if not b.get("informational")],
                       "notes": [b for b in blockers if b.get("informational")]}
    return {"kind": "rootedops.free_worker_activation_report", "observed_at": now.replace(microsecond=0).isoformat(),
            "public_evidence_at": (public or {}).get("observed_at"), "targets": out}


def commands(target, account, *, repo="~/RootedOps"):
    """Exact operator commands, in order. Run each as the worker account; none is run by this tool."""
    agent, source, model_id, provider_id = TARGETS[target]
    ai = f"sudo -u {account} -H python3 {repo}/scripts/ai_free_providers.py"
    steps = []

    def step(cmd, purpose, *, secret=False, inference=0):
        steps.append({"command": cmd, "purpose": purpose, "credential_sensitive": secret,
                      "inference_requests": inference})

    step(f"{ai} status > ~/provider-status-{account}.json", "record the account's current provider state")
    if provider_id and provider_id != "opencode":
        envs = {"google": "gemini", "groq": "groq", "openrouter": "openrouter"}[provider_id]
        key = f"~/.config/opencode-secrets/{envs}-free.key"
        step(f"sudo -u {account} -H bash -c 'umask 077; mkdir -p ~/.config/opencode-secrets && read -rs -p \"{provider_id} key: \" K "
             f"&& printf %s \"$K\" > {key}; unset K; echo'", "store the key in the account's private key file (typed "
             "once by the operator; it never passes through RootedOps)", secret=True)
        step(f"{ai} set-key-reference --provider {provider_id} --key-file {key} --dry-run", "show the change")
        step(f"{ai} set-key-reference --provider {provider_id} --key-file {key}", "reference the key by file path",
             secret=True)
        step(f"{ai} apply --enable {provider_id} --only-verified-free --dry-run", "show the provider configuration")
        step(f"{ai} apply --enable {provider_id} --only-verified-free", "write it (backup is automatic)")
        if provider_id == "openrouter":
            step(f"sudo -u {account} -H bash -c 'cd {repo} && python3 scripts/ai_billing_guard.py openrouter-usage "
                 f"--live --key-file {key}' > ~/openrouter-usage-{account}.json",
                 "read-only credit balance, key usage and free-request limits (no inference, no purchase)")
        if provider_id in NEEDS_KEY_FOR_CATALOG.values() or target in NEEDS_KEY_FOR_CATALOG:
            step("read-only model list with the key (GET only): operator confirms the exact model id appears and the "
                 "project/org is on the free plan in the provider console", "free-tier entitlement check", secret=True)
    step(f"{ai} validate", "only zero-cost models, provider.use allowed only for this provider")
    step(f"{ai} status > ~/provider-status-{account}-after.json", "evidence for managed-agent registration")
    step(f"sudo -u {account} -H python3 {repo}/scripts/ai_claude_usage.py --help >/dev/null  # (Claude workers only)"
         if False else f"python3 {repo}/scripts/ai_free_worker_activation.py report --provider-status "
         f"~/provider-status-{account}-after.json", "re-run the blocker report with the new evidence")
    step(None, f"ONE supervised fresh-session canary: in the Omnigent UI pick {agent} on host {account}, with the exact "
         f"model {model_id!r} selected, send one fixed synthetic public one-line prompt, confirm the session reports that "
         "exact model and no other model ran; then record it in acceptance.json", inference=1)
    return {"target": target, "account": account, "agent": agent, "steps": steps,
            "stop_if": "a step reports a charge, a paid model, a different model, or an unexpected credential"}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("evidence", help="public catalog evidence (two unauthenticated GETs)")
    e.add_argument("--live", action="store_true", required=True)
    r = sub.add_parser("report")
    r.add_argument("--public", type=Path)
    r.add_argument("--inventory", type=Path, action="append", default=[])
    r.add_argument("--provider-status", type=Path, action="append", default=[])
    r.add_argument("--acceptance", type=Path)
    r.add_argument("--qualified", type=Path, help="JSON: HARNESS:MODEL -> {status}")
    r.add_argument("--billing", type=Path, help="JSON: PROVIDER:MODEL -> evidence")
    c = sub.add_parser("commands")
    c.add_argument("--target", choices=sorted(TARGETS), required=True)
    c.add_argument("--account", required=True, choices=("ai-rooted", "ai-edanks", "ai-dank"))
    args = ap.parse_args(argv)
    load = lambda p: json.loads(p.read_text()) if p else None  # noqa: E731
    if args.cmd == "evidence":
        print(json.dumps(public_evidence(), indent=2, sort_keys=True))
    elif args.cmd == "commands":
        print(json.dumps(commands(args.target, args.account), indent=2))
    else:
        docs = ROOT / "docs" / "ai"
        out = report(catalog=load(docs / "omnigent-agent-catalog.json"), policy=load(docs / "worker-routing-policy.json"),
                     providers=load(docs / "free-inference-providers.json"), public=load(args.public),
                     evidence={"inventories": [load(p) for p in args.inventory],
                               "provider_status": [load(p) for p in args.provider_status],
                               "acceptance": load(args.acceptance)},
                     qualified=load(args.qualified), billing=load(args.billing))
        print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
