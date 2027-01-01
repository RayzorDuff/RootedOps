#!/usr/bin/env python3
"""Repeatable, fail-closed Omnigent rollout: plan, apply, verify, rollback, recover, restore-check.

Run as the repository operator (never root) from a checkout at the exact approved revision.
Only the ``omnigent`` application service is recreated, and only when its effective
configuration or the managed agent set changed. ``omnigent-postgres`` is created only on a first
install, or recreated only with ``--allow-postgres-recreate``. No other Compose service is named,
restarted, pruned, or removed, and no orphan cleanup is requested.

Consistency: a database dump and an ``/data`` copy taken while the application runs are not one
recovery point. ``apply`` therefore stops only ``omnigent`` (the sole writer), takes both copies
from the quiesced pair, verifies them, and only then changes anything. Backups are labelled with
how consistent they are.

Rollback is *configuration* rollback: it reverts the managed ``.env`` key and the managed agent
directory to what the receipt recorded and recreates only ``omnigent``. It never restores a
database. Database restoration is a separate, isolated check (``restore-check``) that restores into
a throwaway network-less PostgreSQL container and compares conversation identities; replacing live
data with a backup is deliberately not automated here.

Private state (mode 0600/0700, outside Git): lock, journal, backups, receipts. Receipts contain no
secret values.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request

_HERE = Path(__file__).resolve().parent
ROOT = _HERE.parent
SCHEMA_VERSION = 1
CONFIG_KIND = "rootedops.omnigent_rollout_config"
RECEIPT_KIND = "rootedops.omnigent_rollout_receipt"
BACKUP_KIND = "rootedops.omnigent_component_backup"
SERVICES = ("omnigent-postgres", "omnigent")
APP, DB = "omnigent", "omnigent-postgres"
MANAGED_ENV_KEY = "OMNIGENT_AGENT_SPEC_DIR"
TRACKED_ENV_KEYS = ("OMNIGENT_SERVER_IMAGE", "OMNIGENT_POSTGRES_IMAGE", MANAGED_ENV_KEY)  # non-secret
PHASES = ("started", "backup_done", "agents_staged", "agents_activated", "env_updated", "recreated", "verified")
FULL_SHA = re.compile(r"[0-9a-f]{40}")
CONV_IDS_SQL = "SELECT id FROM conversations ORDER BY id"
AGENT_NAMES_SQL = "SELECT name FROM agents ORDER BY name"
EXIT = {"ok": 0, "failed": 1, "usage": 2, "locked": 3, "interrupted": 4, "refused": 5}


class RolloutError(Exception):
    def __init__(self, code, detail, **facts):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.facts = code, detail, facts


def require(cond, code, detail, **facts):
    if not cond:
        raise RolloutError(code, detail, **facts)


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso(when=None):
    return (when or now()).isoformat().replace("+00:00", "Z")


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_digest(obj):
    return sha256_bytes(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode())


def seal(doc):
    doc.pop("digest", None)
    doc["digest"] = canonical_digest(doc)
    return doc


def check_seal(doc, what):
    body = {k: v for k, v in doc.items() if k != "digest"}
    require(doc.get("digest") == canonical_digest(body), "record_tampered", f"{what} does not match its digest")
    return doc


def write_private_json(path, data):
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def private_dir(path):
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not path.is_symlink() and path.stat().st_uid == os.geteuid(), "state_unsafe",
            "state directory must be a real directory owned by the operator", path=str(path))
    os.chmod(path, 0o700)
    return path


def _load_module(name, filename):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _HERE / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ config

class Config:
    def __init__(self, path, repo_root=None):
        self.path = Path(path)
        info = self.path.lstat() if self.path.exists() else None
        require(info is not None and not self.path.is_symlink(), "config_missing", "rollout config not found",
                path=str(path))
        require(info.st_uid == os.geteuid() and (info.st_mode & 0o077) == 0, "config_unsafe",
                "rollout config must be owned by the operator with mode 0600")
        data = json.loads(self.path.read_text())
        require(data.get("kind") == CONFIG_KIND and data.get("schema_version") == SCHEMA_VERSION, "config_invalid",
                f"config kind must be {CONFIG_KIND} schema {SCHEMA_VERSION}")
        self.data = data
        self.repo = Path(repo_root or data.get("repo_root") or ROOT).resolve()
        self.project = data.get("compose_project")
        require(isinstance(self.project, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", self.project or ""),
                "config_invalid", "compose_project is required (lowercase letters, digits, '-' and '_')")
        self.docker = list(data.get("docker") or ["sudo", "-n", "docker"])
        self.env_file = Path(data.get("env_file") or self.repo / ".env")
        self.compose_file = Path(data.get("compose_file") or self.repo / "docker" / "docker-compose.yml")
        # Private overrides (for example a test-only TLS trust file) are listed explicitly, never discovered.
        self.compose_overrides = [Path(x) for x in data.get("compose_override_files", [])]
        self.state = Path(data.get("state_dir") or Path.home() / ".local/state/rootedops/omnigent-rollout")
        self.health_url = data.get("health_url")  # derived from .env when absent
        self.auth_path = data.get("auth_probe_path", "/v1/sessions")
        self.health_timeout = float(data.get("health_timeout_seconds", 120))
        self.min_free_margin = int(data.get("min_free_margin_bytes", 2 * 1024 ** 3))
        self.headroom = float(data.get("backup_headroom_factor", 2.0))
        self.agents = data.get("agents")  # None disables managed-agent handling
        self.token_file = data.get("operator_token_file")
        self.require_discovery = bool(data.get("require_discovery", False))
        self.pg_image_env = "OMNIGENT_POSTGRES_IMAGE"


# ---------------------------------------------------------------- docker

class Docker:
    def __init__(self, cfg):
        self.cfg = cfg

    def run(self, *args, input_=None, check=True, timeout=600, stdout=None):
        cmd = [*self.cfg.docker, *args]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("OMNIGENT_", "COMPOSE_", "DOCKER_"))}
        try:
            proc = subprocess.run(cmd, input=input_, stdout=stdout or subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=timeout, env=env, check=False)
        except subprocess.TimeoutExpired:
            raise RolloutError("docker_timeout", "docker command timed out", command=" ".join(args[:3])) from None
        if check and proc.returncode:
            raise RolloutError("docker_failed", "docker command failed", command=" ".join(args[:3]),
                               stderr=_scrub((proc.stderr or b"").decode(errors="replace"))[-500:])
        return proc

    def compose(self, *args, **kw):
        files = [x for f in (self.cfg.compose_file, *self.cfg.compose_overrides) for x in ("-f", str(f))]
        base = ["compose", "--project-name", self.cfg.project, "--env-file", str(self.cfg.env_file),
                *files, "--profile", "omnigent"]
        return self.run(*base, *args, **kw)

    def inspect(self, name):
        proc = self.run("inspect", name, check=False)
        if proc.returncode:
            return None
        data = json.loads(proc.stdout.decode())
        return data[0] if data else None

    def image_id(self, ref):
        proc = self.run("image", "inspect", "--format", "{{.Id}}", ref, check=False)
        return proc.stdout.decode().strip() if proc.returncode == 0 else None

    def psql(self, sql, check=True):
        proc = self.run("exec", DB, "psql", "-U", "omnigent", "-d", "omnigent", "-Atc", sql, check=check)
        return proc if not check else proc.stdout.decode()


def _scrub(text):
    text = re.sub(r"(?i)(://)[^/@\s]+@", r"\1***@", text)
    return re.sub(r"(?i)((?:password|secret|token|key)[A-Za-z_]*[=:]\s*)\S+", r"\1***", text)


def container_state(info):
    if info is None:
        return {"present": False}
    state = info.get("State") or {}
    labels = (info.get("Config") or {}).get("Labels") or {}
    return {"present": True, "id": info.get("Id", "")[:12], "status": state.get("Status"),
            "health": (state.get("Health") or {}).get("Status"), "image_id": info.get("Image"),
            "image_ref": (info.get("Config") or {}).get("Image"),
            "config_hash": labels.get("com.docker.compose.config-hash"),
            "project": labels.get("com.docker.compose.project"), "started_at": state.get("StartedAt")}


# --------------------------------------------------------------- env file

def read_env(path):
    path = Path(path)
    require(path.exists() and not path.is_symlink(), "env_missing", "private .env is missing or a symlink")
    info = path.lstat()
    require(info.st_uid == os.geteuid() and (info.st_mode & 0o777) == 0o600, "env_unsafe",
            ".env must be owned by the operator with mode 0600")
    values = {}
    for line in path.read_text().splitlines():
        m = re.fullmatch(r"([A-Z0-9_]+)=(.*)", line)
        if m:
            v = m.group(2).strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            values[m.group(1)] = v
    return values


def set_env_key(path, key, value):
    """Replace or append exactly one KEY=value line, preserving every other byte and the file mode."""
    path = Path(path)
    text = path.read_text()
    lines = text.splitlines(keepends=True)
    out, hit = [], False
    for line in lines:
        if re.match(rf"{re.escape(key)}=", line):
            if not hit:
                out.append(f"{key}={value}\n")
            hit = True
        else:
            out.append(line)
    if not hit:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(f"{key}={value}\n")
    tmp = path.with_name(f".{path.name}.rollout.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write("".join(out))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def omnigent_env(values):
    return {k: v for k, v in values.items() if k.startswith("OMNIGENT_")}


def env_fingerprint(values):
    """Non-secret summary: tracked keys by value, every other key by presence only."""
    return {"tracked": {k: values.get(k) for k in TRACKED_ENV_KEYS},
            "other_keys": sorted(k for k in values if k not in TRACKED_ENV_KEYS),
            "digest": canonical_digest(values)}


# ------------------------------------------------------------------ state

class Rollout:
    def __init__(self, cfg, *, fault=None):
        self.cfg = cfg
        self.dk = Docker(cfg)
        self.fault = fault  # (phase, "raise"|"kill")
        # Paths only: read-only commands (plan, verify) must not create anything. Mutating commands call
        # ensure_state() first.
        self.state = Path(cfg.state)
        self.receipts = self.state / "receipts"
        self.backups = self.state / "backups"
        self.agents_mod = _load_module("ai_omnigent_agents", "ai_omnigent_agents.py") if cfg.agents else None

    # ---- repository / revision
    def git(self, *args):
        proc = subprocess.run(["git", *args], cwd=self.cfg.repo, capture_output=True, text=True, check=False)
        return proc.returncode, proc.stdout.strip()

    def source(self, approved_sha):
        rc, head = self.git("rev-parse", "HEAD")
        require(rc == 0 and FULL_SHA.fullmatch(head), "not_a_checkout", "cannot read the checkout revision")
        rc, dirty = self.git("status", "--porcelain", "--untracked-files=no")
        require(rc == 0 and not dirty, "tracked_tree_dirty", "tracked files differ from the checked-out revision")
        if approved_sha is not None:
            require(FULL_SHA.fullmatch(approved_sha), "approved_sha_invalid", "give the full 40-character revision")
            require(head == approved_sha, "revision_mismatch", "the checkout is not the approved revision",
                    checkout=head, approved=approved_sha)
        script = Path(__file__).resolve()
        return {"revision": head, "approved": approved_sha, "script_sha256": sha256_file(script),
                "wrapper_sha256": sha256_file(_HERE / "omnigent_rollout.sh") if (_HERE / "omnigent_rollout.sh").exists()
                else None}

    # ---- faults (tests and failure acceptance only)
    def checkpoint(self, phase):
        if self.fault and self.fault[0] == phase:
            if self.fault[1] == "kill":
                os._exit(137)
            raise RolloutError("injected_fault", f"fault injected after phase {phase}")

    def ensure_state(self):
        private_dir(self.state)
        private_dir(self.receipts)
        private_dir(self.backups)

    # ---- journal / lock
    @property
    def journal_path(self):
        return self.state / "journal.json"

    def journal(self):
        if not self.journal_path.exists():
            return None
        return json.loads(self.journal_path.read_text())

    def write_journal(self, doc):
        write_private_json(self.journal_path, doc)

    @contextlib.contextmanager
    def lock(self):
        self.ensure_state()
        fd = os.open(self.state / "rollout.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RolloutError("rollout_locked", "another rollout is active") from None
            yield
        finally:
            os.close(fd)

    # ---- observation
    def desired(self):
        env = read_env(self.cfg.env_file)
        refs = {"omnigent": env.get("OMNIGENT_SERVER_IMAGE"), "omnigent-postgres": env.get("OMNIGENT_POSTGRES_IMAGE")}
        return env, refs

    def config_check(self):
        """Repository validator, then Compose's own interpolation for exactly the Omnigent services."""
        checker = _load_module("check_omnigent_config", "check_omnigent_config.py")
        env = read_env(self.cfg.env_file)
        try:
            checker.validate(env)
        except ValueError as exc:
            raise RolloutError("config_invalid", str(exc)) from None
        self.dk.compose("config", "--quiet")
        return env

    def desired_hashes(self):
        proc = self.dk.compose("config", "--hash", ",".join(SERVICES))
        out = {}
        for line in proc.stdout.decode().splitlines():
            parts = line.split()
            if len(parts) == 2:
                out[parts[0]] = parts[1]
        require(set(out) >= set(SERVICES), "hash_unavailable", "Compose did not report service config hashes")
        return out

    def service_current(self, svc, state, hashes):
        """Is this container the one built from the current configuration?

        A container made by plain ``compose up`` carries a label equal to ``config --hash``. One made with
        ``--no-deps`` (this tool's recreate, and the documented upgrade command) carries a different label for a
        service with dependencies, so it is also current when it is the exact container recorded by the last
        successful apply and the configuration hash recorded then still equals the current one.
        """
        if not state.get("present"):
            return False
        if state.get("config_hash") == hashes[svc]:
            return True
        applied = self.applied() or {}
        return (applied.get("hashes", {}).get(svc) == hashes[svc]
                and applied.get("containers", {}).get(svc) == state.get("id"))

    def observe(self):
        return {name: container_state(self.dk.inspect(name)) for name in SERVICES}

    def conversations(self):
        """Conversation identities, or None if the database cannot be read. A database whose schema has not
        been created yet (an install that never finished starting) holds no conversations."""
        probe = self.dk.psql("SELECT to_regclass('public.conversations') IS NOT NULL", check=False)
        if probe.returncode:
            return None
        if probe.stdout.decode().strip() != "t":
            return {"count": 0, "ids": [], "digest": canonical_digest([]), "schema": "absent"}
        proc = self.dk.psql(CONV_IDS_SQL, check=False)
        if proc.returncode:
            return None
        ids = [x for x in proc.stdout.decode().splitlines() if x]
        return {"count": len(ids), "ids": ids, "digest": canonical_digest(ids)}

    def wait_database(self, timeout=90):
        deadline = time.monotonic() + timeout
        while self.dk.psql("SELECT 1", check=False).returncode:
            if time.monotonic() >= deadline:  # diagnostics are gathered only on failure
                raise RolloutError("database_not_ready", "omnigent-postgres did not accept queries",
                                   log_tail=self.log_tail(service=DB))
            time.sleep(min(1.0, max(0.02, timeout / 50)))

    def log_tail(self, lines=12, service=APP):
        """Last log lines of the application container for diagnosis, scrubbed of credential-like text."""
        proc = self.dk.run("logs", "--tail", str(lines), service, check=False)
        text = (proc.stdout + proc.stderr).decode(errors="replace")
        return [_scrub(line)[:300] for line in text.splitlines()[-lines:]]

    def agent_names(self):
        proc = self.dk.psql(AGENT_NAMES_SQL, check=False)
        return None if proc.returncode else [x for x in proc.stdout.decode().splitlines() if x]

    def agents_state(self):
        if not self.cfg.agents:
            return None
        active = Path(self.cfg.agents["active"])
        if not active.exists():
            return {"active": str(active), "present": False}
        problems = self.agents_mod.verify_directory(active, role="active")
        man = self.agents_mod._existing_manifest(active)
        return {"active": str(active), "present": True, "problems": problems,
                "manifest_sha256": sha256_file(active / "manifest.json") if (active / "manifest.json").exists() else None,
                "agents": [a["agent_name"] for a in (man or {}).get("agents", [])]}

    def mounts_enforcement(self):
        return any("omnigent/enforcement" in f.read_text() for f in self.cfg.compose_overrides if f.is_file())

    # ---- tracked, non-secret source that the server container reads through a bind mount (#379)
    def mounted_source(self):
        """Tracked files and their directories that the container must be able to read."""
        trees = (["docker/omnigent/enforcement"] if self.mounts_enforcement() else []) + \
            ([] if self.cfg.agents else ["docker/omnigent-agents-none"])
        found = []
        for tree in trees:
            rc, names = self.git("ls-files", "--", tree)
            require(rc == 0, "not_a_checkout", "cannot list the mounted source")
            for name in names.split():
                path = self.cfg.repo / name
                if path.is_symlink() or not path.is_file():
                    continue
                found.append(path)
                for parent in path.parents:
                    found.append(parent)
                    if parent == self.cfg.repo / tree:
                        break
        return sorted(set(found))

    def private_source(self):
        """Those an unrelated user cannot read, as after a checkout made under ``umask 077``."""
        return [p for p in self.mounted_source()
                if p.stat().st_mode & (0o005 if p.is_dir() else 0o004) != (0o005 if p.is_dir() else 0o004)]

    def open_source(self):
        """Add read (and directory search) permission to tracked mounted source only. Never adds write."""
        for path in self.private_source():
            path.chmod(path.stat().st_mode & 0o7777 | (0o555 if path.is_dir() else 0o444))

    def check_container_reads_source(self):
        """Read the mounted code inside the running server as a user with no special access to it."""
        if not self.mounts_enforcement():
            return
        root = self.cfg.repo / "docker" / "omnigent" / "enforcement"
        inside = ["/opt/rootedops/enforcement/" + p.relative_to(root).as_posix()
                  for p in self.mounted_source() if p.is_file() and p.is_relative_to(root)]
        if not inside:
            return
        done = self.dk.run("exec", "--user", "65534:65534", APP, "sh", "-c",
                           'for f; do test -r "$f" || { echo "$f"; exit 1; }; done', "sh", *inside, check=False)
        require(done.returncode == 0, "mounted_source_unreadable",
                "the server container cannot read the mounted RootedOps code",
                first=_scrub(done.stdout.decode(errors="replace").strip())[:200])

    def code_digest(self):
        """Digest of repository code mounted into the server by the configured overrides; None when none is."""
        if not self.mounts_enforcement():
            return None
        root = self.cfg.repo / "docker" / "omnigent" / "enforcement"
        return canonical_digest({p.name: sha256_file(p) for p in sorted(root.glob("*.py"))})

    def applied(self):
        p = self.state / "applied.json"
        return json.loads(p.read_text()) if p.exists() else None

    @property
    def snapshot_path(self):
        return self.state / "applied-env.private"  # secret-bearing; mode 0600; never copied into receipts

    def load_snapshot(self):
        return json.loads(self.snapshot_path.read_text()) if self.snapshot_path.exists() else None

    def save_snapshot(self):
        write_private_json(self.snapshot_path, omnigent_env(read_env(self.cfg.env_file)))

    def rollback_data_path(self, rid):
        return private_dir(self.state / "rollback-data") / f"{rid}.json"

    def revert_to_snapshot(self, env_start, env_prev, info):
        """Revert OMNIGENT_* keys the operator edited before this apply back to the last applied values,
        but only where .env still holds what the apply started with (never overwrite a newer edit)."""
        if env_prev is None:
            info["steps"].append("no earlier applied snapshot; only tracked keys can be reverted")
            return
        now_env = read_env(self.cfg.env_file)
        for key in sorted(set(env_prev) | set(env_start)):
            if key not in env_prev or env_start.get(key) == env_prev.get(key):
                continue
            if now_env.get(key) == env_start.get(key):
                set_env_key(self.cfg.env_file, key, env_prev[key])
                info["steps"].append(f"reverted {key} to the last applied value")
            else:
                info["steps"].append(f"left {key}: changed since the rollout started")
                info.setdefault("conflicts", []).append(key)

    # ---- agents
    def evidence(self):
        a = self.cfg.agents
        ev = a.get("evidence") or {}
        rj = self.agents_mod.read_json
        return self.agents_mod.Evidence(
            inventories=[rj(p) for p in ev.get("inventory", [])],
            provider_status=[rj(p) for p in ev.get("provider_status", [])],
            local_health=rj(ev["local_health"]) if ev.get("local_health") else None,
            acceptance=rj(ev["acceptance"]) if ev.get("acceptance") else None)

    def agent_plan(self):
        """Render plan from current evidence. Missing or stale evidence for a required agent fails closed."""
        if not self.cfg.agents:
            return None
        m = self.agents_mod
        a = self.cfg.agents
        try:
            catalog, policy, providers = m.read_json(m.DEFAULT_CATALOG), m.read_json(m.DEFAULT_POLICY), \
                m.fp.load_catalog(m.DEFAULT_PROVIDERS)
            plan = m.plan(catalog, policy, providers, self.evidence(), now=now(),
                          max_age=int(a.get("max_age_seconds", m.MAX_EVIDENCE_AGE_SECONDS)))
        except (m.RegistrationError, OSError, ValueError) as exc:
            raise RolloutError("agent_evidence_invalid", str(getattr(exc, "detail", exc))) from None
        rendered = sorted(r["agent_name"] for r in plan["register"])
        required = sorted(a.get("required_agents", []))
        missing = [n for n in required if n not in rendered]
        if missing:
            reasons = {w["agent_name"]: {"reasons": w["reasons"],
                                         "hosts": {h["host"]: h["reasons"] for h in w["hosts"]}}
                       for w in plan["withheld"] if w["agent_name"] in missing}
            raise RolloutError("agent_evidence_insufficient",
                               "required managed agents are not ready on any host with fresh evidence",
                               missing=missing, reasons=reasons)
        return {"plan": plan, "rendered": rendered, "required": required, "catalog": catalog}

    def render_stage_activate(self, journal, backup_dir):
        m, a = self.agents_mod, self.cfg.agents
        ap = self.agent_plan()
        catalog = ap["catalog"]
        files = m.build_files(catalog, ap["plan"])
        inputs = {}
        for group in (a.get("evidence") or {}).values():
            for p in ([group] if isinstance(group, str) else group or []):
                inputs[str(p)] = sha256_file(p)
        manifest = m.manifest_for(files, ap["plan"], inputs)
        staged, active = Path(a["staged"]), Path(a["active"])
        res = m.write_directory(staged, files, manifest, backup_root=self.state / "agent-staged-backups")
        problems = m.verify_directory(staged, role="staged")
        require(not problems, "staged_agents_invalid", "staged agent directory failed verification", problems=problems)
        journal["agents"] = {"staged": res, "rendered": ap["rendered"]}
        self.phase(journal, "agents_staged")
        roster = self.roster()
        before = self.agents_state()
        # Preserve the previous active directory for configuration rollback (a copy, independent of the tool's own).
        keep = None
        if active.exists():
            keep = backup_dir / "agents-active"
            shutil.copytree(active, keep, symlinks=True)
        journal["agents"].update(active_backup=str(keep) if keep else None, active_before=before)
        self.write_journal(journal)
        act = m.activate(staged, active, roster)
        problems = m.verify_directory(active, role="active")
        require(not problems, "active_agents_invalid", "active agent directory failed verification", problems=problems)
        journal["agents"]["activated"] = {k: act[k] for k in ("changed", "backup_path") if k in act}
        journal["agents"]["activated_sha"] = self.agents_state().get("manifest_sha256")
        self.phase(journal, "agents_activated")
        return act

    def roster(self):
        a = self.cfg.agents
        m = self.agents_mod
        if a.get("roster"):
            return m.read_json(a["roster"])
        active = Path(a["active"])
        if active.exists():
            man = m._existing_manifest(active)
            names = (man or {}).get("seeded_agents")
            if names:
                return {"kind": m.ROSTER_KIND, "schema_version": 1, "omnigent_version": m.OMNIGENT_VERSION,
                        "observed_at": iso(), "server": "previous-active-directory", "names": names}
        names = [n for n in (self.agent_names() or []) if not n.startswith("ro-")]
        problems = m.roster_problems(names)
        require(not problems, "roster_unavailable", "no roster file, previous active roster or server agents; "
                "capture one with ai_omnigent_agents.py roster", problems=problems)
        return {"kind": m.ROSTER_KIND, "schema_version": 1, "omnigent_version": m.OMNIGENT_VERSION,
                "observed_at": iso(), "server": "database", "names": names}

    # ---- sizes / disk
    def volume_bytes(self, volume):
        """On-disk size of a Docker volume, measured read-only from a throwaway network-less container."""
        env = read_env(self.cfg.env_file)
        proc = self.dk.run("run", "--rm", "--network", "none", "--read-only", "--entrypoint", "du",
                           "-v", f"{self.cfg.project}_{volume}:/mnt:ro", env["OMNIGENT_SERVER_IMAGE"], "-sb", "/mnt",
                           check=False)
        return int(proc.stdout.split()[0]) if proc.returncode == 0 and proc.stdout.strip() else None

    def size_estimate(self):
        est = {}
        proc = self.dk.psql("SELECT pg_database_size('omnigent')", check=False)
        if proc.returncode == 0 and proc.stdout.strip():
            est["database_bytes"] = int(proc.stdout.decode().strip())
        else:  # database stopped: the data directory on disk bounds the size of a dump from above
            est["database_bytes"] = self.volume_bytes("omnigent_pgdata")
        proc = self.dk.run("exec", APP, "du", "-sb", "/data", check=False)
        est["data_bytes"] = int(proc.stdout.split()[0]) if proc.returncode == 0 and proc.stdout.strip() \
            else self.volume_bytes("omnigent_data")
        known = [v for v in est.values() if v is not None]
        est["known"] = len(known) == 2
        est["required_free_bytes"] = int(sum(known) * self.cfg.headroom) + self.cfg.min_free_margin
        probe = self.backups
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        est["free_bytes"] = shutil.disk_usage(probe).free
        est["sufficient"] = est["known"] and est["free_bytes"] >= est["required_free_bytes"]
        return est

    # ---- storage (read-only inventory, forecast and retention plan; nothing is ever deleted by this tool)
    @staticmethod
    def _tree_bytes(path):
        total = 0
        for dirpath, _dirs, files in os.walk(path, followlinks=False):
            for name in files:
                try:
                    total += os.lstat(os.path.join(dirpath, name)).st_size
                except OSError:
                    pass
        return total

    def _docker_json_lines(self, *args):
        proc = self.dk.run(*args, check=False, timeout=60)
        if proc.returncode:
            return None
        rows = []
        for line in proc.stdout.decode(errors="replace").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                return None
        return rows

    def backup_inventory(self, deep=False):
        """Every directory under the backup root, described without touching Docker. A directory whose manifest is
        unreadable is reported as ``unverifiable`` and is never offered for removal."""
        rows = []
        if not self.backups.is_dir():
            return rows
        for entry in sorted(self.backups.iterdir()):
            if entry.is_symlink() or not entry.is_dir():
                rows.append({"name": entry.name, "path": str(entry), "state": "unverifiable",
                             "note": "not a plain backup directory", "bytes": 0})
                continue
            row = {"name": entry.name, "path": str(entry), "bytes": self._tree_bytes(entry)}
            if not any(entry.iterdir()):  # a first install makes the directory before there is anything to back up
                row.update(state="empty", note="no files; holds no recovery point")
                rows.append(row)
                continue
            try:
                man = check_seal(json.loads((entry / "manifest.json").read_text()), "backup manifest")
                require(man.get("kind") == BACKUP_KIND, "manifest_kind", "not a component backup")
                missing = [n for n in man["files"] if not (entry / n).is_file()]
                altered = [n for n in man["files"] if deep and not missing and sha256_file(entry / n) != man["files"][n]]
                row.update(created_at=man.get("created_at"), consistency=man.get("consistency"),
                           conversations=(man.get("conversations") or {}).get("count"),
                           state="intact" if not missing and not altered else "damaged",
                           hashes_checked=bool(deep and not missing))
                if missing or altered:
                    row["problems"] = [f"{n}: missing" for n in missing] + [f"{n}: altered" for n in altered]
            except (OSError, ValueError, RolloutError, KeyError) as exc:
                row.update(state="unverifiable", note=f"manifest: {_scrub(str(exc))[:120]}")
            rows.append(row)
        return rows

    def referenced_backups(self, receipts_to_protect):
        """Backups still needed to roll back or recover: the live journal and the newest sealed receipts."""
        refs = {}
        journal = self.journal()
        if journal and journal.get("backup_dir"):
            refs[str(journal["backup_dir"])] = "referenced by the unfinished rollout journal"
        if self.receipts.is_dir():
            files = sorted(self.receipts.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
            for f in files[:receipts_to_protect]:
                try:
                    data = json.loads(f.read_text())
                except (OSError, ValueError):
                    continue
                bdir = (data.get("rollback_data") or {}).get("backup_dir") or ((data.get("backup") or {}).get("dir")
                                                                                  if isinstance(data.get("backup"), dict) else None)
                if bdir:
                    refs.setdefault(str(bdir), f"referenced by recent receipt {f.name}")
        return refs

    def storage(self, *, keep=None, min_age_days=None, protect_receipts=None, deep=False):
        """Read-only storage inventory, backup size forecast and retention plan. It never deletes or prunes."""
        policy = (self.cfg.data.get("retention") or {})
        keep = int(keep if keep is not None else policy.get("keep_intact_backups", 3))
        min_age = float(min_age_days if min_age_days is not None else policy.get("min_age_days", 14))
        protect_receipts = int(protect_receipts if protect_receipts is not None else policy.get("protect_receipts", 5))
        require(keep >= 1 and min_age >= 0 and protect_receipts >= 0, "retention_invalid",
                "keep must be at least 1; ages and counts cannot be negative")
        probe = self.backups
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        usage = shutil.disk_usage(probe)
        report = {"kind": "rootedops.omnigent_storage_report", "schema_version": 1, "observed_at": iso(),
                  "project": self.cfg.project, "read_only": True,
                  "filesystem": {"path": str(probe), "total_bytes": usage.total, "used_bytes": usage.used,
                                 "free_bytes": usage.free, "used_percent": round(100 * usage.used / usage.total, 1)}}
        # ---- inventory
        backups = self.backup_inventory(deep=deep)
        receipts = sorted(self.receipts.glob("*.json")) if self.receipts.is_dir() else []
        report["state"] = {"path": str(self.state), "backup_count": len(backups),
                           "backup_bytes": sum(b["bytes"] for b in backups),
                           "receipt_count": len(receipts), "receipt_bytes": sum(f.stat().st_size for f in receipts),
                           "state_bytes": self._tree_bytes(self.state) if self.state.is_dir() else 0}
        report["backups"] = backups
        df = self._docker_json_lines("system", "df", "--format", "{{json .}}")
        report["docker"] = {"available": df is not None,
                            "system_df": df, "note": "informational only; this tool never prunes images, volumes or "
                                                    "containers, and other Compose projects are not its to touch"}
        projects = None
        proc = self.dk.run("ps", "-a", "--format", '{{.Label "com.docker.compose.project"}}', check=False, timeout=60)
        if proc.returncode == 0:
            projects = {}
            for name in proc.stdout.decode(errors="replace").splitlines():
                projects[name or "(not compose)"] = projects.get(name or "(not compose)", 0) + 1
        report["docker"]["containers_by_compose_project"] = projects
        report["docker"]["this_project"] = self.cfg.project
        # ---- forecast
        intact = sorted((b for b in backups if b.get("state") == "intact"), key=lambda b: b.get("created_at") or "")
        est = None
        try:
            est = self.size_estimate()
        except (RolloutError, ValueError, OSError):
            est = None
        latest = intact[-1]["bytes"] if intact else None
        current = ((est["database_bytes"] or 0) + (est["data_bytes"] or 0)) if est and est.get("known") else None
        next_backup = max(x for x in (latest, current) if x is not None) if (latest or current) else None
        forecast = {"intact_backups_sampled": len(intact), "latest_backup_bytes": latest,
                    "current_database_plus_data_bytes": current, "next_backup_bytes_estimate": next_backup,
                    "margin_bytes": self.cfg.min_free_margin, "headroom_factor": self.cfg.headroom}
        if next_backup:
            usable = max(0, usage.free - self.cfg.min_free_margin)
            forecast["backups_that_fit_now"] = usable // next_backup
            forecast["free_bytes_required_for_next_apply"] = int(next_backup * self.cfg.headroom) + self.cfg.min_free_margin
            forecast["next_apply_fits"] = usage.free >= forecast["free_bytes_required_for_next_apply"]
        if len(intact) >= 2:
            first, last = intact[0], intact[-1]
            span = (dt.datetime.fromisoformat(last["created_at"].replace("Z", "+00:00"))
                    - dt.datetime.fromisoformat(first["created_at"].replace("Z", "+00:00"))).total_seconds()
            if span >= 3600:
                forecast["growth_bytes_per_day"] = int((last["bytes"] - first["bytes"]) / (span / 86400))
                forecast["growth_basis"] = f"{first['name']} .. {last['name']} (two points; not a trend)" \
                    if len(intact) == 2 else f"{len(intact)} backups, first to last"
        else:
            forecast["growth_bytes_per_day"] = None
            forecast["growth_basis"] = "fewer than two intact backups; growth is unknown, not zero"
        report["forecast"] = forecast
        # ---- retention plan (plan only)
        refs = self.referenced_backups(protect_receipts)
        keep_names = {b["name"] for b in intact[-keep:]}
        newest_cutoff = now() - dt.timedelta(days=min_age)
        plan = {"policy": {"keep_newest_intact": keep, "min_age_days": min_age,
                           "protect_newest_receipts": protect_receipts}, "protected": [], "candidates": [],
                "needs_operator_attention": []}
        for b in backups:
            why = None
            if b.get("state") == "empty":
                continue
            if b.get("state") != "intact":
                plan["needs_operator_attention"].append({"name": b["name"], "bytes": b["bytes"], "state": b["state"],
                                                         "reason": b.get("note") or "; ".join(b.get("problems", []))
                                                         or "cannot be verified; never offered for removal"})
                continue
            if b["name"] in keep_names:
                why = f"one of the newest {keep} intact backups"
            elif str(Path(b["path"])) in refs or str(Path(b["path"]).resolve()) in refs:
                why = refs.get(str(Path(b["path"]))) or refs.get(str(Path(b["path"]).resolve()))
            else:
                created = dt.datetime.fromisoformat(b["created_at"].replace("Z", "+00:00")) if b.get("created_at") else None
                if created is None or created > newest_cutoff:
                    why = f"newer than the {min_age:g}-day minimum age"
            if why:
                plan["protected"].append({"name": b["name"], "bytes": b["bytes"], "reason": why})
            else:
                plan["candidates"].append({"name": b["name"], "path": b["path"], "bytes": b["bytes"],
                                           "created_at": b.get("created_at"), "consistency": b.get("consistency"),
                                           "reason": "older than every protection rule"})
        plan["reclaimable_bytes"] = sum(c["bytes"] for c in plan["candidates"])
        plan["free_bytes_if_all_candidates_removed"] = usage.free + plan["reclaimable_bytes"]
        plan["actions_executed"] = []
        plan["never_touched"] = ["Docker images, volumes and containers (any project)", "other test environments",
                                 "the live database and application data", "the applied-state snapshot, the rollback "
                                 "data and the journal", "unpublished development work (this tool owns none)",
                                 "anything under the state directory that is not a backup directory"]
        plan["how_to_apply"] = ("Review the candidates, confirm a newer verified backup exists and that "
                                "'restore-check' passed on it, then remove a candidate yourself. This tool performs no "
                                "deletion.")
        report["retention_plan"] = plan
        report["ok"] = True
        return report

    # ---- planning
    def plan(self, approved_sha, *, allow_first_install=False, allow_postgres_recreate=False, require_approved=False):
        require(os.geteuid() != 0, "refuse_root", "run as the repository operator, not root")
        if require_approved:
            require(approved_sha, "approved_sha_required", "--approved-sha is required to apply")
        src = self.source(approved_sha)
        env = self.config_check()
        _, refs = self.desired()
        obs = self.observe()
        hashes = self.desired_hashes()
        want_ids = {svc: self.dk.image_id(refs[svc]) for svc in SERVICES}
        agents = self.agent_plan() if self.cfg.agents else None
        applied = self.applied()
        problems, actions = [], {}
        first_install = not obs[APP]["present"] and not obs[DB]["present"]
        for svc in SERVICES:
            o = obs[svc]
            if not o["present"]:
                actions[svc] = "create"
            elif o["project"] != self.cfg.project:
                problems.append({"code": "project_mismatch", "service": svc, "found": o["project"]})
                actions[svc] = "refuse"
            elif not self.service_current(svc, o, hashes) or (want_ids[svc] and o["image_id"] != want_ids[svc]):
                actions[svc] = "recreate"
            elif o["status"] != "running":
                actions[svc] = "start"  # same configuration and image, just not running
            else:
                actions[svc] = "unchanged"
        agents_changed = False
        if self.cfg.agents:
            now_state = self.agents_state()
            applied_digest = ((applied or {}).get("agents") or {}).get("manifest_sha256")
            if not now_state["present"] or applied_digest != now_state.get("manifest_sha256") or \
                    now_state.get("problems"):
                agents_changed = True
            # The staged render is deterministic given evidence; a different content key means re-activation.
            staged_would_change = self._would_change(agents)
            agents_changed = agents_changed or staged_would_change
            if agents_changed and actions[APP] == "unchanged":
                actions[APP] = "recreate"
        # Bind-mounted enforcement code does not change Compose's hash; a new revision must still restart the server.
        if actions[APP] == "unchanged" and self.code_digest() != (self.applied() or {}).get("code_digest"):
            actions[APP] = "recreate"
        if actions[DB] == "recreate" and not allow_postgres_recreate:
            problems.append({"code": "postgres_recreate_not_allowed", "detail":
                             "omnigent-postgres configuration differs; rerun with --allow-postgres-recreate after review"})
        if first_install and not allow_first_install:
            problems.append({"code": "first_install_not_authorized",
                             "detail": "no Omnigent containers exist; pass --allow-first-install to create them"})
        for svc in SERVICES:
            if want_ids[svc] is None and actions[svc] != "unchanged":
                problems.append({"code": "image_not_present", "service": svc, "detail": "will be pulled by apply"})
        problems = [p for p in problems if p["code"] != "image_not_present"]
        needs_backup = not first_install and any(v == "recreate" for v in actions.values())
        est = self.size_estimate() if needs_backup else None
        if est is not None and not est["sufficient"]:
            problems.append({"code": "insufficient_backup_storage", "detail": "backup estimate unknown or exceeds free space",
                             **{k: est[k] for k in ("required_free_bytes", "free_bytes", "known")}})
        conv = self.conversations() if not first_install else None
        private = self.private_source()
        foreign = [str(p.relative_to(self.cfg.repo)) for p in private if p.stat().st_uid != os.geteuid()]
        if foreign:
            problems.append({"code": "source_unreadable", "files": foreign[:10], "detail":
                             "the server cannot read these mounted files and another account owns them"})
        mutates = any(v in ("create", "recreate", "start") for v in actions.values())
        return {"kind": "rootedops.omnigent_rollout_plan", "schema_version": SCHEMA_VERSION, "observed_at": iso(),
                "source": src, "project": self.cfg.project, "first_install": first_install,
                "env": env_fingerprint(env), "images": {s: {"ref": refs[s], "local_id": want_ids[s]} for s in SERVICES},
                "current": obs, "desired_hashes": hashes, "actions": actions, "mutates": mutates,
                "agents": {"changed": agents_changed, "rendered": (agents or {}).get("rendered"),
                           "state": self.agents_state()} if self.cfg.agents else None,
                "backup": {"required": needs_backup, "estimate": est,
                           "consistency": "app-quiesced" if needs_backup else None},
                "conversations": ({"readable": True, "count": conv["count"], "digest": conv["digest"]} if conv else
                                  None if first_install else
                                  {"readable": False, "reason": "database not running or not queryable; "
                                   "apply starts it and records conversations before any change"}),
                "source_to_open": [str(p.relative_to(self.cfg.repo)) for p in private],  # apply makes these readable
                "problems": problems, "ok": not problems}

    def _would_change(self, agents):
        """True when rendering now would produce different managed agent content than the active directory."""
        if agents is None:
            return False
        m, a = self.agents_mod, self.cfg.agents
        active = Path(a["active"])
        if not active.exists():
            return True
        try:
            files = m.build_files(agents["catalog"], agents["plan"])
            active_man = m._existing_manifest(active)
            return {x["file"]: x["sha256"] for x in active_man["agents"]} != \
                {n: sha256_bytes(b) for n, b in files.items()}
        except Exception:  # noqa: BLE001 - any inability to compare means "treat as changed"
            return True

    # ---- journal phases
    def phase(self, journal, name):
        journal["phase"] = name
        journal["phase_history"].append({"phase": name, "at": iso()})
        self.write_journal(journal)
        self.checkpoint(name)

    # ---- health
    def base_url(self, env=None):
        if self.cfg.health_url:
            return self.cfg.health_url.rstrip("/")
        env = env or read_env(self.cfg.env_file)
        return f"http://127.0.0.1:{env.get('OMNIGENT_HTTP_PORT', '18080')}"

    def http_status(self, url, timeout=5):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(NoRedirect)
        try:
            with opener.open(urllib.request.Request(url, headers={"User-Agent": "rootedops-rollout"}), timeout=timeout) as r:
                return r.status
        except urllib.error.HTTPError as exc:
            return exc.code
        except (urllib.error.URLError, OSError, TimeoutError):
            return None

    def health(self):
        base = self.base_url()
        deadline = time.monotonic() + self.cfg.health_timeout
        last = None
        while True:
            last = self.http_status(base + "/health")
            if last == 200:
                break
            if time.monotonic() >= deadline:
                return {"healthy": False, "last_status": last, "authentication": None}
            time.sleep(min(2.0, max(0.05, self.cfg.health_timeout / 20)))
        auth = self.http_status(base + self.cfg.auth_path)
        enforced = auth in (401, 403, 302, 303, 307)
        return {"healthy": True, "last_status": last, "authentication": {
            "probe": self.cfg.auth_path, "unauthenticated_status": auth, "enforced": enforced,
            "detail": None if enforced else "unauthenticated request was not rejected; treated as a failure"}}

    def discovery(self):
        """Optional authenticated discovery. An expired token is reported, never silently ignored."""
        if not self.cfg.token_file:
            return {"performed": False, "reason": "no operator token configured"}
        tok = Path(self.cfg.token_file)
        if not tok.exists():
            return {"performed": False, "reason": "token_file_missing"}
        client = _load_module("ai_worker_omnigent_client", "ai_worker_omnigent_client.py")
        try:
            res = subprocess.run([sys.executable, str(_HERE / "ai_worker_omnigent_client.py"), "--token-file", str(tok),
                                  "discover"], capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            return {"performed": False, "reason": "discovery_timeout"}
        _ = client
        if res.returncode:
            text = (res.stdout + res.stderr).lower()
            expired = "expired" in text or "401" in text or "unauthorized" in text
            return {"performed": False, "reason": "operator_token_expired" if expired else "discovery_failed"}
        try:
            doc = json.loads(res.stdout)
        except ValueError:
            return {"performed": False, "reason": "discovery_unparseable"}
        return {"performed": True, "agents": sorted(a["name"] for a in doc.get("agents", [])),
                "hosts": {h["name"]: h["status"] for h in doc.get("hosts", [])}}

    # ---- backup
    def backup(self, label="component", *, quiesce):
        """Component backup of PostgreSQL and /data. ``quiesce`` states whether the writer is stopped."""
        stamp = now().strftime("%Y%m%dT%H%M%SZ")
        bdir = private_dir(self.backups / f"{label}-{stamp}-{os.urandom(3).hex()}")
        obs = self.observe()
        for svc, fname in ((APP, "omnigent-inspect.json"), (DB, "postgres-inspect.json")):
            with open(bdir / fname, "wb") as fh:
                self.dk.run("inspect", svc, stdout=fh)
        conv = self.conversations()
        require(conv is not None, "database_unreadable", "cannot read conversations from the database")
        with open(bdir / "omnigent.dump", "wb") as fh:
            self.dk.run("exec", DB, "sh", "-ec",
                        'pg_dump -Fc -U "${POSTGRES_USER:-omnigent}" -d "${POSTGRES_DB:-omnigent}"', stdout=fh,
                        timeout=3600)
        with open(bdir / "application-data.tar", "wb") as fh:
            self.dk.run("cp", f"{APP}:/data", "-", stdout=fh, timeout=3600)
        shutil.copy2(self.cfg.env_file, bdir / "env.private")
        os.chmod(bdir / "env.private", 0o600)
        shutil.copy2(self.cfg.compose_file, bdir / "docker-compose.yml")
        for n, extra in enumerate(self.cfg.compose_overrides):
            shutil.copy2(extra, bdir / f"compose-override-{n}.yml")
        (bdir / "revision").write_text(self.git("rev-parse", "HEAD")[1] + "\n")
        for f in bdir.iterdir():  # copies keep the source mode; a private backup is 0600 throughout
            if f.is_file():
                os.chmod(f, 0o600)
        write_private_json(bdir / "conversations.json", conv)
        manifest = seal({"kind": BACKUP_KIND, "schema_version": SCHEMA_VERSION, "created_at": iso(),
                         "consistency": "app-quiesced" if quiesce else "online-not-atomic",
                         "observed": obs, "conversations": {"count": conv["count"], "digest": conv["digest"]},
                         "files": {p.name: sha256_file(p) for p in sorted(bdir.iterdir())
                                   if p.is_file() and p.name != "manifest.json"}})
        write_private_json(bdir / "manifest.json", manifest)
        problems = self.verify_backup(bdir)
        require(not problems, "backup_verification_failed", "backup did not verify", problems=problems)
        return bdir, manifest

    def verify_backup(self, bdir):
        bdir = Path(bdir)
        problems = []
        try:
            man = check_seal(json.loads((bdir / "manifest.json").read_text()), "backup manifest")
        except (OSError, ValueError, RolloutError) as exc:
            return [f"manifest: {exc}"]
        for name, digest in man["files"].items():
            p = bdir / name
            if not p.is_file() or sha256_file(p) != digest:
                problems.append(f"{name}: missing or altered")
        if problems:
            return problems
        with open(bdir / "omnigent.dump", "rb") as fh:
            proc = self.dk.run("exec", "-i", DB, "pg_restore", "--list", input_=fh.read(), check=False)
        if proc.returncode or not proc.stdout.strip():
            problems.append("omnigent.dump: pg_restore cannot list it")
        try:
            with tarfile.open(bdir / "application-data.tar") as tf:
                members = tf.getnames()
            if not members:
                problems.append("application-data.tar: empty")
        except (tarfile.TarError, OSError) as exc:
            problems.append(f"application-data.tar: {exc}")
        return problems

    # ---- apply
    def apply(self, approved_sha, **flags):
        journal_existing = self.journal()
        require(journal_existing is None, "interrupted_deployment",
                "an earlier rollout did not finish; run 'recover' to return to the recorded configuration",
                phase=journal_existing and journal_existing.get("phase"),
                rollout_id=journal_existing and journal_existing.get("id"))
        plan = self.plan(approved_sha, require_approved=True, **flags)
        require(plan["ok"], "plan_refused", "the plan has problems; nothing was changed", problems=plan["problems"])
        self.open_source()  # before anything is stopped or recreated
        rid = f"{now().strftime('%Y%m%dT%H%M%SZ')}-{os.urandom(3).hex()}"
        if not plan["mutates"]:
            if self.load_snapshot() is None:
                self.save_snapshot()  # adopt the verified current state as the rollback baseline
            r = self.receipt(rid, "apply", "no_change", plan, journal=None, extra={"note": "already at the approved state"})
            return r
        env_before = read_env(self.cfg.env_file)
        journal = {"id": rid, "started_at": iso(), "phase": "started", "phase_history": [], "plan_digest":
                   canonical_digest({k: plan[k] for k in ("actions", "desired_hashes", "images")}),
                   "source": plan["source"], "first_install": plan["first_install"], "pre": {
                       "observed": plan["current"], "env_tracked": env_fingerprint(env_before)["tracked"],
                       "agents": self.agents_state() if self.cfg.agents else None,
                       "applied": self.applied()},
                   "env_changes": {}, "backup_dir": None}
        env_start, env_prev = omnigent_env(env_before), self.load_snapshot()
        write_private_json(self.rollback_data_path(rid), {"env_start": env_start, "env_prev": env_prev})
        journal["rollback_data_file"] = str(self.rollback_data_path(rid))
        # Image pins are edited by the operator before apply. Record the refs that are actually running so a
        # configuration rollback can restore them (and only if .env still holds what this apply used).
        for key, svc in (("OMNIGENT_SERVER_IMAGE", APP), ("OMNIGENT_POSTGRES_IMAGE", DB)):
            running = plan["current"][svc]
            if running.get("present") and plan["actions"][svc] == "recreate" and running.get("image_ref") \
                    and running["image_ref"] != env_before.get(key):
                journal["env_changes"][key] = {"before": running["image_ref"], "after": env_before.get(key),
                                               "operator_edit": True}
        self.phase(journal, "started")
        outcome, failure, bdir, bmanifest = "applied", None, None, None
        try:
            need_pull = [s for s in SERVICES if plan["images"][s]["local_id"] is None and
                         plan["actions"][s] in ("create", "recreate")]
            if need_pull:
                self.dk.compose("pull", *need_pull, timeout=3600)
            if plan["actions"][DB] == "start":
                self.dk.compose("up", "-d", "--no-deps", DB, timeout=300)
                self.wait_database()
            if not plan["first_install"]:
                before = self.conversations()
                require(before is not None, "database_unreadable", "cannot read conversations before the change")
                journal["conversations_before"] = {"count": before["count"], "ids": before["ids"]}
                self.write_journal(journal)
            if not plan["first_install"] and plan["actions"][APP] == "recreate":
                self.dk.compose("stop", APP)  # the only writer; the database stays up for pg_dump
                journal["app_stopped"] = True
                self.write_journal(journal)
                bdir, bmanifest = self.backup("component", quiesce=True)
                journal["backup_dir"] = str(bdir)
            else:
                bdir = private_dir(self.backups / f"{'first-install' if plan['first_install'] else 'no-backup'}-{rid}")
                journal["backup_dir"] = str(bdir)
            self.phase(journal, "backup_done")
            if self.cfg.agents:
                self.render_stage_activate(journal, bdir)
                active = str(Path(self.cfg.agents["active"]))
                if env_before.get(MANAGED_ENV_KEY) != active:
                    set_env_key(self.cfg.env_file, MANAGED_ENV_KEY, active)
                    journal["env_changes"][MANAGED_ENV_KEY] = {"before": env_before.get(MANAGED_ENV_KEY), "after": active}
                self.phase(journal, "env_updated")
                self.config_check()
            hashes = self.desired_hashes()
            journal["desired_hashes_after_env"] = hashes
            # Separate calls: --force-recreate must never reach the database service by accident.
            if plan["actions"][DB] in ("create", "recreate"):
                self.dk.compose("up", "-d", "--no-deps", *(["--force-recreate"] if plan["actions"][DB] == "recreate"
                                                           else []), DB, timeout=900)
                self.wait_database()
            if plan["actions"][APP] != "unchanged":
                force = ["--force-recreate"] if plan["actions"][APP] == "recreate" else []
                self.dk.compose("up", "-d", "--no-deps", *force, APP, timeout=900)
            self.phase(journal, "recreated")
            checks = self.post_checks(plan, journal)
            self.phase(journal, "verified")
        except RolloutError as exc:
            failure = {"code": exc.code, "detail": exc.detail, **exc.facts}
            outcome = "failed_rolled_back"
        except BaseException as exc:  # noqa: BLE001
            failure = {"code": type(exc).__name__, "detail": _scrub(str(exc))}
            outcome = "failed_rolled_back"
        rollback_info = None
        if failure:
            rollback_info = self.config_rollback(journal, reason=failure["code"])
            if not rollback_info.get("healthy_after"):
                outcome = "failed_rollback_unverified"
            r = self.receipt(rid, "apply", outcome, plan, journal=journal, failure=failure, rollback=rollback_info,
                             backup=bmanifest and {"dir": str(bdir), "manifest_digest": bmanifest["digest"],
                                                   "consistency": bmanifest["consistency"]})
            if rollback_info.get("healthy_after"):  # otherwise keep the journal: 'recover' still needs it
                self.journal_path.unlink(missing_ok=True)
            return r
        final = self.observe()
        applied = {"revision": plan["source"]["revision"], "at": iso(), "project": self.cfg.project,
                   "hashes": self.desired_hashes(), "images": {s: final[s]["image_id"] for s in SERVICES},
                   "containers": {s: final[s]["id"] for s in SERVICES}, "code_digest": self.code_digest(),
                   "agents": self.agents_state(), "receipt": rid}
        write_private_json(self.state / "applied.json", applied)
        self.save_snapshot()
        r = self.receipt(rid, "apply", outcome, plan, journal=journal, checks=checks,
                         backup=bmanifest and {"dir": str(bdir), "manifest_digest": bmanifest["digest"],
                                               "consistency": bmanifest["consistency"],
                                               "files": bmanifest["files"]})
        self.journal_path.unlink(missing_ok=True)
        return r

    def post_checks(self, plan, journal):
        health = self.health()
        if not health["healthy"]:
            raise RolloutError("health_check_failed", "Omnigent did not become healthy in time",
                               last_status=health["last_status"], container=self.observe()[APP],
                               log_tail=self.log_tail())
        require(health["authentication"]["enforced"], "authentication_not_enforced",
                "unauthenticated probe was not rejected", status=health["authentication"]["unauthenticated_status"])
        obs = self.observe()
        for svc in SERVICES:
            require(obs[svc]["status"] == "running", "service_not_running", f"{svc} is not running", service=svc)
        self.check_container_reads_source()
        hashes = self.desired_hashes()
        recreated = [s for s in SERVICES if plan["actions"][s] in ("create", "recreate")]
        for svc in SERVICES:
            if svc in recreated:
                # Just built from this configuration; check the image it actually runs.
                want = plan["images"][svc]["local_id"] or self.dk.image_id(plan["images"][svc]["ref"])
                require(want is not None and obs[svc]["image_id"] == want, "image_mismatch",
                        f"{svc} runs a different image than the pinned one", service=svc)
            else:
                require(self.service_current(svc, obs[svc], hashes), "config_drift",
                        f"{svc} does not match its configuration", service=svc)
        conv_after = self.conversations()
        checks = {"health": health, "containers": obs}
        if not plan["first_install"]:
            before = journal["conversations_before"]
            require(conv_after is not None, "database_unreadable", "cannot read conversations after the change")
            lost = sorted(set(before["ids"]) - set(conv_after["ids"]))
            require(not lost, "conversations_lost", "conversations present before are missing", missing=len(lost))
            checks["conversations"] = {"before": before["count"], "after": conv_after["count"], "preserved": True,
                                       "new_during_window": conv_after["count"] - before["count"]}
        else:
            checks["conversations"] = {"after": conv_after and conv_after["count"]}
        if self.cfg.agents:
            st = self.agents_state()
            require(st["present"] and not st["problems"], "agents_invalid", "active agent directory invalid")
            names = self.agent_names()
            expected = set(self.cfg.agents.get("required_agents", []))
            registered = set(names or [])
            missing = sorted(expected - registered)
            require(names is not None and not missing, "agents_not_registered",
                    "managed agents are not registered on the server", missing=missing)
            checks["agents"] = {"manifest_sha256": st["manifest_sha256"], "registered": sorted(expected & registered)}
        checks["discovery"] = self.discovery()
        if self.cfg.require_discovery:
            require(checks["discovery"].get("performed"), "discovery_required", "authenticated discovery failed",
                    reason=checks["discovery"].get("reason"))
        return checks

    # ---- configuration rollback (never touches database contents)
    def config_rollback(self, journal, *, reason):
        info = {"reason": reason, "steps": [], "scope": "configuration-only; database and /data untouched"}
        try:
            env_now = read_env(self.cfg.env_file)
            for key, ch in (journal.get("env_changes") or {}).items():
                if env_now.get(key) == ch["after"]:
                    if ch["before"] is None:
                        set_env_key(self.cfg.env_file, key, "")
                    else:
                        set_env_key(self.cfg.env_file, key, ch["before"])
                    info["steps"].append(f"restored {key}")
                elif env_now.get(key) == (ch["before"] or ""):
                    info["steps"].append(f"{key} already restored")
                else:
                    info["steps"].append(f"left {key}: changed by someone else since the rollout")
                    info.setdefault("conflicts", []).append(key)
            rd = journal.get("rollback_data_file")
            if rd and Path(rd).exists():
                data = json.loads(Path(rd).read_text())
                self.revert_to_snapshot(data["env_start"], data["env_prev"], info)
            ag = journal.get("agents") or {}
            if self.cfg.agents and ag:
                active = Path(self.cfg.agents["active"])
                keep = ag.get("active_backup")
                current = self.agents_state().get("manifest_sha256") if active.exists() else None
                before_sha = (ag.get("active_before") or {}).get("manifest_sha256")
                expected = {x for x in (ag.get("activated_sha"), before_sha) if x}
                if active.exists() and ag.get("activated_sha") and current not in expected:
                    info["steps"].append("left the active agent directory: changed since this rollout")
                    info.setdefault("conflicts", []).append("agent_directory")
                elif keep and Path(keep).exists():
                    self.swap_directory(Path(keep), active)
                    info["steps"].append("restored previous active agent directory")
                elif ag.get("activated") and not keep and active.exists():
                    shutil.rmtree(active)
                    info["steps"].append("removed newly created active agent directory")
            pre = journal["pre"]["observed"]
            if journal.get("first_install"):
                self.dk.compose("stop", APP, DB, check=False)
                info["steps"].append("stopped first-install containers; volumes preserved")
                info["healthy_after"] = True
            else:
                self.config_check()
                self.dk.compose("up", "-d", "--no-deps", "--force-recreate", APP)
                info["steps"].append("recreated omnigent from restored configuration")
                health = self.health()
                info["healthy_after"] = bool(health["healthy"] and (health.get("authentication") or {}).get("enforced"))
                info["health"] = health
            info["pre_state"] = {k: v.get("status") for k, v in pre.items()}
        except RolloutError as exc:
            info["error"] = {"code": exc.code, "detail": exc.detail}
            info.setdefault("healthy_after", False)
        except Exception as exc:  # noqa: BLE001 - a half-done rollback must be reported and stay recoverable
            info["error"] = {"code": type(exc).__name__, "detail": _scrub(str(exc))[:300]}
            info["healthy_after"] = False
        return info

    @staticmethod
    def swap_directory(source, target):
        """Replace ``target`` with a copy of ``source``; the old target survives until the copy is in place."""
        staged = target.with_name(f".{target.name}.restore-{os.urandom(3).hex()}")
        shutil.copytree(source, staged, symlinks=True)
        old = None
        if target.exists():
            old = target.with_name(f".{target.name}.replaced-{os.urandom(3).hex()}")
            os.rename(target, old)
        os.rename(staged, target)
        if old:
            shutil.rmtree(old, ignore_errors=True)

    def rollback(self, receipt_id=None):
        """Configuration rollback to the state recorded by a receipt's rollout (or the unfinished journal)."""
        journal = self.journal()
        if journal is not None:
            return self.recover()
        require(receipt_id, "receipt_required", "give --receipt ID of a successful apply")
        rec = check_seal(json.loads((self.receipts / f"{receipt_id}.json").read_text()), "receipt")
        require(rec["command"] == "apply" and rec["outcome"] == "applied", "receipt_not_rollbackable",
                "only a successful apply can be rolled back", outcome=rec["outcome"])
        require(rec.get("rollback_data"), "receipt_incomplete", "receipt holds no rollback data")
        applied = self.applied()
        require(applied is not None and applied.get("receipt") == receipt_id, "rollback_superseded",
                "only the deployment currently recorded as applied can be rolled back; a newer apply or rollback "
                "has replaced this one", applied_receipt=applied and applied.get("receipt"))
        j = rec["rollback_data"]
        j.setdefault("pre", {"observed": rec["before"]})
        info = self.config_rollback(j, reason="operator_rollback")
        out = self.receipt(f"{now().strftime('%Y%m%dT%H%M%SZ')}-{os.urandom(3).hex()}", "rollback",
                           "rolled_back" if info.get("healthy_after") else "rollback_unverified", None,
                           journal=None, rollback=info, extra={"of_receipt": receipt_id})
        if info.get("healthy_after"):
            (self.state / "applied.json").unlink(missing_ok=True)
        if info.get("healthy_after"):
            self.save_snapshot()
        return out

    def recover(self):
        journal = self.journal()
        require(journal is not None, "nothing_to_recover", "no unfinished rollout")
        info = self.config_rollback(journal, reason="interrupted_deployment")
        if journal.get("pre", {}).get("observed", {}).get(APP, {}).get("status") == "running" and not journal.get("first_install"):
            info["restarted_previous"] = True
        out = self.receipt(journal["id"] + "-recover", "recover",
                           "recovered" if info.get("healthy_after") else "recovery_unverified", None, journal=journal,
                           rollback=info)
        if info.get("healthy_after"):
            self.journal_path.unlink(missing_ok=True)
        return out

    # ---- verify (read only)
    def verify(self):
        require(self.journal() is None, "interrupted_deployment", "an unfinished rollout journal exists")
        env = self.config_check()
        obs = self.observe()
        hashes = self.desired_hashes()
        problems = []
        for svc in SERVICES:
            o = obs[svc]
            if not o["present"] or o["status"] != "running":
                problems.append({"code": "service_not_running", "service": svc})
            elif not self.service_current(svc, o, hashes):
                problems.append({"code": "config_drift", "service": svc})
        health = self.health()
        if not health["healthy"]:
            problems.append({"code": "unhealthy", "last_status": health["last_status"]})
        elif not health["authentication"]["enforced"]:
            problems.append({"code": "authentication_not_enforced"})
        applied = self.applied()
        conv = self.conversations()
        pres = None
        if applied and conv is not None:
            last = self.last_conversation_ids()
            if last is not None:
                lost = sorted(set(last) - set(conv["ids"]))
                pres = {"checked_against": applied.get("receipt"), "lost": len(lost)}
                if lost:
                    problems.append({"code": "conversations_lost", "count": len(lost)})
        private = self.private_source()
        if private:
            problems.append({"code": "source_unreadable",
                             "files": [str(p.relative_to(self.cfg.repo)) for p in private][:10]})
        ag = self.agents_state()
        if ag and (not ag["present"] or ag["problems"]):
            problems.append({"code": "agents_invalid", "problems": ag.get("problems")})
        return {"kind": "rootedops.omnigent_rollout_verify", "observed_at": iso(), "ok": not problems,
                "problems": problems, "health": health, "containers": obs, "conversations": pres,
                "agents": ag, "applied": applied and {k: applied[k] for k in ("revision", "at", "receipt")}}

    def last_conversation_ids(self):
        applied = self.applied()
        if not applied:
            return None
        rec = json.loads((self.receipts / f"{applied['receipt']}.json").read_text())
        bdir = (rec.get("backup") or {}).get("dir")
        if bdir and (Path(bdir) / "conversations.json").exists():
            return json.loads((Path(bdir) / "conversations.json").read_text())["ids"]
        return None

    # ---- isolated database restore acceptance
    def restore_check(self, backup_dir):
        """Restore a backup into a throwaway, network-less PostgreSQL container; never touches live data."""
        bdir = Path(backup_dir)
        problems = self.verify_backup(bdir)
        require(not problems, "backup_corrupt", "backup evidence does not verify; refusing to restore",
                problems=problems)
        man = json.loads((bdir / "manifest.json").read_text())
        env = read_env(self.cfg.env_file)
        image = env["OMNIGENT_POSTGRES_IMAGE"]
        name = f"omnigent-restore-check-{os.urandom(3).hex()}"
        result = {"container": name, "backup": str(bdir), "consistency": man["consistency"]}
        self.dk.run("run", "-d", "--name", name, "--network", "none", "--security-opt", "no-new-privileges:true",
                    "-e", "POSTGRES_USER=omnigent", "-e", "POSTGRES_DB=omnigent",
                    "-e", "POSTGRES_PASSWORD=restore-check-" + os.urandom(6).hex(), image)
        try:
            deadline = time.monotonic() + 120
            # Over TCP: the image first runs a temporary server on the socket only and shuts it down again.
            while self.dk.run("exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "omnigent", "-d", "omnigent",
                              check=False).returncode:
                require(time.monotonic() < deadline, "restore_target_not_ready", "isolated PostgreSQL did not start")
                time.sleep(1)
            with open(bdir / "omnigent.dump", "rb") as fh:
                proc = self.dk.run("exec", "-i", name, "pg_restore", "-U", "omnigent", "-d", "omnigent", "--no-owner",
                                   input_=fh.read(), check=False, timeout=1800)
            require(proc.returncode == 0, "restore_failed", "pg_restore failed in the isolated target",
                    stderr=_scrub(proc.stderr.decode(errors="replace"))[-300:])
            res = self.dk.run("exec", name, "psql", "-U", "omnigent", "-d", "omnigent", "-Atc", CONV_IDS_SQL)
            ids = [x for x in res.stdout.decode().splitlines() if x]
            expected = json.loads((bdir / "conversations.json").read_text())
            require(canonical_digest(ids) == expected["digest"], "restore_mismatch",
                    "restored conversations differ from the backup record", restored=len(ids), recorded=expected["count"])
            result.update(restored_conversations=len(ids), matches_backup=True)
        finally:
            self.dk.run("rm", "-fv", name, check=False)
        live = self.conversations()
        if live is not None:
            newer = sorted(set(live["ids"]) - set(expected["ids"]))
            result["live_conversations_newer_than_backup"] = len(newer)
            result["in_place_restore"] = ("would LOSE newer conversations; refused by policy" if newer else
                                          "not performed (manual, separately authorized procedure)")
        return result

    # ---- receipts
    def receipt(self, rid, command, outcome, plan, *, journal, checks=None, failure=None, rollback=None,
                backup=None, extra=None):
        src = (plan or {}).get("source") or (journal or {}).get("source") or {}
        doc = {"kind": RECEIPT_KIND, "schema_version": SCHEMA_VERSION, "id": rid, "command": command,
               "outcome": outcome, "finished_at": iso(), "host": socket.gethostname(),
               "operator": _account(), "project": self.cfg.project, "source": src,
               "before": (plan or {}).get("current"), "after": self.observe() if command != "plan" else None,
               "plan": plan and {k: plan[k] for k in ("actions", "first_install", "images", "env", "agents",
                                                      "backup", "conversations")},
               "checks": checks, "failure": failure, "rollback": rollback, "backup": backup,
               "phase_history": (journal or {}).get("phase_history"),
               "rollback_data": journal and {"env_changes": journal.get("env_changes"), "agents": journal.get("agents"),
                                             "first_install": journal.get("first_install"),
                                             "backup_dir": journal.get("backup_dir"),
                                             "rollback_data_file": journal.get("rollback_data_file")}}
        if extra:
            doc.update(extra)
        write_private_json(self.receipts / f"{rid}.json", seal(doc))
        doc["receipt_file"] = str(self.receipts / f"{rid}.json")
        return doc


def _account():
    import pwd
    return pwd.getpwuid(os.geteuid()).pw_name


# ------------------------------------------------------------------ CLI

def build_parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--config", default=os.environ.get("ROOTEDOPS_OMNIGENT_ROLLOUT_CONFIG",
                                                      str(Path.home() / ".config/rootedops/omnigent-rollout.json")))
    p.add_argument("--inject-fault", help="TEST ONLY: PHASE[:kill]; requires ROOTEDOPS_ROLLOUT_TEST=1")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "apply"):
        sp = sub.add_parser(name)
        sp.add_argument("--approved-sha", required=(name == "apply"))
        sp.add_argument("--allow-first-install", action="store_true")
        sp.add_argument("--allow-postgres-recreate", action="store_true")
    sub.add_parser("verify")
    rb = sub.add_parser("rollback")
    rb.add_argument("--receipt")
    sub.add_parser("recover")
    bk = sub.add_parser("backup", help="stand-alone component backup (stops omnigent unless --online)")
    bk.add_argument("--online", action="store_true", help="do not stop omnigent; the result is NOT a consistent point")
    rc = sub.add_parser("restore-check")
    rc.add_argument("--backup", required=True)
    st = sub.add_parser("storage", help="read-only storage inventory, backup size forecast and retention plan")
    st.add_argument("--keep", type=int, help="newest intact backups always kept (default 3)")
    st.add_argument("--min-age-days", type=float, help="never offer a backup younger than this (default 14)")
    st.add_argument("--protect-receipts", type=int, help="backups used by this many newest receipts are kept (default 5)")
    st.add_argument("--verify-hashes", action="store_true", help="also re-hash every backup file (reads all data)")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    fault = None
    if args.inject_fault:
        if os.environ.get("ROOTEDOPS_ROLLOUT_TEST") != "1":
            print(json.dumps({"ok": False, "error": "fault_injection_disabled"}))
            return EXIT["usage"]
        phase, _, mode = args.inject_fault.partition(":")
        fault = (phase, mode or "raise")
    try:
        cfg = Config(args.config)
        ro = Rollout(cfg, fault=fault)
        if args.cmd == "plan":
            out = ro.plan(args.approved_sha, allow_first_install=args.allow_first_install,
                          allow_postgres_recreate=args.allow_postgres_recreate)
            print(json.dumps(out, indent=2, sort_keys=True))
            return EXIT["ok"] if out["ok"] else EXIT["refused"]
        if args.cmd == "storage":
            out = ro.storage(keep=args.keep, min_age_days=args.min_age_days, protect_receipts=args.protect_receipts,
                             deep=args.verify_hashes)
            print(json.dumps(out, indent=2, sort_keys=True, default=str))
            return EXIT["ok"]
        if args.cmd == "verify":
            out = ro.verify()
            print(json.dumps(out, indent=2, sort_keys=True))
            return EXIT["ok"] if out["ok"] else EXIT["failed"]
        with ro.lock():
            if args.cmd == "apply":
                out = ro.apply(args.approved_sha, allow_first_install=args.allow_first_install,
                               allow_postgres_recreate=args.allow_postgres_recreate)
            elif args.cmd == "rollback":
                out = ro.rollback(args.receipt)
            elif args.cmd == "recover":
                out = ro.recover()
            elif args.cmd == "backup":
                if not args.online:
                    ro.dk.compose("stop", APP)
                try:
                    bdir, man = ro.backup("manual", quiesce=not args.online)
                finally:
                    if not args.online:
                        ro.dk.compose("up", "-d", "--no-deps", APP)
                out = {"backup": str(bdir), "consistency": man["consistency"], "manifest_digest": man["digest"]}
            else:
                out = ro.restore_check(args.backup)
        print(json.dumps(out, indent=2, sort_keys=True, default=str))
        good = out.get("outcome") in (None, "applied", "no_change", "rolled_back", "recovered")
        return EXIT["ok"] if good else EXIT["failed"]
    except RolloutError as exc:
        print(json.dumps({"ok": False, "error": exc.code, "detail": exc.detail, **exc.facts}, indent=2, sort_keys=True))
        return EXIT["locked"] if exc.code == "rollout_locked" else EXIT["interrupted"] \
            if exc.code == "interrupted_deployment" else EXIT["refused"]
    except Exception as exc:  # noqa: BLE001 - never leave an operator with a raw traceback
        print(json.dumps({"ok": False, "error": "internal_error", "type": type(exc).__name__,
                          "detail": _scrub(str(exc))[:400],
                          "hint": "nothing is modified by plan or verify; after apply use 'recover' if a journal exists"},
                         indent=2, sort_keys=True))
        return EXIT["failed"]


if __name__ == "__main__":
    sys.exit(main())
