#!/usr/bin/env python3
"""Render pinned Omnigent picker agents from reviewed RootedOps inputs (#216, #195).

Omnigent 0.24.0 seeds operator-authored agents named by the server's
``OMNIGENT_BUILTIN_AGENT_DIRS`` (one single-file spec per entry, name = file
stem). Each such agent appears as its own row in the browser picker and pins a
native harness and exact model, so a session starts on that model before the
first prompt. A spec cannot pin the execution host: the host is chosen in the
browser, and each agent's description lists the hosts whose current evidence
makes them ready.

Inputs (all read-only):

* ``docs/ai/omnigent-agent-catalog.json`` - reviewed list of desired agents;
* ``docs/ai/worker-routing-policy.json`` - hosts, accounts and workers;
* ``docs/ai/free-inference-providers.json`` - zero-cost model allowlists;
* evidence: native inventory snapshots (``ai_worker_inventory.py``),
  per-account OpenCode provider status (``ai_free_providers.py status``),
  Dell ``local_health`` (``ai_dell_availability_probe.py --routing-state``)
  and optional operator acceptance records.

An agent is rendered only when the catalog places it in the initial picker
rollout, its model is pinned, the harness honours a spec model, and at least one
host has fresh passing evidence. Authentication is not qualification, unknown
allowance is reported as unknown, and nothing here performs inference, contacts
Omnigent or changes a provider. Rendering is idempotent, keeps a private backup
of the previous directory and refuses to overwrite files it does not manage.

Staged and active definitions are separate directories. ``render`` writes a
*staged* directory that the server never reads. ``activate`` copies a verified
staged directory, together with the packaged-agent roster, into the *active*
directory named by ``OMNIGENT_AGENT_SPEC_DIR``; its generated ``server.env``
carries ``OMNIGENT_BUILTIN_AGENT_DIRS`` and ``OMNIGENT_SEEDED_AGENTS``.
Omnigent 0.24.0 never deletes a seeded server agent and ``DELETE
/v1/agents/{id}`` does not remove one, so ``withdraw`` keeps the roster
allowlist set: the server then hides a withdrawn ``ro-`` row (as a retired
built-in) while conversations that used it keep their agent. Nothing takes
effect until the operator restarts the server.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG = ROOT / "docs" / "ai" / "omnigent-agent-catalog.json"
DEFAULT_POLICY = ROOT / "docs" / "ai" / "worker-routing-policy.json"
DEFAULT_PROVIDERS = ROOT / "docs" / "ai" / "free-inference-providers.json"
MANIFEST = "manifest.json"
MANIFEST_KIND = "rootedops.omnigent_agent_registration"
ROSTER_KIND = "rootedops.omnigent_seeded_roster"
SERVER_ENV = "server.env"
CONTAINER_DIR = "/etc/omnigent/agents"
OMNIGENT_VERSION = "0.24.0"
ROLLOUT = ("initial", "withheld")
# Omnigent slugs for OMNIGENT_SEEDED_AGENTS (server/seeded_agents.py: exact names).
SLUG = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_EVIDENCE_AGE_SECONDS = 3600
NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,62}")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,255}")
# Packaged agent names an operator-listed agent would silently override.
RESERVED_NAMES = frozenset({"polly", "claude", "debby", "omnigent"})
HARNESS_PROVIDER = {"claude-native": "claude", "codex-native": "codex", "antigravity-native": "antigravity"}
# Harnesses whose native launch reads ``executor.model`` from the agent spec
# (Omnigent 0.24.0 runner/native/orchestration.py). antigravity-native reads
# only the session's model_override, through v0.27.0.dev20261218.
SPEC_MODEL_HONOURED = frozenset({"claude-native", "codex-native", "opencode-native"})
READINESS_KINDS = ("native_inventory", "opencode_provider_status", "opencode_cli", "local_health")
BILLING = {"free": ("free",), "local": ("local",), "subscription": ("subscription", "premium")}
NATIVE_READY_STATUSES = ("ok", "quota_unknown")
UNAVAILABLE_ALLOWANCE = frozenset({"exhausted", "blocked", "rate_limited"})
LOGIN_SHELL_TERMINAL = {"bash": {"command": "bash", "allow_cwd_override": True,
                                 "os_env": {"type": "caller_process", "cwd": ".", "sandbox": {"type": "none"}}}}


class RegistrationError(ValueError):
    def __init__(self, code, detail, **facts):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.facts = code, detail, facts

    def as_dict(self):
        return {"error": self.code, "detail": self.detail, **self.facts}


def utc_now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fp = _load_module("ai_free_providers", "ai_free_providers.py")
adapter = _load_module("ai_worker_omnigent_adapter", "ai_worker_omnigent_adapter.py")
routing = _load_module("ai_worker_routing", "ai_worker_routing.py")
guard = _load_module("ai_billing_guard", "ai_billing_guard.py")


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RegistrationError("input_unreadable", f"cannot read {path}: {type(exc).__name__}") from None
    return data


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ catalog

def validate_catalog(catalog, policy, providers):
    """Static checks that do not depend on evidence. Returns a list of problems."""
    problems = []
    prefix = catalog.get("name_prefix") or "ro-"
    workers = {w["worker_id"]: w for w in policy.get("workers", [])}
    hosts = {h["host_name"] for h in policy.get("hosts", [])}
    by_provider = {p["provider_id"]: p for p in providers.get("providers", [])}
    seen_names, seen_pins = set(), {}
    for entry in catalog.get("agents", []):
        name = entry.get("agent_name")
        where = f"agent {name!r}"
        if not isinstance(name, str) or not NAME.fullmatch(name) or not name.startswith(prefix):
            problems.append(f"{where}: name must be a lowercase slug starting with {prefix!r}")
            continue
        if name in RESERVED_NAMES or name.endswith("-native-ui"):
            problems.append(f"{where}: would override a packaged Omnigent agent")
        if name in seen_names:
            problems.append(f"{where}: duplicate agent name")
        seen_names.add(name)
        harness, model = entry.get("harness"), entry.get("model")
        if harness not in SPEC_MODEL_HONOURED | {"antigravity-native"}:
            problems.append(f"{where}: unsupported harness {harness!r}")
        if entry.get("readiness") not in READINESS_KINDS:
            problems.append(f"{where}: unknown readiness kind {entry.get('readiness')!r}")
        if entry.get("billing") not in BILLING:
            problems.append(f"{where}: billing must be one of {sorted(BILLING)}")
        if model is not None:
            if not isinstance(model, str) or not MODEL.fullmatch(model):
                problems.append(f"{where}: model must be an exact identifier")
            elif harness == "opencode-native":
                if "/" not in model:
                    # OpenCode drops an unprefixed model and runs its own default.
                    problems.append(f"{where}: OpenCode model must be provider/model")
                else:
                    pid, mid = model.split("/", 1)
                    if pid != entry.get("provider"):
                        problems.append(f"{where}: model provider {pid!r} differs from provider")
                    elif pid in by_provider and not fp.is_zero_cost_model_id(by_provider[pid], mid):
                        problems.append(f"{where}: paid_model_rejected ({model})")
            pin = (harness, model)
            if pin in seen_pins:
                problems.append(f"{where}: duplicate of {seen_pins[pin]!r} (same harness and model)")
            seen_pins[pin] = name
        if entry.get("billing") == "free" and entry.get("max_data_classification") not in ("public", None):
            problems.append(f"{where}: free agents are limited to public data")
        rollout = entry.get("picker_rollout")
        if rollout not in ROLLOUT:
            problems.append(f"{where}: picker_rollout must be one of {list(ROLLOUT)}")
        elif rollout == "withheld" and not entry.get("picker_rollout_reason"):
            problems.append(f"{where}: a withheld agent needs picker_rollout_reason")
        elif rollout == "initial" and entry.get("billing") == "free" and not entry.get("requires_acceptance"):
            # A free provider is verified by a recorded fresh-session acceptance, not by authentication.
            problems.append(f"{where}: a free agent in the initial rollout must set requires_acceptance")
        for wid in entry.get("workers") or []:
            worker = workers.get(wid)
            if worker is None:
                problems.append(f"{where}: worker {wid!r} is not in the routing policy")
                continue
            if worker.get("harness") != harness:
                problems.append(f"{where}: worker {wid!r} uses harness {worker.get('harness')!r}")
            if worker.get("cost_tier") not in BILLING.get(entry.get("billing"), ()):
                problems.append(f"{where}: worker {wid!r} cost tier {worker.get('cost_tier')!r} "
                                f"is not {entry.get('billing')!r}")
            if worker.get("model") is not None and model is not None and harness == "opencode-native" \
                    and not model.endswith(str(worker["model"])):
                problems.append(f"{where}: worker {wid!r} pins model {worker['model']!r}")
        for host in entry.get("candidate_hosts") or []:
            if host not in hosts:
                problems.append(f"{where}: candidate host {host!r} is not in the routing policy")
    return problems


def candidate_hosts(entry, policy):
    workers = {w["worker_id"]: w for w in policy.get("workers", [])}
    hosts = [workers[w]["host_name"] for w in entry.get("workers") or []
             if w in workers and workers[w].get("host_name")]
    hosts += list(entry.get("candidate_hosts") or [])
    return sorted(dict.fromkeys(hosts))


# ----------------------------------------------------------------- evidence

def _fresh(observed_at, now, max_age):
    when = _parse_time(observed_at)
    if when is None:
        return False, "evidence_time_missing"
    age = (now - when).total_seconds()
    if age > max_age:
        return False, "evidence_stale"
    if age < -120:
        return False, "evidence_from_future"
    return True, None


class Evidence:
    """Indexed, account-bound evidence. Accounts come from the evidence itself."""

    def __init__(self, *, inventories=(), provider_status=(), local_health=None, acceptance=None):
        self.native = {}
        for snap in inventories:
            for row in (snap or {}).get("resources") or []:
                if isinstance(row, dict) and row.get("linux_account") and row.get("provider"):
                    self.native[(row["linux_account"], row["provider"])] = row
        self.status = {}
        for doc in provider_status:
            if not isinstance(doc, dict) or doc.get("kind") != "rootedops.opencode_provider_status":
                raise RegistrationError("provider_status_invalid", "not ai_free_providers.py status output")
            account = doc.get("linux_account")
            if not account:
                raise RegistrationError("provider_status_invalid", "provider status names no account")
            if account in self.status:
                raise RegistrationError("provider_status_duplicate", "two provider status files for one account",
                                        linux_account=account)
            self.status[account] = doc
        self.local_health = local_health if isinstance(local_health, dict) else {}
        self.acceptance = acceptance if isinstance(acceptance, dict) else {}


def _status_provider(status, provider_id):
    row = next((p for p in status.get("providers") or [] if p.get("provider_id") == provider_id), None)
    conf = next((p for p in status.get("configured_providers") or [] if p.get("provider_id") == provider_id), None)
    return row, conf


def host_readiness(entry, host, policy, evidence, *, now, max_age):
    """Return ``{"host", "ready", "reasons", "facts"}`` for one agent on one host."""
    reasons, facts = [], {}
    kind = entry["readiness"]
    host_rec = next((h for h in policy.get("hosts", []) if h["host_name"] == host), {})
    account = host_rec.get("linux_account") or host
    facts["linux_account"] = account
    if kind == "native_inventory":
        provider = HARNESS_PROVIDER.get(entry["harness"])
        row = evidence.native.get((account, provider))
        if row is None:
            reasons.append("no_inventory_evidence")
        else:
            ok, why = _fresh(row.get("observed_at"), now, max_age)
            if not ok:
                reasons.append(why)
            if row.get("authenticated") is not True:
                reasons.append("not_authenticated")
            if row.get("status") not in NATIVE_READY_STATUSES:
                reasons.append(f"inventory_status_{row.get('status')}")
            facts["allowance"] = row.get("quota_state") or "unknown"
            facts["qualification"] = row.get("qualification") or "not_evaluated"
    else:
        status = evidence.status.get(account)
        if status is None:
            reasons.append("no_provider_status_evidence")
        else:
            ok, why = _fresh(status.get("observed_at"), now, max_age)
            if not ok:
                reasons.append(why)
            cli = status.get("opencode_cli") or {}
            if not cli.get("installed"):
                reasons.append("opencode_not_installed")
            facts["opencode_version"] = cli.get("version")
            if kind == "opencode_provider_status":
                row, conf = _status_provider(status, entry["provider"])
                if row is None or conf is None:
                    reasons.append("provider_not_configured")
                else:
                    if not row.get("credential_available"):
                        reasons.append(row.get("credential_reference_problem") or "missing_credentials")
                    if row.get("policy_effect") != "allow":
                        reasons.append("provider_not_enabled")
                    facts["credential_source"] = row.get("credential_source")
                    facts["allowance"] = "unknown"
                    facts["qualification"] = row.get("qualification") or "not_evaluated"
                    mid = entry["model"].split("/", 1)[1]
                    if conf.get("model_ids") and mid not in conf["model_ids"]:
                        reasons.append("model_not_configured")
            elif kind == "local_health":
                _, conf = _status_provider(status, entry["provider"])
                if conf is None:
                    reasons.append("provider_not_configured")
                elif conf.get("policy_effect") == "deny":
                    reasons.append("provider_not_enabled")
                resource = entry.get("shared_resource")
                health = evidence.local_health.get(resource)
                if not isinstance(health, dict):
                    reasons.append("no_local_health_evidence")
                else:
                    ok, why = _fresh(health.get("observed_at"), now, max_age)
                    if not ok:
                        reasons.append(why)
                    if health.get("healthy") is not True:
                        reasons.append("local_resource_unhealthy")
                    mid = entry["model"].split("/", 1)[1]
                    if mid not in (health.get("models") or []):
                        reasons.append("model_not_available_on_resource")
                facts["allowance"] = "local"
                facts["qualification"] = "see shared_resources qualifications"
    if entry.get("requires_acceptance"):
        rec = (evidence.acceptance.get(entry["agent_name"]) or {}).get(host)
        if not isinstance(rec, dict) or not _parse_time(rec.get("fresh_session_accepted_at")):
            reasons.append("fresh_session_acceptance_missing")
        elif rec.get("model") != entry.get("model"):
            # An acceptance of another model (for example before the pin changed) verifies nothing.
            reasons.append("acceptance_model_differs")
    # Registration eligibility (installed, authorized, authenticated) is not
    # current availability: an exhausted or blocked allowance is reported, and
    # unknown allowance is never presented as available.
    allowance = facts.get("allowance", "unknown")
    facts["available_now"] = ("no" if allowance in UNAVAILABLE_ALLOWANCE or reasons
                              else "yes" if allowance in ("ok", "available", "local") else "unknown")
    return {"host": host, "ready": not reasons, "reasons": reasons, "facts": facts}


def plan(catalog, policy, providers, evidence, *, now=None, max_age=MAX_EVIDENCE_AGE_SECONDS):
    problems = validate_catalog(catalog, policy, providers)
    if problems:
        raise RegistrationError("catalog_invalid", "the agent catalog failed validation", problems=problems)
    now = now or dt.datetime.now(dt.timezone.utc)
    out = {"kind": "rootedops.omnigent_agent_plan", "observed_at": now.replace(microsecond=0).isoformat(),
           "register": [], "withheld": []}
    for entry in catalog["agents"]:
        hosts = [host_readiness(entry, h, policy, evidence, now=now, max_age=max_age)
                 for h in candidate_hosts(entry, policy)]
        blockers = []
        if entry.get("picker_rollout") != "initial":
            blockers.append("not_in_initial_rollout")
        if entry.get("model") is None:
            blockers.append("model_not_pinned")
        elif entry.get("billing") == "free" and guard.route_kind(entry["model"]) == "unrestricted_router":
            # A picker agent is a launch path the server runs without RootedOps: only exact models and the
            # verified free-only router may be offered; a router that can choose a paid model is never registered.
            blockers.append("unrestricted_router")
        if entry["harness"] not in SPEC_MODEL_HONOURED:
            blockers.append("harness_ignores_spec_model")
        if not any(h["ready"] for h in hosts):
            blockers.append("no_ready_host")
        row = {"agent_name": entry["agent_name"], "display_name": entry["display_name"],
               "harness": entry["harness"], "provider": entry["provider"], "model": entry.get("model"),
               "billing": entry["billing"], "auth": entry.get("auth", {}).get("kind"),
               "ready_hosts": [h["host"] for h in hosts if h["ready"]], "hosts": hosts}
        if blockers:
            out["withheld"].append(dict(row, reasons=blockers))
        else:
            out["register"].append(row)
    return out


# ---------------------------------------------------------------- rendering

def describe(entry, ready_hosts):
    parts = [entry["display_name"], f"model {entry['model']}"]
    if entry.get("dynamic_router"):
        parts.append("dynamic free router (actual model varies)")
    parts.append({"free": "free tier, public data only", "local": "local shared resource",
                  "subscription": "subscription"}[entry["billing"]])
    parts.append("hosts: " + ", ".join(ready_hosts))
    parts.append("select one of these hosts; supervised use only")
    return " · ".join(parts)


def render_spec(entry, ready_hosts):
    """Mirror Omnigent 0.24.0's packaged native wrapper spec, pinned to one model.

    ``spawn`` is false: pinned workers do not create child sessions, so
    delegation stays with the RootedOps routing and reservation workflow.
    """
    return {
        "name": entry["agent_name"],
        "description": describe(entry, ready_hosts),
        "prompt": (f"{entry['display_name']} runs natively in the session terminal, pinned to "
                   f"{entry['model']} by RootedOps. Web UI messages are forwarded to that session."),
        "executor": {"harness": entry["harness"], "model": entry["model"]},
        "spawn": False,
        "os_env": {"type": "caller_process", "cwd": ".", "sandbox": {"type": "none"}},
        "terminals": json.loads(json.dumps(LOGIN_SHELL_TERMINAL)),
    }


def spec_bytes(spec):
    # JSON is valid YAML 1.2; Omnigent loads single-file specs with a YAML parser.
    return (json.dumps(spec, indent=2, sort_keys=False) + "\n").encode("utf-8")


def build_files(catalog, plan_doc):
    entries = {e["agent_name"]: e for e in catalog["agents"]}
    files = {}
    for row in plan_doc["register"]:
        files[row["agent_name"] + ".yaml"] = spec_bytes(render_spec(entries[row["agent_name"]], row["ready_hosts"]))
    return files


def manifest_for(files, plan_doc, inputs):
    """Manifest of a *staged* directory: what render produced and why."""
    return {
        "kind": MANIFEST_KIND,
        "schema_version": 1,
        "role": "staged",
        "omnigent_version": OMNIGENT_VERSION,
        "agents": [{"agent_name": n[:-5], "file": n, "sha256": sha256_bytes(b),
                    "catalog": {k: json.loads(b)["executor"][k] for k in ("harness", "model")},
                    "ready_hosts": next(r["ready_hosts"] for r in plan_doc["register"] if r["agent_name"] == n[:-5])}
                   for n, b in sorted(files.items())],
        "withheld": [{"agent_name": w["agent_name"], "reasons": w["reasons"]} for w in plan_doc["withheld"]],
        "inputs": inputs,
    }


def _role(manifest):
    # Manifests written before staged/active separation are staged directories.
    return (manifest or {}).get("role", "staged")


def _existing_manifest(out_dir):
    path = Path(out_dir) / MANIFEST
    if not path.exists():
        return None
    data = read_json(path)
    if not isinstance(data, dict) or data.get("kind") != MANIFEST_KIND or _role(data) not in ("staged", "active"):
        raise RegistrationError("foreign_directory", "the output directory holds a foreign manifest")
    return data


def _managed_names(manifest):
    names = {MANIFEST} | {a["file"] for a in (manifest or {}).get("agents", [])}
    if (manifest or {}).get("server_env"):
        names.add(SERVER_ENV)
    return names


def _check_managed(out_dir, manifest):
    if not out_dir.exists():
        return
    if out_dir.is_symlink() or not out_dir.is_dir():
        raise RegistrationError("output_invalid", "output must be a real directory", path=str(out_dir))
    foreign = sorted(p.name for p in out_dir.iterdir() if p.name not in _managed_names(manifest))
    if foreign:
        raise RegistrationError("unmanaged_files", "refusing to replace files this tool did not write",
                                files=foreign)


def _content_key(manifest):
    return ([(a["file"], a["sha256"]) for a in manifest.get("agents", [])],
            (manifest.get("server_env") or {}).get("sha256"), _role(manifest))


def write_directory(out_dir, files, manifest, *, backup_root=None):
    """Atomically replace *out_dir*; returns the backup path (or None if unchanged)."""
    out_dir = Path(os.path.abspath(out_dir))
    previous = _existing_manifest(out_dir)
    _check_managed(out_dir, previous)
    if previous is not None and _content_key(previous) == _content_key(manifest):
        return {"changed": False, "backup_path": None, "out_dir": str(out_dir)}
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".agents-", dir=str(out_dir.parent)))
    os.chmod(staging, 0o755)  # the server container reads these as another UID
    for name, data in {**files, MANIFEST: (json.dumps(manifest, indent=2) + "\n").encode()}.items():
        path = staging / name
        with open(path, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(path, 0o644)
    backup = None
    if out_dir.exists():
        root = Path(backup_root) if backup_root else out_dir.parent / (out_dir.name + ".backups")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(root, 0o700)
        backup = root / dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        os.rename(out_dir, backup)
    os.rename(staging, out_dir)
    return {"changed": True, "backup_path": str(backup) if backup else None, "out_dir": str(out_dir)}


def _verify_file(out_dir, name, expected_sha, problems):
    path = out_dir / name
    if path.is_symlink() or not path.is_file():
        problems.append(f"{name}: missing")
        return None
    data = path.read_bytes()
    if sha256_bytes(data) != expected_sha:
        problems.append(f"{name}: content differs from manifest")
    if stat.S_IMODE(path.stat().st_mode) & 0o022:
        problems.append(f"{name}: writable by group or others")
    return data


def verify_directory(out_dir, *, role=None):
    """Check a rendered directory against its manifest. Returns a list of problems."""
    out_dir = Path(out_dir)
    manifest = _existing_manifest(out_dir)
    if manifest is None:
        return ["manifest_missing"]
    problems = []
    if role is not None and _role(manifest) != role:
        problems.append(f"role_{_role(manifest)}: expected a {role} directory")
    for agent in manifest["agents"]:
        _verify_file(out_dir, agent["file"], agent["sha256"], problems)
    if _role(manifest) == "active":
        env = manifest.get("server_env") or {}
        data = _verify_file(out_dir, SERVER_ENV, env.get("sha256"), problems)
        if data is not None:
            values = parse_server_env(data.decode("utf-8", "replace"))
            if values != server_env_values(manifest, env.get("container_dir", CONTAINER_DIR)):
                problems.append(f"{SERVER_ENV}: does not match the manifest's agents and roster")
            problems += [f"roster: {p}" for p in roster_problems(manifest.get("seeded_agents"))]
    try:
        _check_managed(out_dir, manifest)
    except RegistrationError as exc:
        problems.append(f"{exc.code}: {exc.facts.get('files')}")
    return problems


def rollback(out_dir, backup):
    """Restore a verified backup of the same role (staged or active)."""
    out_dir, backup = Path(os.path.abspath(out_dir)), Path(os.path.abspath(backup))
    if verify_directory(backup):
        raise RegistrationError("backup_invalid", "backup does not verify", problems=verify_directory(backup))
    manifest = _existing_manifest(out_dir)
    _check_managed(out_dir, manifest)
    saved = _existing_manifest(backup)
    if manifest is not None and _role(manifest) != _role(saved):
        raise RegistrationError("backup_role_differs", "the backup is not a copy of this kind of directory",
                                directory=_role(manifest), backup=_role(saved))
    files = {name: (backup / name).read_bytes() for name in _managed_names(saved) - {MANIFEST}}
    return write_directory(out_dir, files, saved)


def env_value(manifest, container_dir=CONTAINER_DIR):
    return os.pathsep.join(f"{container_dir.rstrip('/')}/{a['file']}" for a in manifest["agents"])


# ------------------------------------------------- active server configuration

def roster_problems(names):
    """The packaged-agent roster must name at least one non-RootedOps agent and no pinned agent."""
    if not isinstance(names, list) or not names:
        # OMNIGENT_SEEDED_AGENTS="" means "seed none": every packaged and operator agent would vanish.
        return ["roster_empty"]
    problems = [f"invalid name {n!r}" for n in names if not isinstance(n, str) or not SLUG.fullmatch(n)]
    problems += [f"pinned agent {n!r} in roster" for n in names if isinstance(n, str) and n.startswith("ro-")]
    if len(set(names)) != len(names) or names != sorted(names):
        problems.append("roster must be sorted and unique")
    return problems


def roster_from_discovery(discovery):
    """Server agents currently offered, other than RootedOps pinned agents (read-only)."""
    if not isinstance(discovery, dict) or discovery.get("kind") != "rootedops.omnigent_discovery":
        raise RegistrationError("discovery_invalid", "not ai_worker_omnigent_client.py discover output")
    if discovery.get("omnigent_version") != OMNIGENT_VERSION:
        raise RegistrationError("omnigent_version_unsupported", "the roster is verified for Omnigent "
                                + OMNIGENT_VERSION, found=discovery.get("omnigent_version"))
    names = sorted({a["name"] for a in discovery.get("agents") or []
                    if isinstance(a, dict) and a.get("builtin") and isinstance(a.get("name"), str)
                    and not a["name"].startswith("ro-")})
    problems = roster_problems(names)
    if problems:
        raise RegistrationError("roster_invalid", "the discovered roster cannot be used", problems=problems)
    return {"kind": ROSTER_KIND, "schema_version": 1, "omnigent_version": OMNIGENT_VERSION,
            "observed_at": discovery.get("observed_at"), "server": discovery.get("server"), "names": names}


def _read_roster(roster):
    if not isinstance(roster, dict) or roster.get("kind") != ROSTER_KIND:
        raise RegistrationError("roster_invalid", "not ai_omnigent_agents.py roster output")
    if roster.get("omnigent_version") != OMNIGENT_VERSION:
        raise RegistrationError("omnigent_version_unsupported", "the roster was captured from another version",
                                found=roster.get("omnigent_version"))
    problems = roster_problems(roster.get("names"))
    if problems:
        raise RegistrationError("roster_invalid", "the roster cannot be used", problems=problems)
    return list(roster["names"])


def server_env_values(manifest, container_dir=CONTAINER_DIR):
    return {"OMNIGENT_BUILTIN_AGENT_DIRS": env_value(manifest, container_dir),
            "OMNIGENT_SEEDED_AGENTS": ",".join(manifest.get("seeded_agents") or [])}


def server_env_bytes(manifest, container_dir=CONTAINER_DIR):
    values = server_env_values(manifest, container_dir)
    lines = ["# Generated by scripts/ai_omnigent_agents.py; do not edit. Read by Compose (env_file).",
             *[f"{k}={v}" for k, v in values.items()]]
    return ("\n".join(lines) + "\n").encode("utf-8")


def parse_server_env(text):
    out = {}
    for line in text.splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            out[key.strip()] = value
    return out


def _active_files(manifest, agent_bytes, container_dir):
    env = server_env_bytes(manifest, container_dir)
    manifest["server_env"] = {"file": SERVER_ENV, "sha256": sha256_bytes(env), "container_dir": container_dir}
    return {**agent_bytes, SERVER_ENV: env}


def _same_path(a, b):
    return os.path.realpath(a) == os.path.realpath(b)


def activate(staged_dir, active_dir, roster, *, container_dir=CONTAINER_DIR, dry_run=False):
    """Promote a verified staged directory into the active server configuration."""
    if _same_path(staged_dir, active_dir):
        raise RegistrationError("staged_is_active", "the staged and active directories must differ")
    problems = verify_directory(staged_dir, role="staged")
    if problems:
        raise RegistrationError("staged_invalid", "verify the staged directory first", problems=problems)
    staged = _existing_manifest(staged_dir)
    previous = _existing_manifest(active_dir) if Path(active_dir).exists() else None
    if previous is not None and _role(previous) != "active":
        raise RegistrationError("active_invalid", "the active directory holds a staged manifest")
    names = _read_roster(roster)
    manifest = dict(json.loads(json.dumps(staged)), role="active", seeded_agents=names,
                    activated_from=sha256_bytes((Path(staged_dir) / MANIFEST).read_bytes()),
                    roster_observed_at=roster.get("observed_at"),
                    # Agents active before and not in this activation are withdrawn, so they stay hidden.
                    withdrawn=sorted((set((previous or {}).get("withdrawn", []))
                                      | {a["agent_name"] for a in (previous or {}).get("agents", [])})
                                     - {a["agent_name"] for a in staged["agents"]}))
    agent_bytes = {a["file"]: (Path(staged_dir) / a["file"]).read_bytes() for a in staged["agents"]}
    files = _active_files(manifest, agent_bytes, container_dir)
    summary = {"active_dir": str(active_dir), "agents": [a["agent_name"] for a in manifest["agents"]],
               "withdrawn": manifest["withdrawn"], "seeded_agents": names,
               "server_env": server_env_values(manifest, container_dir)}
    if dry_run:
        return dict(summary, dry_run=True)
    return dict(summary, **write_directory(active_dir, files, manifest),
                next="restart the omnigent service in an approved window (operator step)")


def withdraw(active_dir, agents=(), *, withdraw_all=False, dry_run=False):
    """Remove managed agents from the active configuration while keeping the roster allowlist."""
    problems = verify_directory(active_dir, role="active")
    if problems:
        raise RegistrationError("active_invalid", "verify the active directory first", problems=problems)
    current = _existing_manifest(active_dir)
    present = {a["agent_name"] for a in current["agents"]}
    names = sorted(present) if withdraw_all else sorted(set(agents))
    if not names and not withdraw_all:
        raise RegistrationError("nothing_selected", "name an agent with --agent, or use --all")
    unknown = [n for n in names if n not in present and n not in current.get("withdrawn", [])]
    if unknown:
        raise RegistrationError("agent_not_managed", "not an agent of this active directory", agents=unknown)
    manifest = json.loads(json.dumps(current))
    manifest["agents"] = [a for a in current["agents"] if a["agent_name"] not in names]
    manifest["withdrawn"] = sorted(set(current.get("withdrawn", [])) | set(names))
    container_dir = (current.get("server_env") or {}).get("container_dir", CONTAINER_DIR)
    agent_bytes = {a["file"]: (Path(active_dir) / a["file"]).read_bytes() for a in manifest["agents"]}
    files = _active_files(manifest, agent_bytes, container_dir)
    summary = {"active_dir": str(active_dir), "withdrawn_now": [n for n in names if n in present],
               "remaining": [a["agent_name"] for a in manifest["agents"]], "withdrawn": manifest["withdrawn"],
               "server_env": server_env_values(manifest, container_dir)}
    if dry_run:
        return dict(summary, dry_run=True)
    return dict(summary, **write_directory(active_dir, files, manifest),
                next="restart the omnigent service in an approved window (operator step)")


def load_with_omnigent(path, python):
    """Parse one spec with the installed Omnigent's own loader (no server, no env expansion)."""
    code = ("import sys\nfrom pathlib import Path\nfrom omnigent.spec import load\n"
            "s = load(Path(sys.argv[1]), expand_env=False)\n"
            "print(s.name, s.executor.config.get('harness') if isinstance(s.executor.config, dict) else '',"
            " s.executor.model)\n")
    proc = subprocess.run([python, "-I", "-c", code, str(path)], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=60)
    return proc.returncode == 0, (proc.stdout or proc.stderr).strip()[-400:]


# ------------------------------------------------------- session preflight

def check_session(snapshot, discovery, manifest, policy):
    """Verify a picker-launched session before any task or repository context is sent.

    This is a supervised operator check, not a browser safeguard: Omnigent does
    not run it, and nothing stops a user from typing into an unchecked session.
    Checks, fail-closed: the session's agent is a registered pinned agent; its
    host is the policy-pinned Omnigent host of an account that agent was
    registered for (host IDs come from the private hosts file, merged by the
    routing loader); the effective model is the pinned model (Phase 3
    ``verify_session_model``); and no turn has run yet. Returns ``status``
    ``verified``, ``pending`` or ``refused`` with reasons.
    """
    reasons, out = [], {"session_id": (snapshot or {}).get("id") or (snapshot or {}).get("session_id")}
    agents_by_id = {a.get("id"): a for a in (discovery or {}).get("agents") or [] if isinstance(a, dict)}
    agent = agents_by_id.get(snapshot.get("agent_id"))
    registered = {a["agent_name"]: a for a in manifest.get("agents", [])}
    name = agent.get("name") if agent else None
    out["agent_name"] = name
    entry = registered.get(name)
    if entry is None:
        return dict(out, status="refused", reasons=["agent_not_registered_pinned_agent"])
    catalog_entry = entry.get("catalog") or {}
    harness, model = catalog_entry.get("harness") or agent.get("harness"), catalog_entry.get("model")
    out.update(harness=harness, intended_model=model)
    if agent.get("harness") != harness:
        reasons.append("agent_harness_changed_since_registration")
    host_id = snapshot.get("host_id")
    host = next((h for h in policy.get("hosts", []) if h.get("omnigent_host_id") and h["omnigent_host_id"] == host_id),
                None)
    if host is None:
        reasons.append("host_not_pinned_in_policy")
    else:
        out.update(host_name=host["host_name"], linux_account=host.get("linux_account"))
        if host["host_name"] not in entry.get("ready_hosts", []):
            reasons.append("host_not_registered_for_agent")
        seen = next((h for h in (discovery or {}).get("hosts") or [] if h.get("host_id") == host_id), None)
        if seen is None or seen.get("name") != host["host_name"]:
            reasons.append("host_identity_unconfirmed")
    if snapshot.get("model_override") not in (None, model):
        reasons.append("session_model_override_differs")  # e.g. a remembered browser pick
    if any(snapshot.get(k) for k in ("turn_count", "num_turns")) or snapshot.get("llm_model") not in (None, model):
        reasons.append("inference_already_ran")
    if harness not in adapter.MODEL_ASSURANCE:
        reasons.append("harness_not_verifiable")
    if reasons:
        return dict(out, status="refused", reasons=reasons)
    request = {"model_override": model, "labels": {adapter.LABEL_ASSURANCE: adapter.MODEL_ASSURANCE[harness],
                                                   adapter.LABEL_CONTEXT: "0"}}
    model_check = adapter.verify_session_model(dict(snapshot, model_override=snapshot.get("model_override") or model),
                                               request)
    out["model_check"] = model_check
    status = {"verified": "verified", "pending": "pending"}.get(model_check["status"], "refused")
    if status == "refused":
        reasons.append("model_" + model_check["status"])
    return dict(out, status=status, reasons=reasons)


# ---------------------------------------------------------------------- CLI

def _evidence_from_args(args):
    return Evidence(inventories=[read_json(p) for p in args.inventory],
                    provider_status=[read_json(p) for p in args.provider_status],
                    local_health=read_json(args.local_health) if args.local_health else None,
                    acceptance=read_json(args.acceptance) if args.acceptance else None)


def _inputs(args):
    paths = [args.catalog, args.policy, args.providers, *args.inventory, *args.provider_status]
    paths += [p for p in (args.local_health, args.acceptance) if p]
    return {str(p): sha256_bytes(Path(p).read_bytes()) for p in paths}


def readiness_table(plan_doc):
    lines = ["Agent                         Host        Ready  Now      Allowance   Qualification       Reasons"]
    for row in plan_doc["register"] + plan_doc["withheld"]:
        state = "registered" if row in plan_doc["register"] else "withheld: " + ",".join(row["reasons"])
        lines.append(f"{row['agent_name']}  [{row['harness']} {row['model']}]  {state}")
        for h in row["hosts"]:
            f = h["facts"]
            lines.append(f"  {'':28}{h['host']:<12}{'yes' if h['ready'] else 'no':<7}{f.get('available_now'):<9}"
                         f"{str(f.get('allowance', 'unknown')):<12}{str(f.get('qualification', 'not_evaluated')):<20}"
                         f"{','.join(h['reasons'])}")
    return "\n".join(lines)


def build_parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    p.add_argument("--policy", type=Path, default=DEFAULT_POLICY)
    p.add_argument("--providers", type=Path, default=DEFAULT_PROVIDERS)
    sub = p.add_subparsers(dest="command", required=True)
    for name, helptext in (("plan", "JSON plan: registered and withheld agents with per-host reasons"),
                           ("readiness", "human-readable readiness table"),
                           ("render", "write specs and manifest atomically (idempotent, with backup)")):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("--inventory", type=Path, action="append", default=[],
                        help="ai_worker_inventory.py --routing snapshot (repeatable)")
        sp.add_argument("--provider-status", type=Path, action="append", default=[],
                        help="ai_free_providers.py status output from one account (repeatable)")
        sp.add_argument("--local-health", type=Path, help="ai_dell_availability_probe.py --routing-state output")
        sp.add_argument("--acceptance", type=Path, help="operator fresh-session acceptance records")
        sp.add_argument("--max-age", type=int, default=MAX_EVIDENCE_AGE_SECONDS)
        if name == "render":
            sp.add_argument("--out", type=Path, required=True, help="staged directory (never the active one)")
            sp.add_argument("--dry-run", action="store_true")
    sub.add_parser("validate-catalog", help="static catalog checks against policy and provider allowlists")
    vp = sub.add_parser("verify", help="verify a staged or active directory against its manifest")
    vp.add_argument("--dir", type=Path, required=True)
    vp.add_argument("--role", choices=("staged", "active"), help="also require this directory role")
    vp.add_argument("--omnigent-python", help="also parse each spec with this installed Omnigent's loader")
    ep = sub.add_parser("env", help="print the server values an active directory supplies (or a staged one would)")
    ep.add_argument("--dir", type=Path, required=True)
    ep.add_argument("--container-dir", default=CONTAINER_DIR)
    ro = sub.add_parser("roster", help="packaged and operator server agents to keep offered (read-only)")
    ro.add_argument("--discovery", type=Path, required=True, help="ai_worker_omnigent_client.py discover output")
    ap = sub.add_parser("activate", help="promote a verified staged directory into the active directory")
    ap.add_argument("--staged", type=Path, required=True)
    ap.add_argument("--active", type=Path, required=True, help="the directory OMNIGENT_AGENT_SPEC_DIR names")
    ap.add_argument("--roster", type=Path, required=True, help="roster output captured before activation")
    ap.add_argument("--container-dir", default=CONTAINER_DIR)
    ap.add_argument("--dry-run", action="store_true")
    wp = sub.add_parser("withdraw", help="remove managed agents from the active directory, keeping them hidden")
    wp.add_argument("--active", type=Path, required=True)
    wsel = wp.add_mutually_exclusive_group(required=True)
    wsel.add_argument("--agent", action="append", default=[])
    wsel.add_argument("--all", action="store_true", help="withdraw every managed agent (feature rollback)")
    wp.add_argument("--dry-run", action="store_true")
    cp = sub.add_parser("check-session", help="supervised operator check of a picker-launched session before "
                                              "sending any context (not enforced by the browser)")
    cp.add_argument("--dir", type=Path, required=True, help="active agent directory (manifest)")
    cp.add_argument("--session", type=Path, required=True, help="ai_worker_omnigent_client.py session output")
    cp.add_argument("--discovery", type=Path, required=True, help="ai_worker_omnigent_client.py discover output")
    cp.add_argument("--hosts-file", type=Path,
                    help="private JSON mapping host_name to pinned Omnigent host_id (ai_worker_routing.py format)")
    rp = sub.add_parser("rollback", help="restore a previous staged or active directory from its backup")
    rp.add_argument("--dir", type=Path, required=True)
    rp.add_argument("--backup", type=Path, required=True)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.command == "check-session":
            if verify_directory(args.dir):
                raise RegistrationError("dir_invalid", "verify the directory first")
            try:
                # The tracked policy has no host IDs; they live in a private hosts file.
                policy = routing.load_policy(args.policy, args.hosts_file)
            except (OSError, ValueError) as exc:
                raise RegistrationError("policy_invalid", f"cannot load policy or hosts file: {exc}") from None
            result = check_session(read_json(args.session), read_json(args.discovery),
                                   _existing_manifest(args.dir), policy)
            print(json.dumps(result, indent=2))
            return 0 if result["status"] == "verified" else 3
        if args.command == "roster":
            print(json.dumps(roster_from_discovery(read_json(args.discovery)), indent=2))
            return 0
        if args.command == "activate":
            print(json.dumps(activate(args.staged, args.active, read_json(args.roster),
                                      container_dir=args.container_dir, dry_run=args.dry_run), indent=2))
            return 0
        if args.command == "withdraw":
            print(json.dumps(withdraw(args.active, args.agent, withdraw_all=args.all, dry_run=args.dry_run),
                             indent=2))
            return 0
        if args.command in ("verify", "env", "rollback"):
            if args.command == "verify":
                problems = verify_directory(args.dir, role=args.role)
                parsed = []
                if not problems and args.omnigent_python:
                    for agent in _existing_manifest(args.dir)["agents"]:
                        ok, detail = load_with_omnigent(args.dir / agent["file"], args.omnigent_python)
                        parsed.append({"file": agent["file"], "ok": ok, "detail": detail})
                        if not ok:
                            problems.append(f"{agent['file']}: rejected by Omnigent loader")
                print(json.dumps({"valid": not problems, "problems": problems, "parsed": parsed}, indent=2))
                return 0 if not problems else 2
            if args.command == "env":
                if verify_directory(args.dir):
                    raise RegistrationError("dir_invalid", "verify the directory first")
                manifest = _existing_manifest(args.dir)
                if _role(manifest) == "active":
                    # Compose reads these from the active directory's server.env; .env names only the directory.
                    print(f"OMNIGENT_AGENT_SPEC_DIR={os.path.abspath(args.dir)}")
                    for key, value in parse_server_env((Path(args.dir) / SERVER_ENV).read_text()).items():
                        print(f"# {SERVER_ENV}: {key}={value}")
                else:
                    print("# staged directory: the server does not read it; activate it first")
                    print("# OMNIGENT_BUILTIN_AGENT_DIRS=" + env_value(manifest, args.container_dir))
                return 0
            print(json.dumps(rollback(args.dir, args.backup), indent=2))
            return 0
        catalog, policy, providers = read_json(args.catalog), read_json(args.policy), fp.load_catalog(args.providers)
        if args.command == "validate-catalog":
            problems = validate_catalog(catalog, policy, providers)
            print(json.dumps({"valid": not problems, "problems": problems}, indent=2))
            return 0 if not problems else 2
        plan_doc = plan(catalog, policy, providers, _evidence_from_args(args), max_age=args.max_age)
        if args.command == "plan":
            print(json.dumps(plan_doc, indent=2))
            return 0
        if args.command == "readiness":
            print(readiness_table(plan_doc))
            return 0
        if args.out.exists() and _role(_existing_manifest(args.out) or {}) == "active":
            raise RegistrationError("active_directory_refused", "render writes a staged directory; use activate "
                                    "to change the active server configuration", path=str(args.out))
        files = build_files(catalog, plan_doc)
        manifest = manifest_for(files, plan_doc, _inputs(args))
        if args.dry_run:
            print(json.dumps({"dry_run": True, "manifest": manifest,
                              "specs": {n: json.loads(b) for n, b in files.items()}}, indent=2))
            return 0
        result = write_directory(args.out, files, manifest)
        result["role"] = "staged"
        result["next"] = "verify, then activate with a roster; the server reads only the active directory"
        print(json.dumps(result, indent=2))
        return 0
    except RegistrationError as exc:
        print(json.dumps(exc.as_dict(), indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
