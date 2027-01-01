#!/usr/bin/env python3
"""Deterministic, explainable native worker recommendation for Omnigent (dry run).

This module is the RootedOps backend for automatic worker selection (#216). It
does not dispatch, launch sessions, create workspaces or modify any service. It:

* binds runner-local ``ai_worker_inventory.py --self --routing`` snapshots to
  the runner's own Omnigent host identity (``observe``, run as the worker);
* validates those bound observations against the reviewed routing policy
  (``ingest``), associating each with host, native account, provider, quota
  domain, quota groups and model;
* ranks reviewed workers for a task and explains every acceptance and
  rejection (``recommend``), emitting the routing contract consumed by
  Omnigent session launch and #212 workspace provisioning;
* classifies structured native failure codes so that a context-limit failure
  never marks a subscription exhausted and vice versa (``classify-failure``).

Unknown allowance is never treated as unlimited; only an explicitly approved,
bounded, supervised probe may run where no allowance telemetry exists. Stale,
unattested, unqualified, unauthorized or unobserved resources are rejected with
machine-readable reasons. Sponsorship is retained as metadata only: sponsor-based
eligibility filtering is disabled and its preference weight is zero until the
sponsorship routing policy is accepted. Provider entitlement, repository
authorization, data-privacy and credential boundaries are enforced. Allowance estimates,
context windows, strength and speed ratings are provisional policy values until
empirically validated, and every recommendation says which ones it relied on.
"""

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
INVENTORY_SCRIPT = Path(__file__).resolve().parent / "ai_worker_inventory.py"
DEFAULT_POLICY = ROOT / "docs" / "ai" / "worker-routing-policy.json"

OBSERVATION_KIND = "rootedops.worker_observation"
RECOMMENDATION_KIND = "rootedops.worker_recommendation"
FAILURE_KIND = "rootedops.worker_failure"
SCHEMA_VERSION = 1

QUALIFICATION_LEVELS = ("none", "documented", "source_reviewed", "native_accepted")
COMPLEXITY_LEVELS = {"trivial": 1, "routine": 2, "complex": 3, "critical": 4}
URGENCY_LEVELS = ("low", "normal", "high")
SUPERVISION_MODES = ("supervised", "unattended")
COST_TIERS = ("local", "free", "subscription", "premium", "metered")
ALLOWANCE_MODELS = ("observed", "local", "undeclared")
DATA_CLASSIFICATIONS = ("public", "internal", "confidential")
REPOSITORY_ACCESS = ("read", "write")
WRITE_CAPABILITIES = frozenset({"workspace-write", "supervised-workspace-write", "shell", "test"})
# Provenance is established by the channel the operator used to obtain the
# observation, never by fields inside it: host IDs and probe digests in a
# binding are self-reported consistency claims.
PROVENANCE_LEVELS = ("self_reported", "operator_attested_transport")
UNKEYED_SCHEME = "sha256-unkeyed"
SCHEME = re.compile(r"sha256-unkeyed|hmac-sha256:[0-9a-f]{16}")
# Policy values that are estimates until measured. A worker may cite evidence
# for a field in "validated"; anything else is reported as provisional.
CALIBRATED_FIELDS = ("context_window", "strength", "speed", "estimated_fraction_per_hour",
                     "max_session_minutes")
IDENTITY_KEYS = frozenset({"email", "organization", "orgname", "orgid", "org_id", "accountid",
                           "account_id", "chatgptaccountid", "userid", "user_id", "login",
                           "token", "access_token", "refresh_token", "id_token", "api_key"})
EMAIL_VALUE = re.compile(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}")
HEX64 = re.compile(r"[0-9a-f]{64}")
HOST_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
HOST_ID = re.compile(r"[0-9a-f]{32}")

# Structured native failure codes only. Free-form text is never parsed, so
# private diagnostics and prompts cannot influence routing state.
FAILURE_CODES = {
    # Subscription / allowance exhaustion: pool unavailable until a fresh probe.
    "usage_limit_reached": "quota_exhausted",
    "rate_limit_reached": "quota_exhausted",
    "spend_control_reached": "quota_exhausted",
    "quota_exhausted": "quota_exhausted",
    "insufficient_quota": "quota_exhausted",
    "budget_exhausted": "quota_exhausted",  # Omnigent runner/launch_failure.py
    "billing_error": "quota_exhausted",
    "rate_limit": "quota_exhausted",  # Claude Code StopFailure matcher
    # Transient throttling: short cooldown, allowance not inferred.
    "http_429": "rate_limited",
    "rate_limit_exceeded": "rate_limited",
    "overloaded": "rate_limited",
    # Upstream outage: neither allowance nor context is inferred.
    "transient_upstream_error": "transient",
    # Context-size rejection: task/model mismatch, allowance untouched.
    "context_limit_exceeded": "context_limit",
    "context_length_exceeded": "context_limit",
    "request_too_large": "context_limit",
    "prompt_too_long": "context_limit",
    "output_limit_exceeded": "output_limit",
    "max_output_tokens": "output_limit",
    # Identity problems: never rotate to another account.
    "authentication_failed": "auth_failed",
    "unauthenticated": "auth_failed",
}
RATE_LIMIT_COOLDOWN_SECONDS = 300
MAX_STATED_COOLDOWN_SECONDS = 7 * 86400
CAPACITY_FRESH_SECONDS = 120


class RoutingError(ValueError):
    """A policy, observation or request contract violation."""


# ---------------------------------------------------------------- utilities

def utc_now():
    return dt.datetime.now(dt.timezone.utc)


def parse_time(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(dt.timezone.utc)


def iso(value):
    return value.astimezone(dt.timezone.utc).isoformat() if value else None


def canonical_digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def reason(code, detail, **facts):
    item = {"code": code, "detail": detail}
    if facts:
        item["facts"] = facts
    return item


def load_inventory():
    """Reuse the reviewed probe module (profiles and quota semantics)."""
    spec = importlib.util.spec_from_file_location("ai_worker_inventory", INVENTORY_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CATALOG_KEYS = frozenset({"model_ids"})  # provider catalog data, may contain '@'
FAILED_PROBE_STATUSES = ("probe_failed", "worker_probe_failed", "identity_mismatch", "auth_unverified")


def contains_identity(obj):
    """Refuse identity keys (any case) and email-shaped values outside catalogs."""
    if isinstance(obj, dict):
        return any(str(k).casefold() in IDENTITY_KEYS
                   or (k not in CATALOG_KEYS and contains_identity(v)) for k, v in obj.items())
    if isinstance(obj, list):
        return any(contains_identity(v) for v in obj)
    return isinstance(obj, str) and bool(EMAIL_VALUE.search(obj))


def fraction(value):
    """A remaining fraction usable for decisions: finite, 0..1, not bool."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or not 0 <= value <= 1:
        return None
    return float(value)


# ------------------------------------------------------------------- policy

def is_fraction(value, *, upper_open=False):
    number = fraction(value)
    return number is not None and not (upper_open and number >= 1)


def validate_scoring(scoring):
    if not isinstance(scoring, dict):
        raise RoutingError("policy requires scoring weights")
    costs = scoring.get("cost_preference")
    if not isinstance(costs, dict) or set(costs) != set(COST_TIERS) \
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in costs.values()):
        raise RoutingError("scoring.cost_preference must weight every cost tier")
    affinity = scoring.get("sponsor_affinity")
    tiers = sorted({costs[t] for t in COST_TIERS if t != "metered"})
    gaps = [b - a for a, b in zip(tiers, tiers[1:]) if b > a]
    if not isinstance(affinity, (int, float)) or isinstance(affinity, bool) or affinity < 0 \
            or (gaps and affinity >= min(gaps)):
        # Affinity may break ties among authorized workers, never outrank a cheaper tier.
        raise RoutingError("scoring.sponsor_affinity must be non-negative and below the smallest "
                           "cost-tier preference gap")
    floor = scoring.get("minimum_remaining_floor")
    if not is_fraction(floor, upper_open=True):
        raise RoutingError("scoring.minimum_remaining_floor must be a fraction below 1")
    reserve = scoring.get("premium_reserve_fraction")
    if not is_fraction(reserve, upper_open=True) or reserve < floor:
        raise RoutingError("scoring.premium_reserve_fraction must be a fraction in [floor, 1)")
    if scoring.get("premium_reserve_exempt_complexity", "complex") not in COMPLEXITY_LEVELS:
        raise RoutingError("scoring.premium_reserve_exempt_complexity must be a complexity level")
    rates = scoring.get("default_fraction_per_hour")
    if not isinstance(rates, dict) or not all(is_fraction(rates.get(t)) for t in COST_TIERS):
        raise RoutingError("scoring.default_fraction_per_hour must give a fraction for every tier")


def validate_bounded_probe(worker):
    probe = worker.get("bounded_probe")
    if probe is None:
        return
    wid = worker["worker_id"]
    if worker["allowance"] != "undeclared" or worker["cost_tier"] == "metered":
        raise RoutingError(f"worker {wid}: bounded probes apply only where no allowance telemetry exists")
    if not isinstance(probe, dict) or not isinstance(probe.get("approval"), str) or not probe["approval"].strip():
        raise RoutingError(f"worker {wid}: a bounded probe requires a recorded operator approval")
    minutes, tokens = probe.get("max_minutes"), probe.get("max_context_tokens")
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= 60:
        raise RoutingError(f"worker {wid}: bounded probe max_minutes must be 1-60")
    if not isinstance(tokens, int) or isinstance(tokens, bool) or not 1 <= tokens <= worker["context_window"]:
        raise RoutingError(f"worker {wid}: bounded probe max_context_tokens must fit the context window")
    if probe.get("max_per_batch", 1) != 1:
        raise RoutingError(f"worker {wid}: at most one bounded probe per evaluation batch")


def validate_policy(policy):
    """Fail closed on a malformed reviewed policy; return it unchanged."""
    if not isinstance(policy, dict) or policy.get("schema_version") != SCHEMA_VERSION:
        raise RoutingError("policy schema_version must be 1")
    validate_scoring(policy.get("scoring"))
    if policy.get("required_observation_provenance", PROVENANCE_LEVELS[-1]) not in PROVENANCE_LEVELS:
        raise RoutingError("required_observation_provenance must be a provenance level")
    schemes = policy.get("accepted_quota_domain_schemes", [UNKEYED_SCHEME])
    if not isinstance(schemes, list) or not schemes \
            or not all(isinstance(x, str) and SCHEME.fullmatch(x) for x in schemes):
        raise RoutingError("accepted_quota_domain_schemes must list sha256-unkeyed or hmac-sha256:<key id>")
    hosts = policy.get("hosts")
    workers = policy.get("workers")
    sponsors = policy.get("sponsors")
    if not isinstance(hosts, list) or not isinstance(workers, list) or not isinstance(sponsors, dict):
        raise RoutingError("policy requires hosts, workers and sponsors")
    if policy.get("required_qualification", "native_accepted") not in QUALIFICATION_LEVELS:
        raise RoutingError("required_qualification must be a qualification level")
    for digest in policy.get("accepted_probe_sha256", []):
        if not isinstance(digest, str) or not HEX64.fullmatch(digest):
            raise RoutingError("accepted_probe_sha256 entries must be lowercase SHA-256")
    names = set()
    for host in hosts:
        name = host.get("host_name")
        if not isinstance(name, str) or not HOST_NAME.fullmatch(name) or name in names:
            raise RoutingError(f"invalid or duplicate host_name: {name!r}")
        names.add(name)
        if host.get("sponsor") is not None and host["sponsor"] not in sponsors:
            raise RoutingError(f"host {name} names an unknown sponsor")
        if host.get("omnigent_host_id") is not None and not HOST_ID.fullmatch(str(host["omnigent_host_id"])):
            raise RoutingError(f"host {name} has a malformed pinned omnigent_host_id")
        if not isinstance(host.get("linux_account"), str) or not host["linux_account"]:
            raise RoutingError(f"host {name} requires its dedicated linux_account")
        repos = host.get("authorized_repositories", {})
        if not isinstance(repos, dict) or not all(isinstance(k, str) and k and v in REPOSITORY_ACCESS
                                                  for k, v in repos.items()):
            raise RoutingError(f"host {name} authorized_repositories must map repository to read or write")
    sponsorship = policy.get("sponsorship_routing", {"status": "deferred", "eligibility_filter": False})
    if not isinstance(sponsorship, dict) or sponsorship.get("eligibility_filter") is not False:
        # Operator decision (#188, #195, #212, #216): sponsorship is metadata until accepted.
        raise RoutingError("sponsor-based eligibility filtering is deferred; eligibility_filter must be false")
    for key, profile in sponsors.items():
        if not isinstance(profile, dict) or not all(
                isinstance(profile.get(f, []), list) for f in ("beneficiaries", "primary_beneficiaries")):
            raise RoutingError(f"sponsor {key} beneficiary metadata must be lists")
    shared = validate_shared_resources(policy.get("shared_resources", []))
    ids = set()
    for worker in workers:
        wid = worker.get("worker_id")
        if not isinstance(wid, str) or not wid or wid in ids:
            raise RoutingError(f"invalid or duplicate worker_id: {wid!r}")
        ids.add(wid)
        active = worker.get("status", "active") == "active"
        if worker.get("host_name") is None and active:
            raise RoutingError(f"active worker {wid} must be assigned to a host")
        if worker.get("host_name") is not None and worker["host_name"] not in names:
            raise RoutingError(f"worker {wid} names an unknown host")
        host = next((h for h in hosts if h["host_name"] == worker.get("host_name")), None)
        if worker.get("organization_restricted", True) and host is not None and host.get("sponsor") is None:
            raise RoutingError(f"restricted worker {wid} requires a sponsored host")
        if not isinstance(worker.get("harness"), str) or not worker["harness"].endswith("-native"):
            raise RoutingError(f"worker {wid} must name an Omnigent native harness id")
        if worker.get("cost_tier") not in COST_TIERS:
            raise RoutingError(f"worker {wid} has an invalid cost_tier")
        if worker.get("allowance") not in ALLOWANCE_MODELS:
            raise RoutingError(f"worker {wid} has an invalid allowance model")
        if worker["allowance"] == "observed" and not worker.get("quota_groups"):
            raise RoutingError(f"observed worker {wid} must name its quota_groups")
        for cap, level in worker.get("capabilities", {}).items():
            if level not in QUALIFICATION_LEVELS:
                raise RoutingError(f"worker {wid} capability {cap} has invalid qualification")
        if not isinstance(worker.get("strength"), int) or not 1 <= worker["strength"] <= 4:
            raise RoutingError(f"worker {wid} strength must be 1-4")
        if not isinstance(worker.get("context_window"), int) or worker["context_window"] < 1:
            raise RoutingError(f"worker {wid} context_window must be positive")
        if "quota_pool_from" in worker:
            raise RoutingError(f"worker {wid}: shared pools are derived from observed quota domains")
        if worker.get("max_data_classification", "internal") not in DATA_CLASSIFICATIONS:
            raise RoutingError(f"worker {wid} max_data_classification is invalid")
        validated = worker.get("validated", {})
        if not isinstance(validated, dict) or not all(k in CALIBRATED_FIELDS and isinstance(v, str) and v.strip()
                                                      for k, v in validated.items()):
            raise RoutingError(f"worker {wid} validated must cite evidence for calibrated fields")
        rate = worker.get("estimated_fraction_per_hour")
        if rate is not None and not is_fraction(rate):
            raise RoutingError(f"worker {wid} estimated_fraction_per_hour must be a fraction")
        reserve = worker.get("premium_reserve_fraction")
        if reserve is not None and (not is_fraction(reserve, upper_open=True)
                                    or reserve < policy["scoring"]["minimum_remaining_floor"]):
            raise RoutingError(f"worker {wid} premium_reserve_fraction must be a fraction in [floor, 1)")
        entitled = worker.get("entitled_beneficiaries")
        if entitled is not None and (not isinstance(entitled, list) or not entitled
                                     or not all(isinstance(b, str) and b for b in entitled)):
            raise RoutingError(f"worker {wid} entitled_beneficiaries must be a nonempty list when present")
        validate_bounded_probe(worker)
        if "shared_resource" in worker:
            if worker["shared_resource"] not in shared:
                raise RoutingError(f"worker {wid} names an unknown shared_resource")
            if worker["allowance"] != "local":
                raise RoutingError(f"worker {wid}: a shared local resource needs allowance 'local'")
        if host is not None and host.get("omnigent_host_id") is not None \
                and not HOST_ID.fullmatch(str(host["omnigent_host_id"])):
            raise RoutingError(f"host {host['host_name']} has a malformed pinned omnigent_host_id")
    return policy


RESOURCE_QUALIFICATIONS = ("passed", "failed", "pending")


def validate_shared_resources(resources):
    """One physical inference resource used by workers on several accounts (e.g. the Dell)."""
    if not isinstance(resources, list):
        raise RoutingError("shared_resources must be a list")
    out = {}
    for res in resources:
        rid = res.get("resource_id") if isinstance(res, dict) else None
        if not isinstance(rid, str) or not HOST_NAME.fullmatch(rid) or rid in out:
            raise RoutingError(f"invalid or duplicate shared resource_id: {rid!r}")
        limit = res.get("max_concurrent_sessions")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise RoutingError(f"shared resource {rid} max_concurrent_sessions must be a positive integer")
        quals = res.get("qualifications", {})
        if not isinstance(quals, dict) or not all(v in RESOURCE_QUALIFICATIONS for v in quals.values()):
            raise RoutingError(f"shared resource {rid} qualifications must be passed, failed or pending")
        out[rid] = res
    return out


def shared_resource(worker, policy):
    rid = worker.get("shared_resource")
    return next((r for r in policy.get("shared_resources", []) if r["resource_id"] == rid), None) if rid else None


def load_policy(path=None, hosts_override=None):
    policy = json.loads(Path(path or DEFAULT_POLICY).read_text())
    if hosts_override:
        # Installation-specific Omnigent host IDs stay in a private file.
        pins = json.loads(Path(hosts_override).read_text())
        for host in policy.get("hosts", []):
            if host.get("host_name") in pins:
                pin = pins[host["host_name"]]
                if not isinstance(pin, str) or not HOST_ID.fullmatch(pin):
                    raise RoutingError(f"pinned host_id for {host['host_name']} is malformed")
                host["omnigent_host_id"] = pin
    return validate_policy(policy)


def host_index(policy):
    return {h["host_name"]: h for h in policy["hosts"]}


# --------------------------------------------------------- runner-side observe

def read_omnigent_host_identity(data_dir=None):
    """Read the runner's own non-secret Omnigent host identity (config.yaml)."""
    base = Path(data_dir or os.environ.get("OMNIGENT_DATA_DIR") or Path.home() / ".omnigent")
    path = base / "config.yaml"
    if path.is_symlink():
        raise RoutingError("refusing symlinked Omnigent host configuration")
    text = path.read_text()
    try:
        import yaml  # Present in the Omnigent runtime; optional elsewhere.
        host = (yaml.safe_load(text) or {}).get("host") or {}
    except ImportError:
        host, inside = {}, False
        for line in text.splitlines():
            if re.fullmatch(r"host:\s*", line):
                inside = True
            elif inside and (m := re.fullmatch(r"  (host_id|name):\s*['\"]?([^'\"\s]+)['\"]?\s*", line)):
                host[m.group(1)] = m.group(2)
            elif line and not line[0].isspace():
                inside = False
    host_id, name = host.get("host_id"), host.get("name")
    if not isinstance(host_id, str) or not HOST_ID.fullmatch(host_id):
        raise RoutingError("Omnigent host_id missing or malformed")
    if not isinstance(name, str) or not HOST_NAME.fullmatch(name):
        raise RoutingError("Omnigent host name missing or malformed")
    return {"omnigent_host_id": host_id, "omnigent_host_name": name}


def bind_observation(snapshot, identity, account, probe_sha256, collected_at=None):
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": OBSERVATION_KIND,
        "binding": dict(identity, linux_account=account, probe_sha256=probe_sha256,
                        collected_by="runner-self", collected_at=iso(collected_at or utc_now())),
        "snapshot": snapshot,
    }


def observe(data_dir=None):
    """Run the reviewed probe as the current worker and bind it. No sudo."""
    account = pwd.getpwuid(os.geteuid()).pw_name
    inventory = load_inventory()
    if account not in inventory.PROFILES:
        raise RoutingError("observe requires a configured dedicated worker identity")
    identity = read_omnigent_host_identity(data_dir)
    probe_sha256 = hashlib.sha256(INVENTORY_SCRIPT.read_bytes()).hexdigest()
    snapshot = inventory.routing_snapshot(inventory.local(account))
    return bind_observation(snapshot, identity, account, probe_sha256)


# ------------------------------------------------------------------ ingest

def ingest(envelopes, policy, *, now=None, profiles=None, transport=None):
    """Validate bound observations; return accepted resources and rejections.

    The binding must name a policy host whose dedicated Linux account matches
    every resource, a pinned Omnigent host ID when one is configured, and an
    accepted probe revision. Identity fields are refused outright. These are
    consistency checks on self-reported fields, not authentication.

    ``transport`` (parallel to ``envelopes``) records how the operator obtained
    each observation: ``{"method": "operator_attested_transport",
    "linux_account": ...}`` when the operator retrieved it over its own
    authenticated channel to that account, otherwise None (self-reported).
    """
    now = now or utc_now()
    profiles = profiles if profiles is not None else load_inventory().PROFILES
    hosts = host_index(policy)
    accepted_probes = set(policy.get("accepted_probe_sha256", []))
    accepted_schemes = set(policy.get("accepted_quota_domain_schemes", [UNKEYED_SCHEME]))
    skew = dt.timedelta(seconds=policy.get("max_clock_skew_seconds", 120))
    resources, rejected, warnings, ranks = {}, [], [], {}
    transport = list(transport or [])
    for index, envelope in enumerate(envelopes):
        label = f"observation[{index}]"
        problems = []
        binding = envelope.get("binding") if isinstance(envelope, dict) else None
        snapshot = envelope.get("snapshot") if isinstance(envelope, dict) else None
        channel = transport[index] if index < len(transport) else None
        provenance = "self_reported"
        if channel is not None:
            if not isinstance(channel, dict) or channel.get("method") != "operator_attested_transport":
                problems.append(reason("transport_invalid", "unrecognized observation transport attestation"))
            elif not isinstance(binding, dict) or channel.get("linux_account") != binding.get("linux_account"):
                problems.append(reason("transport_binding_mismatch",
                                       "the operator retrieved this observation from a different account"))
            else:
                provenance = "operator_attested_transport"
        if not isinstance(envelope, dict) or envelope.get("kind") != OBSERVATION_KIND \
                or envelope.get("schema_version") != SCHEMA_VERSION:
            problems.append(reason("observation_schema", "not a version 1 bound worker observation"))
        elif not isinstance(binding, dict) or not isinstance(snapshot, dict):
            problems.append(reason("observation_schema", "binding and snapshot are required"))
        else:
            name = binding.get("omnigent_host_name")
            host = hosts.get(name)
            if host is None:
                problems.append(reason("host_unknown", "Omnigent host is not in the reviewed policy", host=name))
            else:
                label = f"{name}"
                if binding.get("linux_account") != host["linux_account"]:
                    problems.append(reason("account_binding_mismatch",
                                           "observation account does not match the host's dedicated account"))
                pinned = host.get("omnigent_host_id")
                if not isinstance(binding.get("omnigent_host_id"), str) \
                        or not HOST_ID.fullmatch(binding["omnigent_host_id"]):
                    problems.append(reason("host_identity_malformed", "Omnigent host_id missing or malformed"))
                elif pinned and binding["omnigent_host_id"] != pinned:
                    problems.append(reason("host_identity_mismatch",
                                           "Omnigent host_id differs from the pinned identity"))
                elif not pinned:
                    warnings.append(reason("host_id_unpinned",
                                           "host identity accepted by name only; pin it privately", host=name))
            if binding.get("probe_sha256") not in accepted_probes:
                problems.append(reason("probe_revision_unaccepted",
                                       "probe source revision is not in the reviewed accept list"))
            if snapshot.get("schema_version") != 1 or not isinstance(snapshot.get("resources"), list):
                problems.append(reason("snapshot_schema", "inventory routing snapshot must be schema version 1"))
            if contains_identity(snapshot) or contains_identity(binding):
                problems.append(reason("identity_disclosed",
                                       "routing snapshots must omit email, organization and account IDs"))
            collected = parse_time(binding.get("collected_at"))
            if collected is None or collected - now > skew:
                problems.append(reason("observation_time_invalid", "collection time missing or in the future"))
        if not problems:
            account = binding["linux_account"]
            for row in snapshot["resources"]:
                row_problems = []
                provider = row.get("provider") if isinstance(row, dict) else None
                if not isinstance(row, dict) or row.get("linux_account") != account:
                    row_problems.append(reason("resource_account_mismatch",
                                               "resource account differs from the bound account"))
                elif provider not in profiles.get(account, ()):
                    row_problems.append(reason("provider_not_profiled",
                                               "provider is not profiled for this account", provider=provider))
                elif not isinstance(row.get("quota_groups"), list) or not (
                        row.get("model_ids") is None or isinstance(row["model_ids"], list)):
                    row_problems.append(reason("snapshot_schema", "quota_groups must be a list and "
                                                                  "model_ids a list or null"))
                elif row.get("quota_domain") is not None and not (
                        isinstance(row["quota_domain"], str) and HEX64.fullmatch(row["quota_domain"])):
                    row_problems.append(reason("quota_domain_malformed", "quota domain must be an opaque SHA-256"))
                elif row.get("quota_domain") is not None \
                        and (row.get("quota_domain_scheme") or UNKEYED_SCHEME) not in accepted_schemes:
                    row_problems.append(reason("quota_domain_scheme_unaccepted",
                                               "quota domain identifier scheme or key is not accepted by policy",
                                               scheme=row.get("quota_domain_scheme")))
                observed = parse_time(row.get("observed_at")) if isinstance(row, dict) else None
                if not row_problems and (observed is None or observed - now > skew):
                    row_problems.append(reason("observation_time_invalid",
                                               "resource observation time missing or in the future"))
                if row_problems:
                    rejected.append({"source": label, "provider": provider, "reasons": row_problems})
                    continue
                key = (binding["omnigent_host_name"], provider)
                # Attested readings outrank self-reported ones; then newest; on equal
                # timestamps the more restrictive reading wins, then a stable digest.
                rank = (PROVENANCE_LEVELS.index(provenance), observed, -observed_minimum(row),
                        canonical_digest(row))
                if key not in ranks or ranks[key] < rank:
                    ranks[key] = rank
                    resources[key] = dict(row, omnigent_host_name=binding["omnigent_host_name"],
                                          omnigent_host_id=binding["omnigent_host_id"],
                                          probe_sha256=binding["probe_sha256"], provenance=provenance,
                                          quota_domain_scheme=row.get("quota_domain_scheme") or UNKEYED_SCHEME)
        else:
            rejected.append({"source": label, "reasons": problems})
    return {"resources": resources, "rejected": rejected, "warnings": warnings}


# ------------------------------------------------------------------ failures

def classify_failure(event, *, now=None):
    """Map a structured native failure code to a routing event, never text."""
    now = now or utc_now()
    code = event.get("code") if isinstance(event, dict) else None
    category = FAILURE_CODES.get(code, "unclassified")
    result = {"schema_version": SCHEMA_VERSION, "kind": FAILURE_KIND,
              "worker_id": event.get("worker_id") if isinstance(event, dict) else None,
              "code": code if code in FAILURE_CODES else None, "category": category,
              "occurred_at": iso(parse_time(event.get("occurred_at")) or now) if isinstance(event, dict) else iso(now)}
    if category == "quota_exhausted":
        # Exhausted until a fresh probe shows allowance; a reset hint is not proof.
        result["allowance_effect"] = "exhausted_until_fresh_probe"
        result["retry_not_before"] = iso(parse_time(event.get("reset_at")))
    elif category == "rate_limited":
        result["allowance_effect"] = "cooldown"
        occurred_at = parse_time(result["occurred_at"])
        until = occurred_at + dt.timedelta(seconds=RATE_LIMIT_COOLDOWN_SECONDS)
        # A provider's own retry or reset time may only lengthen the cooldown, within a bound.
        after = event.get("retry_after_seconds")
        stated = [parse_time(event.get("reset_at"))]
        if isinstance(after, int) and not isinstance(after, bool) and 0 < after <= MAX_STATED_COOLDOWN_SECONDS:
            stated.append(occurred_at + dt.timedelta(seconds=after))
        limit = occurred_at + dt.timedelta(seconds=MAX_STATED_COOLDOWN_SECONDS)
        result["retry_not_before"] = iso(max([until] + [min(t, limit) for t in stated if t]))
    elif category in ("context_limit", "output_limit"):
        tokens = event.get("context_tokens")
        result["allowance_effect"] = "none"
        valid = isinstance(tokens, int) and not isinstance(tokens, bool) and tokens > 0
        result["context_tokens"] = tokens if valid else None
    elif category == "auth_failed":
        result["allowance_effect"] = "none"
    else:
        result["allowance_effect"] = "none"
    return result


# ----------------------------------------------------------- recommendation

def validate_request(request):
    if not isinstance(request, dict):
        raise RoutingError("request must be an object")
    task = dict(request)
    task.setdefault("capabilities", ["text"])
    task.setdefault("complexity", "routine")
    task.setdefault("urgency", "normal")
    task.setdefault("supervision", "supervised")
    task.setdefault("expected_minutes", 30)
    task.setdefault("context_tokens", 16384)
    task.setdefault("data_classification", "internal")
    task.setdefault("allow_bounded_probe", False)
    if not isinstance(task.get("task_id"), str) or not task["task_id"].strip():
        raise RoutingError("request.task_id is required")
    if task["complexity"] not in COMPLEXITY_LEVELS:
        raise RoutingError("request.complexity must be one of " + ", ".join(COMPLEXITY_LEVELS))
    if task["urgency"] not in URGENCY_LEVELS:
        raise RoutingError("request.urgency must be one of " + ", ".join(URGENCY_LEVELS))
    if task["supervision"] not in SUPERVISION_MODES:
        raise RoutingError("request.supervision must be supervised or unattended")
    if task["data_classification"] not in DATA_CLASSIFICATIONS:
        raise RoutingError("request.data_classification must be one of " + ", ".join(DATA_CLASSIFICATIONS))
    if not isinstance(task["allow_bounded_probe"], bool):
        raise RoutingError("request.allow_bounded_probe must be true or false")
    for key in ("expected_minutes", "context_tokens"):
        if not isinstance(task[key], int) or isinstance(task[key], bool) or task[key] < 1:
            raise RoutingError(f"request.{key} must be a positive integer")
    if not isinstance(task["capabilities"], list) or not task["capabilities"] \
            or not all(isinstance(c, str) and c for c in task["capabilities"]):
        raise RoutingError("request.capabilities must be a nonempty list of names")
    if task.get("preferred_sponsor") is not None and not isinstance(task["preferred_sponsor"], str):
        raise RoutingError("request.preferred_sponsor must be a sponsor name")
    if task.get("repository") is not None and (not isinstance(task["repository"], str)
                                               or not task["repository"].strip()):
        raise RoutingError("request.repository must be a repository name")
    if not isinstance(task.get("beneficiary"), str) or not task["beneficiary"].strip():
        task["beneficiary"] = "unknown"
    task["beneficiary"] = task["beneficiary"].strip().lower()
    return task


def preferred_sponsor(task, policy):
    """Sponsor the task is associated with (metadata; never an eligibility filter)."""
    explicit = task.get("preferred_sponsor")
    if isinstance(explicit, str) and explicit in policy["sponsors"]:
        return explicit
    for key in sorted(policy["sponsors"]):
        if task["beneficiary"] in policy["sponsors"][key].get("primary_beneficiaries", []):
            return key
    return None


def requires_write(task):
    return any(c in WRITE_CAPABILITIES for c in task["capabilities"])


def pool_key(provider, domain, group):
    return f"{provider}:{domain}:{group}"


def provenance_met(row, policy):
    required = policy.get("required_observation_provenance", PROVENANCE_LEVELS[-1])
    return PROVENANCE_LEVELS.index(row.get("provenance", "self_reported")) >= PROVENANCE_LEVELS.index(required)


def trustworthy(row, policy):
    return row.get("authenticated") is True and row.get("status") not in FAILED_PROBE_STATUSES \
        and provenance_met(row, policy)


def governing_resource(state, provider, domain, policy):
    """Newest trustworthy observation of a quota domain across all hosts.

    Unauthenticated, failed or insufficiently attested probes never govern a
    pool. On equal timestamps the more restrictive reading wins (unknown
    windows count as exhausted).
    """
    rows = [r for r in state["resources"].values()
            if r["provider"] == provider and r.get("quota_domain") == domain and trustworthy(r, policy)]
    return max(rows, key=lambda r: (parse_time(r["observed_at"]), -observed_minimum(r),
                                    canonical_digest(r))) if rows else None


def domain_schemes(state, provider):
    return sorted({r.get("quota_domain_scheme", UNKEYED_SCHEME) for r in state["resources"].values()
                   if r["provider"] == provider and r.get("quota_domain")})


def observed_minimum(row):
    """Most restrictive window value; malformed or unknown windows count as 0."""
    groups = row.get("quota_groups")
    if not isinstance(groups, list) or not groups:
        return 0.0
    values = []
    for g in groups:
        windows = g.get("windows") if isinstance(g, dict) else None
        if not isinstance(windows, list) or not windows:
            return 0.0
        for w in windows:
            value = fraction(w.get("remaining_fraction")) if isinstance(w, dict) else None
            if value is None:
                return 0.0
            values.append(value)
    return min(values)


def premium_reserve(worker, policy, override):
    """Configured premium reserve: runtime override, then worker, then policy."""
    if override is not None:
        return override, "runtime_override"
    if worker.get("premium_reserve_fraction") is not None:
        return worker["premium_reserve_fraction"], "worker_policy"
    return policy["scoring"]["premium_reserve_fraction"], "policy"


def bounded_probe_allowed(worker, task, ledger):
    """Explicitly approved, bounded, supervised probe where telemetry is absent."""
    probe = worker.get("bounded_probe")
    if probe is None:
        return None, "no operator-approved bounded probe for this worker"
    if not task["allow_bounded_probe"]:
        return None, "the request did not opt in to a bounded probe"
    if task["supervision"] != "supervised":
        return None, "bounded probes run only under supervision"
    if task["expected_minutes"] > probe["max_minutes"] or task["context_tokens"] > probe["max_context_tokens"]:
        return None, "the task exceeds the approved probe bounds"
    if ledger.get("probe:" + worker["worker_id"]):
        return None, "a bounded probe of this worker is already planned in this batch"
    return {"approval": probe["approval"], "max_minutes": probe["max_minutes"],
            "max_context_tokens": probe["max_context_tokens"]}, None


def evaluate_allowance(worker, probe, task, policy, state, ledger, failures, reserve_override=None):
    """Return (allowance facts, rejection reasons) for one worker.

    The pool is identified by the execution host's own observation (provider,
    quota domain, group); the newest reading of that pool from any host
    governs, so one allowance observed from several hosts is counted once.
    """
    problems = []
    tier = worker["cost_tier"]
    weights = policy["scoring"]
    if worker["allowance"] == "local":
        # Local capacity is declared, not unlimited; health is checked by the caller.
        res = shared_resource(worker, policy)
        if res is None:
            return {"model": "local", "remaining_after": 1.0, "pools": []}, problems
        # One session slot of the shared resource; reservations from every
        # account using it are counted against the same pool.
        pool = "shared:" + res["resource_id"]
        share = round(1 / res["max_concurrent_sessions"], 4)
        held = ledger.get(pool, 0)
        if held + share > 1 + 1e-9:
            problems.append(reason("shared_resource_busy", "every session slot of the shared resource is "
                                   "reserved", resource_id=res["resource_id"], reserved=held))
        return {"model": "local", "remaining_after": round(max(0.0, 1 - held - share), 4), "pools": [pool],
                "estimated_consumption": share}, problems
    if worker["allowance"] == "undeclared":
        bounded, why = bounded_probe_allowed(worker, task, ledger)
        if bounded is not None:
            # Allowance stays unknown; only the approved bounds limit the run.
            return {"model": "undeclared", "remaining": "unknown", "pools": [], "bounded_probe": bounded}, problems
        problems.append(reason("allowance_unknown",
                               "no supported allowance interface; unknown allowance is not unlimited",
                               bounded_probe=why))
        return {"model": "undeclared", "remaining": "unknown", "pools": []}, problems
    if probe is None:
        problems.append(reason("allowance_unknown", "no accepted observation of this quota pool"))
        return {"model": "observed", "pools": []}, problems
    domain = probe.get("quota_domain")
    if not domain:
        problems.append(reason("allowance_unknown", "observation carries no quota domain"))
        return {"model": "observed", "pools": []}, problems
    schemes = domain_schemes(state, probe["provider"])
    if len(schemes) > 1:
        # Identifiers under different schemes cannot be correlated, so a shared
        # pool could be counted twice. Fail closed until every host migrates.
        problems.append(reason("quota_domain_scheme_mixed",
                               "observations of this provider use different quota-domain schemes; "
                               "shared pools cannot be correlated until every host is re-probed",
                               schemes=schemes))
        return {"model": "observed", "pools": []}, problems
    resource = governing_resource(state, probe["provider"], domain, policy)
    if resource is None:
        problems.append(reason("allowance_unknown",
                               "no authenticated, successful, sufficiently attested observation of this pool"))
        return {"model": "observed", "pools": []}, problems
    state_value = resource.get("quota_state")
    if state_value == "blocked":
        problems.append(reason("allowance_blocked", "provider reports ordinary usage blocked"))
    elif state_value == "exhausted":
        problems.append(reason("allowance_exhausted", "provider reports the allowance exhausted"))
    elif state_value != "available":
        problems.append(reason("allowance_unknown", "provider does not report usable allowance",
                               quota_state=state_value))
    groups = {}
    for g in resource.get("quota_groups") or []:
        if isinstance(g, dict) and isinstance(g.get("id") or g.get("name"), str):
            groups[g.get("id") or g.get("name")] = g
    per_pool, resets = {}, []
    for name in worker["quota_groups"]:
        key = pool_key(probe["provider"], domain, name)
        group = groups.get(name)
        if group is None:
            problems.append(reason("quota_group_unobserved",
                                   "the model's quota group is absent from the observation", group=name))
            continue
        windows = group.get("windows")
        if not isinstance(windows, list) or not windows or not all(isinstance(w, dict) for w in windows):
            problems.append(reason("allowance_unknown", "quota group has no well-formed windows", group=name))
            continue
        if group.get("state") == "blocked":
            problems.append(reason("allowance_blocked", "quota group reports a limit reached", group=name))
        values = [fraction(w.get("remaining_fraction")) for w in windows]
        if any(v == 0 for v in values):
            problems.append(reason("allowance_exhausted", "a quota window is exhausted", group=name))
        elif any(v is None for v in values):
            problems.append(reason("allowance_unknown",
                                   "a quota window lacks a valid remaining fraction", group=name))
        else:
            per_pool[key] = min(values)
        resets += [w["reset_at"] for w in windows if isinstance(w.get("reset_at"), str)]
    pools = [pool_key(probe["provider"], domain, name) for name in worker["quota_groups"]]
    for key in pools:
        if key in failures:
            event = failures[key]
            problems.append(reason("allowance_exhausted" if event["category"] == "quota_exhausted"
                                   else "cooldown_active",
                                   "a native failure after the newest observation marked the pool unavailable",
                                   failure=event["category"], retry_not_before=event.get("retry_not_before")))
    minimum = min(per_pool.values()) if per_pool else None
    facts = {"model": "observed", "pools": pools, "minimum_remaining": minimum,
             "governing_observation": {"host": resource["omnigent_host_name"],
                                       "observed_at": resource["observed_at"],
                                       "provenance": resource.get("provenance", "self_reported")}}
    if resets:
        facts["earliest_reset_hint"] = min(resets)
    if problems:
        return facts, problems
    rate = worker.get("estimated_fraction_per_hour", weights["default_fraction_per_hour"][tier])
    estimate = round(rate * task["expected_minutes"] / 60, 4)
    reserved = {key: round(ledger.get(key, 0), 4) for key in per_pool}
    after = round(min(per_pool[k] - reserved[k] - estimate for k in per_pool), 4)
    floor = weights["minimum_remaining_floor"]
    exempt = COMPLEXITY_LEVELS[weights.get("premium_reserve_exempt_complexity", "complex")]
    facts.update(reserved_by_others=max(reserved.values()), estimated_consumption=estimate,
                 estimate_basis="provisional" if "estimated_fraction_per_hour" not in worker.get("validated", {})
                 else "validated")
    if tier == "premium":
        reserve, source = premium_reserve(worker, policy, reserve_override)
        facts["premium_reserve"] = {"fraction": reserve, "source": source,
                                    "exempt_from_complexity": weights.get("premium_reserve_exempt_complexity",
                                                                          "complex")}
        if COMPLEXITY_LEVELS[task["complexity"]] < exempt:
            floor = max(floor, reserve)
    facts.update(remaining_after=after, protected_floor=floor)
    if after < floor:
        if floor > weights["minimum_remaining_floor"] and after >= weights["minimum_remaining_floor"]:
            problems.append(reason("premium_reserve_protected",
                                   "premium allowance is reserved for more complex work",
                                   remaining_after=after, reserve=floor))
        else:
            problems.append(reason("allowance_insufficient_for_duration",
                                   "projected remaining allowance falls below the protected floor",
                                   remaining_after=after, floor=floor))
    return facts, problems


def provisional_inputs(worker, task):
    """Calibrated fields this evaluation relied on that lack empirical evidence."""
    used = ["context_window", "strength", "speed"]
    if worker["allowance"] == "observed":
        used.append("estimated_fraction_per_hour")
    if isinstance(worker.get("max_session_minutes"), int):
        used.append("max_session_minutes")
    validated = worker.get("validated", {})
    return [field for field in used if field not in validated]


def evaluate_worker(worker, task, policy, state, now, ledger, failures, sponsor, reserve_override=None):
    host = host_index(policy).get(worker.get("host_name"))
    problems = []
    weights = policy["scoring"]
    if host is None:
        return {"worker_id": worker["worker_id"], "eligible": False, "allowance": {"pools": []},
                "reasons": [reason("worker_not_active", "worker is registered but not active",
                                   status=worker.get("status")),
                            reason("host_unassigned", "no reviewed native host or scoped credential yet")]}

    # 1. Authorization (hard boundaries). Sponsorship metadata is not consulted here.
    restricted = worker.get("organization_restricted", True)
    entitled = worker.get("entitled_beneficiaries")
    if entitled is not None and task["beneficiary"] not in entitled:
        problems.append(reason("beneficiary_not_entitled",
                               "the provider entitlement recorded for this account does not cover this "
                               "beneficiary; no account rotation is permitted",
                               beneficiary=task["beneficiary"]))
    permitted = worker.get("max_data_classification", "internal")
    if DATA_CLASSIFICATIONS.index(task["data_classification"]) > DATA_CLASSIFICATIONS.index(permitted):
        problems.append(reason("data_classification_not_permitted",
                               "the provider's privacy terms are not approved for this data classification",
                               requested=task["data_classification"], permitted=permitted))
    if task.get("repository"):
        access = host.get("authorized_repositories", {}).get(task["repository"])
        if access is None:
            problems.append(reason("repository_not_authorized",
                                   "the worker account holds no repository authorization for this repository",
                                   repository=task["repository"]))
        elif requires_write(task) and access != "write":
            problems.append(reason("repository_write_not_authorized",
                                   "the worker account may read but not write this repository",
                                   repository=task["repository"]))
    if worker["cost_tier"] == "metered":
        problems.append(reason("paid_resource_disallowed", "metered paid execution is never selected"))
    if worker["cost_tier"] == "free" and worker.get("paid_models_present") and worker.get("model"):
        model_id = str(worker["model"])
        provider_id = str(worker.get("provider") or "")
        if "openrouter" in provider_id:
            if model_id in ("openrouter/free", "openrouter/openrouter/free"):
                # The Free Models Router only selects zero-price models. It is routable once the operator has
                # qualified it for this worker (``free_only_router_qualified``); otherwise it stays unverified.
                if worker.get("free_only_router_qualified") is not True:
                    problems.append(reason("dynamic_router_unverified",
                                           "openrouter/free is a dynamic router, not an exact pinned model; "
                                           "qualify it as a free-only router (free_only_router_qualified) or pin "
                                           "an exact :free model", model=model_id))
            elif model_id.endswith((":nitro", ":floor", ":online", ":exacto")) or model_id.split("/")[-1] == "auto":
                problems.append(reason("unrestricted_router_refused",
                                       "this router can select a paid model; free-only behaviour cannot be "
                                       "established", model=model_id))
            elif not model_id.endswith(":free"):
                problems.append(reason("paid_model_rejected",
                                       "free worker on mixed provider cannot use a non-:free paid model",
                                       model=model_id, provider=provider_id))
        elif worker.get("zero_cost_enforced"):
            allowlist = worker.get("free_model_allowlist")
            if not isinstance(allowlist, list) or model_id not in allowlist:  # fail closed without an allowlist
                problems.append(reason("paid_model_rejected",
                                       "free worker model is outside the verified zero-cost allowlist",
                                       model=model_id, provider=provider_id))
    if worker.get("status", "active") != "active":
        problems.append(reason("worker_not_active", "worker is registered but not active",
                               status=worker.get("status")))

    # 2. Authentication, provenance and freshness of the execution host's own observation.
    probe = state["resources"].get((worker["host_name"], worker["provider"]))
    skew = policy.get("max_clock_skew_seconds", 120)
    if worker["allowance"] == "local":
        res = shared_resource(worker, policy)
        key = res["resource_id"] if res else worker["worker_id"]
        health = state.get("local_health", {}).get(key)
        observed = parse_time(health.get("observed_at")) if isinstance(health, dict) else None
        if res is not None:
            for cap in task["capabilities"]:
                if res.get("qualifications", {}).get(cap, "pending") != "passed":
                    problems.append(reason("shared_resource_unqualified",
                                           "the shared resource has not passed qualification for this "
                                           "capability; it is never made eligible automatically",
                                           resource_id=key, capability=cap,
                                           qualification=res.get("qualifications", {}).get(cap, "pending")))
            if isinstance(health, dict) and observed is not None and health.get("healthy") is True:
                models = health.get("models")
                pinned = (worker.get("model") or "").partition("/")[2] or worker.get("model")
                if not isinstance(models, list) or pinned not in models:
                    problems.append(reason("local_model_absent", "the pinned model is not loaded on the shared "
                                           "resource", resource_id=key, model=worker.get("model")))
                # Cross-account concurrency is enforced by the shared reservation pool;
                # a gateway that counts sessions may additionally report them.
                running = health.get("running_sessions")
                if isinstance(running, int) and running >= res["max_concurrent_sessions"]:
                    problems.append(reason("shared_resource_busy", "the shared resource reports no free "
                                           "session slot", resource_id=key, running=running))
        if observed is None or health.get("healthy") is not True:
            problems.append(reason("no_observation", "no healthy local capacity observation"))
        elif (observed - now).total_seconds() > skew:
            problems.append(reason("observation_time_invalid", "local capacity observation is in the future"))
        elif (now - observed).total_seconds() > policy["freshness_seconds"].get("local", 300):
            problems.append(reason("observation_stale", "local capacity observation is stale"))
    elif probe is None:
        problems.append(reason("no_observation", "no accepted, bound observation for this host and provider"))
    else:
        if not provenance_met(probe, policy):
            problems.append(reason("observation_provenance_insufficient",
                                   "the observation was not obtained over an operator-authenticated channel; "
                                   "self-reported host IDs and probe digests are not provenance",
                                   provenance=probe.get("provenance", "self_reported"),
                                   required=policy.get("required_observation_provenance",
                                                       PROVENANCE_LEVELS[-1])))
        age = (now - parse_time(probe["observed_at"])).total_seconds()
        limit = policy["freshness_seconds"].get(worker["provider"], policy["freshness_seconds"]["default"])
        if age > limit:
            problems.append(reason("observation_stale", "observation is older than the freshness limit",
                                   age_seconds=int(age), limit_seconds=limit))
        if probe.get("status") in FAILED_PROBE_STATUSES:
            problems.append(reason("probe_failed", "the native probe did not complete", status=probe.get("status")))
        if probe.get("authenticated") is not True:
            problems.append(reason("unauthenticated", "native provider authentication is not established"))
        auth_event = failures.get(("auth", worker["host_name"], worker["provider"]))
        if auth_event is not None:
            problems.append(reason("auth_failed_since_probe",
                                   "native authentication failed after the newest observation; re-probe",
                                   occurred_at=auth_event.get("occurred_at")))
        models = probe.get("model_ids")
        if isinstance(models, list) and worker.get("model") and worker["model"] not in models:
            problems.append(reason("model_not_offered", "the model is absent from the native catalog",
                                   model=worker["model"]))

    # 3. Allowance across all applicable windows and shared pools.
    allowance, allowance_problems = evaluate_allowance(worker, probe, task, policy, state, ledger, failures,
                                                       reserve_override)
    problems += allowance_problems

    # 4. Demonstrated capability and supervision mode.
    required = policy.get("required_qualification", "native_accepted")
    caps = worker.get("capabilities", {})
    for cap in task["capabilities"]:
        level = caps.get(cap, "none")
        if QUALIFICATION_LEVELS.index(level) < QUALIFICATION_LEVELS.index(required):
            problems.append(reason("unqualified", "capability lacks demonstrated native acceptance",
                                   capability=cap, qualification=level, required=required))
    if task["supervision"] == "unattended" and not worker.get("unattended_qualified", False):
        problems.append(reason("unattended_unqualified",
                               "unattended execution requires independent containment qualification"))

    # 5. Context size, complexity and duration (provisional policy ratings).
    if task["context_tokens"] > worker["context_window"]:
        problems.append(reason("context_window_insufficient", "requested context exceeds the model window",
                               requested=task["context_tokens"], window=worker["context_window"]))
    ceiling = failures.get(("context", worker["worker_id"]))
    if ceiling is not None and task["context_tokens"] >= ceiling:
        problems.append(reason("context_limit_observed",
                               "a prior context-limit failure occurred at or below this size",
                               requested=task["context_tokens"], failed_at=ceiling))
    needed = COMPLEXITY_LEVELS[task["complexity"]]
    if worker["strength"] < needed:
        problems.append(reason("complexity_exceeds_strength", "the model is not rated for this complexity",
                               strength=worker["strength"], required=needed))
    limit = worker.get("max_session_minutes")
    if isinstance(limit, int) and task["expected_minutes"] > limit:
        problems.append(reason("duration_exceeds_limit", "anticipated duration exceeds the worker limit",
                               expected=task["expected_minutes"], limit=limit))

    problems += capacity_problems(worker, host, task, state, now, ledger)

    if problems:
        return {"worker_id": worker["worker_id"], "eligible": False, "reasons": problems,
                "allowance": allowance}

    # Deterministic score; every term is reported.
    tier = worker["cost_tier"]
    terms = []
    preference = weights["cost_preference"][tier]
    if task["urgency"] == "high":
        preference = preference * weights["urgent_cost_damping"]
    terms.append(("cost_preference", round(preference, 3), f"{tier} resource preference"))
    if allowance.get("bounded_probe"):
        terms.append(("allowance_headroom", 0, "allowance unknown; bounded probe receives no headroom credit"))
    else:
        headroom = allowance.get("remaining_after", 1.0)
        terms.append(("allowance_headroom", round(weights["headroom"] * headroom, 3),
                      "projected remaining allowance after this task" if allowance["model"] == "observed"
                      else "local capacity (declared, freshly observed)"))
    surplus = worker["strength"] - needed
    if tier in ("subscription", "premium") and surplus > 0:
        penalty = weights["overqualification_penalty"][tier] * surplus
        terms.append(("allowance_preservation", -round(penalty, 3),
                      "stronger subscription resource kept for harder work"))
    speed = worker.get("speed", 2)
    # Centred on a typical speed (2): slow workers lose ground as urgency rises.
    terms.append(("urgency_speed", round(weights["speed"][task["urgency"]] * (speed - 2), 3),
                  f"{task['urgency']} urgency, provisional speed rating {speed} of 1-3"))
    if weights["sponsor_affinity"] and sponsor and host.get("sponsor") == sponsor and restricted:
        terms.append(("sponsor_affinity", weights["sponsor_affinity"],
                      "low-weight affinity for the task organization's sponsored allowance"))
    score = round(sum(t[1] for t in terms), 3)
    return {"worker_id": worker["worker_id"], "eligible": True, "score": score,
            "score_terms": [{"term": t, "value": v, "explanation": e} for t, v, e in terms],
            "allowance": allowance}


def failure_index(failure_events, state, policy):
    """Apply failures that occurred after the newest observation they concern."""
    workers = {w["worker_id"]: w for w in policy["workers"]}
    index = {}
    for event in failure_events:
        if not isinstance(event, dict):
            continue
        worker = workers.get(event.get("worker_id"))
        occurred = parse_time(event.get("occurred_at"))
        category = event.get("category")
        if worker is None or occurred is None or worker.get("host_name") is None:
            continue
        if category == "context_limit":
            # Output-limit failures do not narrow the usable context.
            tokens = event.get("context_tokens")
            if isinstance(tokens, int) and not isinstance(tokens, bool) and tokens > 0:
                key = ("context", worker["worker_id"])
                index[key] = min(index.get(key, tokens), tokens)
            continue
        probe = state["resources"].get((worker["host_name"], worker["provider"]))
        if category == "auth_failed":
            if probe is None or parse_time(probe["observed_at"]) <= occurred:
                index[("auth", worker["host_name"], worker["provider"])] = event
            continue
        if category not in ("quota_exhausted", "rate_limited") or probe is None or not probe.get("quota_domain"):
            continue
        newest = governing_resource(state, worker["provider"], probe["quota_domain"], policy)
        skew = dt.timedelta(seconds=policy.get("max_clock_skew_seconds", 120))
        if category == "quota_exhausted" and newest is not None \
                and parse_time(newest["observed_at"]) - skew > occurred:
            continue  # A clearly newer trustworthy probe of the pool supersedes it.
        if category == "rate_limited":
            retry = parse_time(event.get("retry_not_before"))
            if retry is None or retry <= state["now"]:
                continue
        for group in worker["quota_groups"]:
            index[pool_key(worker["provider"], probe["quota_domain"], group)] = event
    return index


def session_draft(task, worker, host, resource, recommendation_id, policy_digest, bounded=None):
    """Omnigent v0.24.0 ``POST /v1/sessions`` fields for the selected worker.

    Never submitted here. ``workspace`` (the host-local source repository) is
    resolved by #212 workspace provisioning; Omnigent itself creates the git
    worktree from ``git`` (``host/git_worktree.py``).
    """
    draft = {
        "host_type": "external",
        "host_id": (resource or {}).get("omnigent_host_id") or host.get("omnigent_host_id"),
        "harness_override": worker["harness"],
        "model_override": worker.get("model"),
        "workspace": None,
        "labels": {"rootedops.recommendation_id": recommendation_id,
                   "rootedops.task_id": task["task_id"][:128],
                   "rootedops.worker_id": worker["worker_id"],
                   "rootedops.policy_digest": policy_digest[:16]},
    }
    if bounded:
        draft["labels"]["rootedops.bounded_probe_minutes"] = str(bounded["max_minutes"])
    if task.get("repository"):
        draft["git"] = {"branch_name": f"omnigent/{task['task_id']}",
                        "base_branch": task.get("base_ref", "main"),
                        "existing_worktree": False, "existing_branch": False}
    return draft


def workspace_request(task, host):
    """#212 contract: the isolated workspace the launch needs. Not provisioned here."""
    if not task.get("repository"):
        return None
    return {"repository": task["repository"], "base_ref": task.get("base_ref", "main"),
            "owner_linux_account": host["linux_account"], "omnigent_host_name": host["host_name"],
            "isolation": "omnigent-git-worktree", "branch": f"omnigent/{task['task_id']}",
            "write_access": requires_write(task),
            "repository_authorization": host.get("authorized_repositories", {}).get(task["repository"]),
            "provisioned": False, "fills": "session.workspace (host-local source repository path)"}


def recommend(tasks, policy, state, *, failures=(), reservations=None, now=None, premium_reserve_override=None):
    """Rank workers for each task in order; each selection reserves its estimate."""
    now = now or utc_now()
    state = dict(state, now=now)
    hosts = host_index(policy)
    if premium_reserve_override is not None and (
            not is_fraction(premium_reserve_override, upper_open=True)
            or premium_reserve_override < policy["scoring"]["minimum_remaining_floor"]):
        raise RoutingError("premium reserve override must be a fraction in [floor, 1)")
    ledger = {}
    for key, value in (reservations or {}).items():
        if fraction(value) is None:
            raise RoutingError("reservations must be fractions between 0 and 1")
        ledger[key] = fraction(value)
    failure_map = failure_index(list(failures), state, policy)
    calibration = policy.get("calibration", {}).get("status", "provisional")
    results = []
    for raw in tasks:
        task = validate_request(raw)
        sponsor = preferred_sponsor(task, policy)
        evaluated = [evaluate_worker(w, task, policy, state, now, ledger, failure_map, sponsor,
                                     premium_reserve_override)
                     for w in sorted(policy["workers"], key=lambda w: w["worker_id"])]
        eligible = sorted((e for e in evaluated if e["eligible"]), key=lambda e: (-e["score"], e["worker_id"]))
        rejected = [{"worker_id": e["worker_id"], "reasons": e["reasons"]} for e in evaluated if not e["eligible"]]
        result = {
            "schema_version": SCHEMA_VERSION, "kind": RECOMMENDATION_KIND, "mode": "dry_run",
            "task_id": task["task_id"], "evaluated_at": iso(now),
            "policy_digest": canonical_digest(policy),
            "policy_calibration": calibration,
            "request": {k: task[k] for k in ("beneficiary", "capabilities", "complexity", "urgency",
                                              "supervision", "expected_minutes", "context_tokens",
                                              "data_classification", "allow_bounded_probe")},
            "sponsorship": {"associated_sponsor": sponsor,
                            "routing_status": policy.get("sponsorship_routing", {}).get("status", "deferred"),
                            "eligibility_filter": False, "weight": policy["scoring"]["sponsor_affinity"]},
            "dispatch": {"authorized": False, "reason": "dry_run_only"},
            "alternatives": [{"worker_id": e["worker_id"], "score": e["score"]} for e in eligible[1:]],
            "rejected": rejected,
        }
        if eligible:
            best = eligible[0]
            worker = next(w for w in policy["workers"] if w["worker_id"] == best["worker_id"])
            host = hosts[worker["host_name"]]
            resource = state["resources"].get((worker["host_name"], worker["provider"]))
            bounded = best["allowance"].get("bounded_probe")
            if state.get("host_capacity") is not None:
                machine = "machine:" + host.get("machine", host["host_name"])
                ledger[machine] = ledger.get(machine, 0) + 1
            for key in best["allowance"].get("pools", []):
                ledger[key] = round(ledger.get(key, 0) + best["allowance"].get("estimated_consumption", 0), 4)
            if bounded:
                ledger["probe:" + worker["worker_id"]] = 1
            recommendation_id = canonical_digest([task["task_id"], result["policy_digest"],
                                                  result["evaluated_at"], worker["worker_id"]])[:32]
            result.update(decision="recommended_bounded_probe" if bounded else "recommended", recommendation={
                "recommendation_id": recommendation_id,
                "worker_id": worker["worker_id"], "linux_account": host["linux_account"],
                "provider": worker["provider"], "cost_tier": worker["cost_tier"],
                "sponsor": host.get("sponsor") if worker.get("organization_restricted", True) else None,
                "score": best["score"], "score_terms": best["score_terms"],
                "allowance": best["allowance"],
                "observation_provenance": (resource or {}).get("provenance"),
                "provisional_inputs": provisional_inputs(worker, task),
                "omnigent_session": session_draft(task, worker, host, resource, recommendation_id,
                                                  result["policy_digest"], bounded),
                "workspace_request": workspace_request(task, host)})
        else:
            result.update(decision="no_eligible_worker", recommendation=None)
        results.append(result)
    return results


# --------------------------------------------------------------------- CLI

def capacity_problems(worker, host, task, state, now, ledger):
    """Shared physical-host room from a broker ``capacity`` report, when one was supplied (#216).

    Without a report nothing is said about capacity; the launch itself is still gated by the broker. Every
    account on one machine draws on the same room, so selections in one run are counted per machine.
    """
    report = state.get("host_capacity")
    if report is None:
        return []
    observed = parse_time(report.get("observed_at"))
    if observed is None or not 0 <= (now - observed).total_seconds() + 5 <= CAPACITY_FRESH_SECONDS + 5 \
            or report.get("telemetry_problems"):
        return [reason("host_capacity_unknown", "the host capacity report is stale or incomplete")]
    room = (report.get("admissible_now") or {}).get(host["linux_account"], {})
    left = room.get(task.get("workload", "development"))
    if left is None:
        return [reason("host_capacity_unknown", "the report says nothing about this account and workload")]
    if left - ledger.get("machine:" + host.get("machine", host["host_name"]), 0) < 1:
        return [reason("host_capacity_deferred", "the shared execution host has no room now; try again later")]
    return []


def read_json_files(paths):
    items = []
    for path in paths or []:
        data = json.loads(Path(path).read_text())
        items.extend(data if isinstance(data, list) else [data])
    return items


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    ob = sub.add_parser("observe", help="run the reviewed probe as this worker and bind it to the Omnigent host")
    ob.add_argument("--omnigent-data-dir")
    for name in ("ingest", "recommend"):
        p = sub.add_parser(name)
        p.add_argument("--policy", default=str(DEFAULT_POLICY))
        p.add_argument("--hosts-file", help="private JSON mapping host_name to pinned Omnigent host_id")
        p.add_argument("--observation", action="append", default=[],
                       help="bound observation JSON file of unauthenticated origin (self-reported)")
        p.add_argument("--attested-observation", action="append", default=[], metavar="ACCOUNT=FILE",
                       help="observation the operator retrieved over its own authenticated channel to ACCOUNT "
                            "(for example noninteractive sudo or SSH as that account)")
        p.add_argument("--local-health", help="JSON mapping worker_id to {healthy, observed_at}")
        if name == "recommend":
            p.add_argument("--request", required=True, help="task request JSON (object or list)")
            p.add_argument("--failures", action="append", default=[], help="classified failure events JSON")
            p.add_argument("--reservations", help="JSON mapping quota pool key to reserved fraction")
            p.add_argument("--capacity", help="output of `rootedops-github capacity` for the execution host")
            p.add_argument("--premium-reserve", type=float,
                           help="premium allowance fraction to keep for complex work (overrides policy)")
            p.add_argument("--now", help="evaluation time (ISO-8601, for reproducible review)")
    cf = sub.add_parser("classify-failure", help="classify a structured native failure code")
    cf.add_argument("event", help="JSON event file with worker_id, code and optional context_tokens/reset_at")
    args = ap.parse_args(argv)
    try:
        if args.command == "observe":
            print(json.dumps(observe(args.omnigent_data_dir), indent=2))
            return 0
        if args.command == "classify-failure":
            print(json.dumps(classify_failure(json.loads(Path(args.event).read_text())), indent=2))
            return 0
        policy = load_policy(args.policy, args.hosts_file)
        now = parse_time(getattr(args, "now", None)) if getattr(args, "now", None) else utc_now()
        envelopes, channels = [], []
        for path in args.observation:
            items = read_json_files([path])
            envelopes += items
            channels += [None] * len(items)
        for item in args.attested_observation:
            account, sep, path = item.partition("=")
            if not sep or not account or not path:
                raise RoutingError("--attested-observation requires ACCOUNT=FILE")
            items = read_json_files([path])
            envelopes += items
            channels += [{"method": "operator_attested_transport", "linux_account": account}] * len(items)
        state = ingest(envelopes, policy, now=now, transport=channels)
        state["local_health"] = json.loads(Path(args.local_health).read_text()) if args.local_health else {}
        if args.command == "ingest":
            print(json.dumps({"accepted": {f"{h}/{p}": r["provenance"]
                                           for (h, p), r in sorted(state["resources"].items())},
                              "rejected": state["rejected"], "warnings": state["warnings"]}, indent=2))
            return 1 if state["rejected"] else 0
        reservations = json.loads(Path(args.reservations).read_text()) if args.reservations else None
        if args.capacity:
            state["host_capacity"] = json.loads(Path(args.capacity).read_text())
        results = recommend(read_json_files([args.request]), policy, state,
                            failures=read_json_files(args.failures), reservations=reservations, now=now,
                            premium_reserve_override=args.premium_reserve)
        print(json.dumps({"ingestion": {"rejected": state["rejected"], "warnings": state["warnings"]},
                          "recommendations": results}, indent=2))
        return 0
    except (RoutingError, OSError, ValueError, TypeError) as exc:
        print(json.dumps({"error": type(exc).__name__, "detail": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
