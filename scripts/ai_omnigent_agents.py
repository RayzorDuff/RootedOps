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

An agent is rendered only when its model is pinned, the harness honours a spec
model, and at least one host has fresh passing evidence. Authentication is not
qualification, unknown allowance is reported as unknown, and nothing here
performs inference, contacts Omnigent or changes a provider. Rendering is
idempotent, keeps a private backup of the previous directory and refuses to
overwrite files it does not manage.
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
CONTAINER_DIR = "/etc/omnigent/agents"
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
        if entry.get("model") is None:
            blockers.append("model_not_pinned")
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
    return {
        "kind": MANIFEST_KIND,
        "schema_version": 1,
        "omnigent_version": "0.24.0",
        "agents": [{"agent_name": n[:-5], "file": n, "sha256": sha256_bytes(b),
                    "catalog": {k: json.loads(b)["executor"][k] for k in ("harness", "model")},
                    "ready_hosts": next(r["ready_hosts"] for r in plan_doc["register"] if r["agent_name"] == n[:-5])}
                   for n, b in sorted(files.items())],
        "withheld": [{"agent_name": w["agent_name"], "reasons": w["reasons"]} for w in plan_doc["withheld"]],
        "inputs": inputs,
    }


def _existing_manifest(out_dir):
    path = out_dir / MANIFEST
    if not path.exists():
        return None
    data = read_json(path)
    if not isinstance(data, dict) or data.get("kind") != MANIFEST_KIND:
        raise RegistrationError("foreign_directory", "the output directory holds a foreign manifest")
    return data


def _check_managed(out_dir, manifest):
    if not out_dir.exists():
        return
    if out_dir.is_symlink() or not out_dir.is_dir():
        raise RegistrationError("output_invalid", "output must be a real directory", path=str(out_dir))
    managed = {MANIFEST} | {a["file"] for a in (manifest or {}).get("agents", [])}
    foreign = sorted(p.name for p in out_dir.iterdir() if p.name not in managed)
    if foreign:
        raise RegistrationError("unmanaged_files", "refusing to replace files this tool did not write",
                                files=foreign)


def write_directory(out_dir, files, manifest, *, backup_root=None):
    """Atomically replace *out_dir*; returns the backup path (or None if unchanged)."""
    out_dir = Path(os.path.abspath(out_dir))
    previous = _existing_manifest(out_dir)
    _check_managed(out_dir, previous)
    if previous is not None and [(a["file"], a["sha256"]) for a in previous["agents"]] == \
            [(a["file"], a["sha256"]) for a in manifest["agents"]]:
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


def verify_directory(out_dir):
    """Check a rendered directory against its manifest. Returns a list of problems."""
    out_dir = Path(out_dir)
    manifest = _existing_manifest(out_dir)
    if manifest is None:
        return ["manifest_missing"]
    problems = []
    for agent in manifest["agents"]:
        path = out_dir / agent["file"]
        if path.is_symlink() or not path.is_file():
            problems.append(f"{agent['file']}: missing")
            continue
        if sha256_bytes(path.read_bytes()) != agent["sha256"]:
            problems.append(f"{agent['file']}: content differs from manifest")
        if stat.S_IMODE(path.stat().st_mode) & 0o022:
            problems.append(f"{agent['file']}: writable by group or others")
    try:
        _check_managed(out_dir, manifest)
    except RegistrationError as exc:
        problems.append(f"{exc.code}: {exc.facts.get('files')}")
    return problems


def rollback(out_dir, backup):
    out_dir, backup = Path(os.path.abspath(out_dir)), Path(os.path.abspath(backup))
    if verify_directory(backup):
        raise RegistrationError("backup_invalid", "backup does not verify", problems=verify_directory(backup))
    manifest = _existing_manifest(out_dir)
    _check_managed(out_dir, manifest)
    files = {a["file"]: (backup / a["file"]).read_bytes() for a in _existing_manifest(backup)["agents"]}
    return write_directory(out_dir, files, _existing_manifest(backup))


def env_value(manifest, container_dir=CONTAINER_DIR):
    return os.pathsep.join(f"{container_dir.rstrip('/')}/{a['file']}" for a in manifest["agents"])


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

    Checks, fail-closed: the session's agent is a registered pinned agent; its
    host is the policy-pinned Omnigent host of an account that agent was
    registered for; the effective model is the pinned model (Phase 3
    ``verify_session_model``); and no turn has run yet. Returns
    ``status`` ``verified``, ``pending`` or ``refused`` with reasons.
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
            sp.add_argument("--out", type=Path, required=True)
            sp.add_argument("--dry-run", action="store_true")
    sub.add_parser("validate-catalog", help="static catalog checks against policy and provider allowlists")
    vp = sub.add_parser("verify", help="verify a rendered directory against its manifest")
    vp.add_argument("--dir", type=Path, required=True)
    vp.add_argument("--omnigent-python", help="also parse each spec with this installed Omnigent's loader")
    ep = sub.add_parser("env", help="print the OMNIGENT_BUILTIN_AGENT_DIRS value for a rendered directory")
    ep.add_argument("--dir", type=Path, required=True)
    ep.add_argument("--container-dir", default=CONTAINER_DIR)
    cp = sub.add_parser("check-session", help="verify a picker-launched session before sending any context")
    cp.add_argument("--dir", type=Path, required=True, help="rendered agent directory (manifest)")
    cp.add_argument("--session", type=Path, required=True, help="ai_worker_omnigent_client.py session output")
    cp.add_argument("--discovery", type=Path, required=True, help="ai_worker_omnigent_client.py discover output")
    rp = sub.add_parser("rollback", help="restore a previous rendered directory")
    rp.add_argument("--dir", type=Path, required=True)
    rp.add_argument("--backup", type=Path, required=True)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.command == "check-session":
            if verify_directory(args.dir):
                raise RegistrationError("dir_invalid", "verify the directory first")
            result = check_session(read_json(args.session), read_json(args.discovery),
                                   _existing_manifest(args.dir), read_json(args.policy))
            print(json.dumps(result, indent=2))
            return 0 if result["status"] == "verified" else 3
        if args.command in ("verify", "env", "rollback"):
            if args.command == "verify":
                problems = verify_directory(args.dir)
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
                print("OMNIGENT_BUILTIN_AGENT_DIRS=" + env_value(_existing_manifest(args.dir), args.container_dir))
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
        files = build_files(catalog, plan_doc)
        manifest = manifest_for(files, plan_doc, _inputs(args))
        if args.dry_run:
            print(json.dumps({"dry_run": True, "manifest": manifest,
                              "specs": {n: json.loads(b) for n, b in files.items()}}, indent=2))
            return 0
        result = write_directory(args.out, files, manifest)
        result["env"] = "OMNIGENT_BUILTIN_AGENT_DIRS=" + env_value(manifest)
        result["next"] = "server restart required for Omnigent to seed changed agents (operator step)"
        print(json.dumps(result, indent=2))
        return 0
    except RegistrationError as exc:
        print(json.dumps(exc.as_dict(), indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
