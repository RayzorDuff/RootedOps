#!/usr/bin/env python3
"""Trusted issuer of Omnigent session authorizations. Run by the operator as root on the worker host.

The issuer does not accept a description of the workspace or the environment: it inspects them itself (repository
independence, identity and starting revision; the live host daemon's variable names; harness configuration files; the
harness executable). Facts that cannot be observed - billing entitlement, qualification and remaining allowance - come
from an attestation file that only the issuer can write, and are recorded as attestations with their timestamps.
Credential values and login tokens are never read or stored. See docs/operations/omnigent.md.

    issue    create a record (supersedes older active records for the same host and directory)
    issue-campaign  bounded local-model qualification records, only for models observed on the private endpoint
    revoke   withdraw a record
    quota    record exhausted or newly observed allowance
    refresh  re-inspect the environment and configuration; revoke records that drifted
    list     show records
"""

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import sys

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent / "docker" / "omnigent" / "enforcement"))
sys.path.insert(0, str(_HERE))
import rootedops_authz as authz  # noqa: E402
import ai_billing_guard as guard  # noqa: E402

ATTESTATION_KIND = "rootedops.billing_attestation"
MAX_TTL_HOURS = 24
# A verified zero-cost route may use only its own provider's key.
PROVIDER_CREDENTIALS = {"openrouter": "OPENROUTER_API_KEY", "google": "GEMINI_API_KEY", "groq": "GROQ_API_KEY"}
EXECUTABLES = {"claude-native": "claude", "claude-sdk": "claude", "codex-native": "codex", "codex": "codex",
               "opencode-native": "opencode", "antigravity-native": "agy"}


class IssueError(Exception):
    def __init__(self, code, detail):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def require(condition, code, detail):
    if not condition:
        raise IssueError(code, detail)


def stamp(value):
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def test_mode():
    return os.environ.get("ROOTEDOPS_AUTHZ_TEST") == "1"


def require_issuer():
    uid = os.geteuid()
    require(uid in authz.trusted_uids(), "not_issuer", f"run as a trusted issuer (uid {uid} is not one)")
    return uid


# ------------------------------------------------------------------ observation

def git(account, path, *args):
    """git in a worker-controlled repository: as the worker, with hooks, monitors and global config disabled."""
    cmd = ["git", "-C", str(path), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
           "-c", f"safe.directory={path}", *args]
    drop = {}
    if os.geteuid() == 0 and account.pw_uid != 0:
        drop = {"user": account.pw_uid, "group": account.pw_gid, "extra_groups": []}
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False, **drop,
                          env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1",
                               "GIT_CONFIG_GLOBAL": "/dev/null"})
    return proc.returncode, proc.stdout.strip()


def observe_workspace(account, workspace, sessions_root, origin, base, branch):
    real = os.path.realpath(workspace)
    require(real == workspace, "workspace_path_substituted", "give the canonical directory (no symlinks or '..')")
    root = os.path.realpath(sessions_root)
    require(real.startswith(root + os.sep), "workspace_outside_sessions", f"not inside {root}")
    info = os.lstat(real)
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == account.pw_uid, "workspace_owner",
            "the workspace must be a directory owned by the worker account")
    session_dir = Path(root) / Path(real).relative_to(root).parts[0]
    marker = session_dir / "workspace.json"
    require(marker.is_file() and not marker.is_symlink(), "workspace_not_managed",
            "the session was not created by ai_session_workspace.py")
    try:
        state = json.loads(marker.read_text()).get("state")
    except (OSError, ValueError, AttributeError):
        raise IssueError("workspace_not_managed", "unreadable manager record") from None
    require(state not in ("archived", "completed"), "workspace_ineligible", f"the session is {state}")
    dot_git = os.path.join(real, ".git")
    try:
        git_info = os.lstat(dot_git)
    except OSError:
        raise IssueError("not_a_clone", "the launch directory must be a repository checkout") from None
    require(stat.S_ISDIR(git_info.st_mode), "shared_checkout", ".git is a file or link: a linked or shared checkout")
    for name in ("commondir", "objects/info/alternates"):
        require(not os.path.lexists(os.path.join(dot_git, name)), "shared_checkout",
                f"the clone shares objects or metadata ({name})")
    require(not os.path.islink(os.path.join(dot_git, "objects")), "shared_checkout", "objects are linked elsewhere")
    rc, url = git(account, real, "config", "--local", "--get", "remote.origin.url")
    require(rc == 0 and url == origin, "repository_mismatch", "origin is not the authorized repository")
    rc, current = git(account, real, "symbolic-ref", "--short", "HEAD")
    require(rc == 0 and current == branch, "branch_mismatch", f"the checkout is not on {branch}")
    require(len(base) == 40 and git(account, real, "cat-file", "-e", f"{base}^{{commit}}")[0] == 0,
            "base_revision_mismatch", "the full starting revision is not in this clone")
    # A resumed session may be ahead of where it started; it must still descend from it.
    require(git(account, real, "merge-base", "--is-ancestor", base, "HEAD")[0] == 0,
            "base_revision_mismatch", "HEAD does not descend from the authorized starting revision")
    head = git(account, real, "rev-parse", "HEAD")[1]
    return {"git_dir": [git_info.st_dev, git_info.st_ino], "head_at_issue": head}


def observe_daemon(account, pid, proc_root="/proc"):
    """Variable names (and PATH) of the live host daemon. Failure to inspect is never an empty environment."""
    base = Path(proc_root) / str(pid)
    try:
        owner = os.stat(base).st_uid
        cmdline = (base / "cmdline").read_bytes()
        raw = (base / "environ").read_bytes()
    except OSError:
        raise IssueError("environment_unavailable", "cannot inspect the host daemon; nothing is assumed") from None
    require(owner == account.pw_uid, "wrong_account", "that process does not belong to the worker account")
    require(b"omnigent" in cmdline, "wrong_process", "that process is not an Omnigent host daemon")
    require(raw, "environment_unavailable", "the environment is empty or unreadable; nothing is assumed")
    pairs = [entry.partition(b"=") for entry in raw.split(b"\0") if entry]
    names = sorted({k.decode(errors="replace") for k, _, _ in pairs})
    value = lambda key: next((v.decode(errors="replace") for k, _, v in pairs if k == key), "")
    return names, value(b"PATH"), value(b"HOME")


def observe_executable(harness, search_path, explicit=None):
    name = EXECUTABLES.get(harness)
    found = explicit or (name and shutil.which(name, path=search_path or os.defpath))
    require(found and os.path.isfile(found), "harness_unavailable", f"no {name or harness} executable found")
    real = os.path.realpath(found)
    hasher = hashlib.sha256()
    with open(real, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            hasher.update(chunk)
    return {"path": real, "sha256": hasher.hexdigest()}


CAMPAIGN_KIND = "rootedops.dell_campaign"
LOCAL_PROVIDER_ID = "ollama-dell"
MAX_CAMPAIGN_CELLS = 200


def campaign_digest(campaign, cells):
    body = {"endpoint": campaign["endpoint"], "sessions_root": campaign["sessions_root"],
            "cells": [{k: c[k] for k in ("cell_id", "model", "digest", "workspace", "context")} for c in cells]}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


def issue_campaign(args):
    """Bounded qualification grants: one record per pending cell, only for models observed on the local endpoint.
    The campaign file is worker-written and therefore only a request: it cannot name another provider or billing
    route, and the operator confirms the exact list by its digest."""
    require_issuer()
    campaign = json.loads(Path(args.campaign).read_text())
    require(campaign.get("kind") == CAMPAIGN_KIND, "campaign_invalid", f"kind {CAMPAIGN_KIND} required")
    cells = [c for c in campaign["cells"] if c.get("state") == "pending"]
    require(0 < len(cells) <= MAX_CAMPAIGN_CELLS, "campaign_invalid", f"1 to {MAX_CAMPAIGN_CELLS} pending cells")
    base = authz.private_endpoint(campaign["endpoint"])
    observed = {}
    for cell in cells:
        model = cell["model"]
        if model not in observed:
            observed[model] = authz.observe_local_model(base, model)
        require(observed[model] == cell["digest"], "model_changed", f"{model} is not the planned model")
    token = campaign_digest(campaign, cells)
    summary = {"account": args.account, "endpoint": base, "cells": len(cells), "models": observed,
               "ttl_hours": args.ttl_hours, "purpose": authz.QUALIFICATION, "confirm": token}
    if args.confirm != token:
        return dict(summary, issued=0, next="review, then repeat with --confirm " + token)
    issued = []
    now = stamp(authz.utc_now())
    for cell in cells:
        one = argparse.Namespace(**vars(args))
        one.workspace, one.repository, one.origin = cell["workspace"], cell["repository"], cell["origin"]
        one.base_revision, one.branch, one.sessions_root = cell["base_revision"], cell["branch"], campaign["sessions_root"]
        one.session_id = one.supersedes = one.agent_name = one.harness_executable = None
        one.new_session = True
        one.local_provider = {"provider_id": LOCAL_PROVIDER_ID, "base_url": base, "model": cell["model"],
                              "digest": cell["digest"], "context": cell["context"]}
        one.qualification = {"campaign": campaign["campaign_id"], "cell": cell["cell_id"]}
        one.attestation_data = {
            "harness": authz.LOCAL_HARNESS, "model": f"{LOCAL_PROVIDER_ID}/{cell['model']}",
            "provider": LOCAL_PROVIDER_ID, "billing_status": authz.LOCAL_BILLING, "billing_observed_at": now,
            "attested_by": args.attested_by,
            "quota": {"state": "available", "observed_at": now, "max_age_seconds": int(args.ttl_hours * 3600)}}
        record = issue(one)
        issued.append({"cell_id": cell["cell_id"], "authorization_id": record["authorization_id"]})
    return dict(summary, issued=len(issued), records=issued, expires_in_hours=args.ttl_hours)


def read_attestation(path, issuer_uid):
    info = os.lstat(path)
    require(stat.S_ISREG(info.st_mode) and info.st_uid == issuer_uid and not info.st_mode & 0o022,
            "attestation_untrusted", "the attestation must be a file only the issuer can write")
    data = json.loads(Path(path).read_text())
    require(data.get("kind") == ATTESTATION_KIND, "attestation_invalid", f"kind {ATTESTATION_KIND} required")
    for key in ("harness", "model", "provider", "billing_status", "billing_observed_at", "qualified", "attested_by",
                "quota"):
        require(key in data, "attestation_invalid", f"{key} is required")
    require(data["billing_status"] in authz.BILLING_STATUSES, "billing_unverified",
            "only subscription_included or verified_free routes can be authorized")
    require(data["qualified"] is True, "model_not_qualified", "the model is not attested as qualified")
    observed = authz.parse_time(data["billing_observed_at"])
    now = authz.utc_now()
    require(observed and now - authz.BILLING_MAX_AGE <= observed <= now + authz.MAX_SKEW, "billing_stale",
            "billing was not verified in the last 24 hours")
    kind = guard.route_kind(data["model"])
    require(kind != "unrestricted_router", "unrestricted_router", "routers that can choose paid models are refused")
    require(kind != "unspecified", "model_not_pinned", "name an exact model")
    require(kind != "free_only_router" or data["billing_status"] == "verified_free", "billing_unverified",
            "a free-only router must be verified_free")
    return data


# ------------------------------------------------------------------ registry

def write_record(registry, record):
    registry = Path(registry)
    record["digest"] = authz.digest(record)
    target = registry / f"{record['authorization_id']}.json"
    temp = registry / f".{record['authorization_id']}.tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "w") as fh:
        os.fchmod(fh.fileno(), 0o644)
        json.dump(record, fh, indent=1, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(temp, target)


def records(registry):
    return authz.load_registry(registry, authz.trusted_uids())


def set_state(registry, record, state, reason):
    record.update(state=state, state_reason=reason, state_changed_at=stamp(authz.utc_now()))
    write_record(registry, record)


def issue(args):
    uid = require_issuer()
    try:
        account = pwd.getpwnam(args.account)
    except KeyError:
        raise IssueError("wrong_account", "no such Linux account on this host") from None
    require(account.pw_uid not in authz.trusted_uids() or test_mode(), "issuer_is_worker",
            "a development worker account cannot be an issuer")
    home = (test_mode() and os.environ.get("ROOTEDOPS_AUTHZ_TEST_HOME")) or account.pw_dir
    registry = Path(args.registry)
    if not registry.exists():
        registry.mkdir(mode=0o755, parents=True)
    os.chmod(registry, 0o755)
    att = getattr(args, "attestation_data", None) or read_attestation(args.attestation, uid)
    sessions_root = args.sessions_root or os.path.join(account.pw_dir, "omnigent-workspaces", "sessions")
    clone = observe_workspace(account, args.workspace, sessions_root, args.origin, args.base_revision, args.branch)
    names, search_path, daemon_home = observe_daemon(account, args.daemon_pid)
    local = getattr(args, "local_provider", None)
    if local:       # a local session is judged by the HOME the daemon really uses
        require(daemon_home, "environment_unavailable", "the daemon HOME is unknown")
        home = daemon_home
    if att.get("restored_environment"):
        leaked = sorted(n for n in names if n.startswith(guard.PRODUCTION_BILLING_MARKERS))
        require(not leaked, "production_credentials_in_restored_environment", ", ".join(leaked))
    allowed = []
    own = PROVIDER_CREDENTIALS.get(guard.canonical_provider(att["provider"]))
    if own and att["billing_status"] == "verified_free":
        allowed = [own]
    token = att.get("subscription_token_env")
    if token:
        require(token in authz.SUBSCRIPTION_TOKEN_ENV and att["billing_status"] == "subscription_included",
                "attestation_invalid", "only a subscription login token may be allowed, on a subscription route")
        allowed = [token]
    record = {
        "kind": authz.KIND, "schema_version": authz.SCHEMA_VERSION,
        "authorization_id": f"auth-{os.urandom(12).hex()}", "state": "active",
        "host": {"host_id": args.host_id, "host_name": args.host_name}, "linux_account": args.account,
        "uid": account.pw_uid, "home": home, "workspace": args.workspace,
        "repository": {"name": args.repository, "origin": args.origin}, "base_revision": args.base_revision,
        "branch": args.branch, "clone": clone, "session_id": args.session_id,
        "credential_env_names_allowed": allowed,
    }
    check = {"credential_env_names_allowed": allowed}
    try:
        authz.check_environment(check, names)
        authz.check_provider_config(check, home=home, workspace=args.workspace, owner_uid=account.pw_uid)
        if local:
            authz.check_local_isolation(home=home, workspace=args.workspace)
    except authz.Refused as exc:
        raise IssueError(exc.code, exc.message) from None
    now = authz.utc_now()
    present = sorted(n for n in names if n.removeprefix("OMNIGENT_") in authz.METERED_ENV)
    quota = dict(att["quota"])
    require(quota.get("state") in ("available", "bounded_manual"), "quota_exhausted" if quota.get("state") ==
            "exhausted" else "quota_unknown", "allowance is not observed as available")
    require(0 < args.ttl_hours <= MAX_TTL_HOURS, "ttl_invalid", f"at most {MAX_TTL_HOURS} hours")
    record.update(
        issued_at=stamp(now), expires_at=stamp(now + dt.timedelta(hours=args.ttl_hours)),
        issuer={"uid": uid, "tool": "ai_session_authorize", "attested_by": att["attested_by"]},
        environment={"status": "verified_present" if present else "verified_absent", "metered_names": present,
                     "observed_at": stamp(now), "daemon_pid": args.daemon_pid},
        executable=observe_executable(att["harness"], search_path, args.harness_executable),
        routes=[{"harness": att["harness"], "model": att["model"], "agent_name": args.agent_name,
                 "provider": att["provider"], "billing_status": att["billing_status"], "qualified": True,
                 "billing_observed_at": att["billing_observed_at"], "source": "issuer_attestation"}],
        quota=quota, supersedes=None,
    )
    if local:
        record.update(local_provider=local, purpose=authz.QUALIFICATION, qualification=args.qualification)
        record["routes"][0].update(qualified=False, source="issuer_observation")
    try:
        authz.check_current(record, now=now)
    except authz.Refused as exc:
        raise IssueError(exc.code, exc.message) from None
    superseded, continues = [], set()
    for old in records(registry):
        same_place = (old.get("workspace") == args.workspace and (old.get("host") or {}).get("host_id") == args.host_id)
        if same_place and not args.new_session:
            continues.update([old["authorization_id"], *(old.get("continues") or [])])
        if old["state"] == "active" and (same_place or old["authorization_id"] == args.supersedes):
            superseded.append(old)
    require(not args.supersedes or any(o["authorization_id"] == args.supersedes for o in superseded),
            "supersedes_unknown", "the record to supersede is not active in this registry")
    record["supersedes"] = [o["authorization_id"] for o in superseded] or None
    record["continues"] = sorted(continues)
    for old in superseded:
        set_state(registry, old, "superseded", f"replaced by {record['authorization_id']}")
    write_record(registry, record)
    return record


def revoke(args):
    require_issuer()
    for record in records(args.registry):
        if record["authorization_id"] == args.id:
            set_state(args.registry, record, args.state, args.reason)
            return record
    raise IssueError("unknown_authorization", args.id)


def quota(args):
    require_issuer()
    for record in records(args.registry):
        if record["authorization_id"] == args.id:
            record["quota"] = {"state": args.state, "observed_at": stamp(authz.utc_now()),
                               "max_age_seconds": args.max_age_seconds}
            write_record(args.registry, record)
            return record
    raise IssueError("unknown_authorization", args.id)


def refresh(args):
    """Revoke active records whose daemon environment or harness configuration no longer matches."""
    require_issuer()
    results = []
    for record in records(args.registry):
        if record["state"] != "active":
            continue
        try:
            account = pwd.getpwnam(record["linux_account"])
            names, search_path, _ = observe_daemon(account, record["environment"]["daemon_pid"])
            authz.check_environment(record, names)
            authz.check_provider_config(record, home=record["home"], workspace=record["workspace"],
                                        owner_uid=account.pw_uid)
            authz.check_clone(record, record["workspace"])
            authz.check_executable(record, search_path=search_path)
            if record.get("local_provider"):
                authz.check_local_isolation(home=record["home"], workspace=record["workspace"])
                authz.check_local_provider(record)
            authz.check_current(record)
            results.append({"authorization_id": record["authorization_id"], "result": "unchanged"})
        except (IssueError, authz.Refused, KeyError) as exc:
            code = getattr(exc, "code", "wrong_account")
            set_state(args.registry, record, "revoked", f"refresh: {code}")
            results.append({"authorization_id": record["authorization_id"], "result": "revoked", "reason": code})
    return {"records": results}


def build_parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--registry", default=authz.DEFAULT_REGISTRY)
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("issue")
    for name in ("account", "host-id", "host-name", "workspace", "repository", "origin", "base-revision", "branch",
                 "attestation"):
        i.add_argument(f"--{name}", required=True)
    i.add_argument("--daemon-pid", type=int, required=True, help="PID of the account's running 'omnigent host' daemon")
    i.add_argument("--agent-name", help="restrict to this agent")
    i.add_argument("--session-id", help="pin to an existing session (resume, fork replacement or recovery)")
    i.add_argument("--new-session", action="store_true",
                   help="let a different session use a directory an earlier session used")
    i.add_argument("--supersedes", help="authorization withdrawn by this one (transfer or recovery)")
    i.add_argument("--sessions-root")
    i.add_argument("--harness-executable")
    i.add_argument("--ttl-hours", type=float, default=8)
    r = sub.add_parser("revoke")
    r.add_argument("id")
    r.add_argument("--reason", required=True)
    r.add_argument("--state", choices=("revoked", "archived"), default="revoked")
    q = sub.add_parser("quota")
    q.add_argument("id")
    q.add_argument("--state", choices=("available", "exhausted", "unknown"), required=True)
    q.add_argument("--max-age-seconds", type=int, default=8 * 3600)
    c = sub.add_parser("issue-campaign", help="bounded local-model qualification records, one per pending cell")
    for name in ("campaign", "account", "host-id", "host-name", "attested-by"):
        c.add_argument(f"--{name}", required=True)
    c.add_argument("--daemon-pid", type=int, required=True)
    c.add_argument("--ttl-hours", type=float, default=16)
    c.add_argument("--confirm", help="the digest printed by the first run")
    sub.add_parser("refresh")
    sub.add_parser("list")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "list":
            out = [{k: r.get(k) for k in ("authorization_id", "state", "linux_account", "workspace", "session_id",
                                          "expires_at", "routes", "quota")} for r in records(args.registry)]
        else:
            out = {"issue": issue, "issue-campaign": issue_campaign, "revoke": revoke, "quota": quota, "refresh": refresh}[args.cmd](args)
        print(json.dumps(out, indent=2, sort_keys=True))
        return 0
    except (IssueError, authz.Refused) as exc:
        print(json.dumps({"ok": False, "error": exc.code, "detail": getattr(exc, "detail", None) or str(exc)}))
        return 5
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"ok": False, "error": "internal_error", "type": type(exc).__name__}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
