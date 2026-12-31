#!/usr/bin/env python3
"""Scoped, read-only history recall for Omnigent chat agents and workers, through Dejavu (#368, #208).

Omnigent and each harness stay the only authoritative stores. For every configured scope this builds a
separate, disposable Dejavu index that holds that scope's records and nothing else: Omnigent conversations of
the named projects (read through the server API with this account's own token) and native transcripts of the
named native projects. ``serve SCOPE`` exposes one index through Dejavu's search-only MCP server.

The boundary between scopes is what each index contains. Dejavu's client policy is self-declared and is not
relied on. Sessions of one Linux account can still read each other's files; separate accounts for that.

Configuration: ``~/.config/agentworks/memory.json`` (yours, mode 0600). Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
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
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agentworks_omnigent as omni  # noqa: E402

DEJA = "/usr/local/libexec/agentworks-memory/deja"
SCOPE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
STORES = ("claude", "codex", "opencode")
STALE_SECONDS = 300
MAX_TEXT = 8000
CHATGPT_LABEL = "omnigent.import.source"


class MemoryError_(Exception):
    pass


def home() -> Path:
    # The account database, not $HOME: an MCP server may be started with a rewritten environment.
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


class Paths:
    def __init__(self, base: Path | None = None):
        base = base or Path(os.environ.get("AGENTWORKS_MEMORY_HOME") or home())
        self.home = base
        self.config = Path(os.environ.get("AGENTWORKS_MEMORY_CONFIG") or base / ".config/agentworks/memory.json")
        self.state = Path(os.environ.get("AGENTWORKS_MEMORY_STATE") or base / ".local/state/agentworks-memory")
        self.deja = os.environ.get("AGENTWORKS_MEMORY_DEJA") or DEJA

    def scope(self, name: str) -> Path:
        return self.state / "scopes" / name


def load_config(paths: Paths) -> dict:
    try:
        info = paths.config.lstat()
        data = json.loads(paths.config.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise MemoryError_(f"no configuration at {paths.config}") from None
    except (OSError, ValueError) as exc:
        raise MemoryError_(f"cannot read {paths.config}: {exc}") from None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise MemoryError_(f"{paths.config} must be your own file, not writable by others")
    scopes = data.get("scopes")
    if not isinstance(scopes, dict) or not scopes:
        raise MemoryError_("name at least one scope")
    for name, scope in scopes.items():
        if not SCOPE.fullmatch(name):
            raise MemoryError_(f"invalid scope name {name!r}")
        unknown = set(scope) - {"omnigent_projects", "native_projects", "data_class"}
        if unknown:
            raise MemoryError_(f"scope {name}: unknown keys {sorted(unknown)}")
        for key in ("omnigent_projects", "native_projects"):
            values = scope.get(key, [])
            if not isinstance(values, list) or not all(isinstance(v, str) and v and v != "*" for v in values):
                raise MemoryError_(f"scope {name}: {key} lists exact project names")
    stores = data.get("native_stores", list(STORES))
    if not isinstance(stores, list) or set(stores) - set(STORES):
        raise MemoryError_(f"native_stores may name only {', '.join(STORES)}")
    data["native_stores"] = stores
    return data


def token_for(server: str, paths: Paths) -> str | None:
    """This account's stored Omnigent login for ``server``; None on a single-user loopback server."""
    found = os.environ.get("OMNIGENT_REMOTE_AUTH_TOKEN")
    if found:
        return found
    try:
        data_dir = Path(os.environ.get("OMNIGENT_DATA_DIR") or paths.home / ".omnigent")
        record = json.loads((data_dir / "auth_tokens.json").read_text(encoding="utf-8")).get(server.rstrip("/"))
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(record, dict):
        return None
    expires = record.get("expires_at")
    if isinstance(expires, (int, float)) and expires <= time.time() + 30:
        raise MemoryError_(f"the Omnigent login expired; run: omnigent login {server}")
    return record.get("token")


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


def write_private(path: Path, text: str) -> None:
    private_dir(path.parent)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=".new-")
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        out.write(text)
    os.replace(name, path)


def iso(value) -> str:
    if not isinstance(value, (int, float)):
        value = 0
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pages(api, path, query):
    after = None
    while True:
        page = api.call("GET", path, query=dict(query, limit=100, **({"after": after} if after else {})))
        yield from page.get("data", [])
        after = page.get("last_id")
        if not page.get("has_more") or not after:
            return


def session_records(api, session: dict, project: str) -> list[dict]:
    """One conversation's messages. Tool calls and their output are left out."""
    sid = session["id"]
    labels = session.get("labels") or {}
    origin = " | imported from ChatGPT" if labels.get(CHATGPT_LABEL) == "chatgpt" else ""
    title = " ".join(str(session.get("title") or "untitled").split())[:120]
    # Dejavu renames imported sessions, so provenance travels in the text itself.
    head = f"[Omnigent {sid} | project {project} | {title}{origin}]\n"
    records = []
    for item in pages(api, omni.session_path(sid, "/items"), {"order": "asc"}):
        role = item.get("role") or (item.get("data") or {}).get("role")
        if item.get("type") != "message" or role not in ("user", "assistant"):
            continue
        text = omni.SECRET.sub("[redacted]", omni.text_of(item)).strip()
        if text:
            records.append({"harness": "omnigent", "session_id": sid, "project": project, "role": role,
                            "text": head + text[:MAX_TEXT], "time": iso(item.get("created_at"))})
    return records


def omnigent_records(api, projects: list[str], cache: Path) -> tuple[dict[str, list[dict]], int]:
    """Records by project. Unchanged conversations come from the cache; returns (records, fetched)."""
    found, fetched, keep = {}, 0, set()
    private_dir(cache)
    for project in projects:
        rows = found.setdefault(project, [])
        for session in pages(api, "/sessions", {"project": project, "include_archived": "true"}):
            entry = cache / (hashlib.sha256(f"{project}\0{session['id']}".encode()).hexdigest()[:32] + ".json")
            keep.add(entry.name)
            stamp = [session.get("updated_at"), session.get("title")]
            try:
                cached = json.loads(entry.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cached = {}
            if stamp[0] is None or cached.get("stamp") != stamp:
                cached = {"stamp": stamp, "records": session_records(api, session, project)}
                write_private(entry, json.dumps(cached))
                fetched += 1
            rows.extend(cached["records"])
    for stale in cache.glob("*.json"):  # deleted or moved conversations leave the indexes
        if stale.name not in keep:
            stale.unlink()
    return found, fetched


def deja_env(paths: Paths, user_home: Path, index: Path, stores: list[str]) -> dict[str, str]:
    """A minimal environment: no inherited DEJA_* setting, no network checks."""
    policy = paths.state / "policy.json"
    if not policy.exists():
        write_private(policy, json.dumps({"auto_index": False, "write": {"*": False}}))
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(user_home), "LANG": "C.UTF-8",
           "DEJA_OFFLINE": "1", "DEJA_INDEX_DIR": str(index), "DEJA_POLICY_FILE": str(policy)}
    if stores:
        env["DEJA_STORES"] = ",".join(stores)
    return env


def run_deja(paths: Paths, env: dict, *args: str) -> None:
    try:
        done = subprocess.run([paths.deja, *args], env=env, capture_output=True, text=True, timeout=1800,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MemoryError_(f"deja {args[0]}: {exc}") from None
    if done.returncode:
        raise MemoryError_(f"deja {' '.join(args[:2])} failed: {done.stderr.strip()[-400:]}")


def native_records(paths: Paths, stores: list[str]) -> list[dict]:
    """Every native message of this account, redacted by Dejavu. Filtered per scope by the caller."""
    if not stores:
        return []
    env = deja_env(paths, paths.home, paths.state / "native-index", stores)
    run_deja(paths, env, "index")
    with tempfile.TemporaryDirectory(dir=private_dir(paths.state), prefix=".export-") as out:
        run_deja(paths, env, "sync", "export", out, "--full", "--defer-watermark")
        records = []
        for batch in sorted(Path(out).glob("*.jsonl")):
            with open(batch, encoding="utf-8") as handle:
                records += [json.loads(line) for line in handle if line.strip()]
    return records


def build_scope(paths: Paths, name: str, records: list[dict]) -> None:
    """Build the scope's index beside the old one, then swap. Removed history does not survive a build."""
    target = paths.scope(name)
    private_dir(target.parent)
    work = Path(tempfile.mkdtemp(dir=target.parent, prefix=f".{name}-"))
    try:
        private_dir(work / "batch")
        private_dir(work / "home")  # empty: the build can see no native store
        write_private(work / "batch/records.jsonl", "".join(json.dumps(r) + "\n" for r in records))
        env = deja_env(paths, work / "home", work / "index", [])
        run_deja(paths, env, "sync", "import", str(work / "batch"))
        shutil.rmtree(work / "batch")  # the index is the only derived copy that is kept
        write_private(work / "built.json", json.dumps({"built_at": time.time(), "records": len(records)}))
        old = target.with_name(f".{name}-old")
        shutil.rmtree(old, ignore_errors=True)
        if target.exists():
            os.replace(target, old)
        os.replace(work, target)
        shutil.rmtree(old, ignore_errors=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def sync(paths: Paths, config: dict) -> dict:
    private_dir(paths.state)
    with open(paths.state / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        started = time.monotonic()
        report = {"at": time.time(), "ok": False, "scopes": {}}
        try:
            projects = sorted({p for s in config["scopes"].values() for p in s.get("omnigent_projects", [])})
            by_project = {}
            if projects:
                server = config.get("server")
                if not server:
                    raise MemoryError_("name the Omnigent server in the configuration")
                api = omni.Api(server, token_for(server, paths))
                by_project, report["conversations_fetched"] = omnigent_records(api, projects, paths.state / "cache")
            wants_native = any(s.get("native_projects") for s in config["scopes"].values())
            native = native_records(paths, config["native_stores"] if wants_native else [])
            for name, scope in config["scopes"].items():
                allowed = set(scope.get("native_projects", []))
                records = [r for p in scope.get("omnigent_projects", []) for r in by_project.get(p, [])]
                records += [r for r in native if r.get("project") in allowed]
                build_scope(paths, name, records)
                report["scopes"][name] = {"records": len(records),
                                          "conversations": len({(r["harness"], r["session_id"]) for r in records})}
            for extra in (paths.state / "scopes").iterdir():
                if extra.name not in config["scopes"]:  # a withdrawn scope must not stay searchable
                    shutil.rmtree(extra, ignore_errors=True)
            report["ok"] = True
        except (MemoryError_, omni.OmnigentError, OSError, ValueError, KeyError) as exc:
            report["error"] = str(exc)
        report["seconds"] = round(time.monotonic() - started, 2)
        write_private(paths.state / "status.json", json.dumps(report, indent=2))
    return report


def serve(paths: Paths, name: str) -> None:
    """Replace this process with the search-only MCP server of one configured scope."""
    config = load_config(paths)
    if name not in config["scopes"]:
        raise MemoryError_(f"scope {name!r} is not configured for this account")
    built = paths.scope(name) / "built.json"
    try:
        age = time.time() - json.loads(built.read_text(encoding="utf-8"))["built_at"]
    except (OSError, ValueError, KeyError):
        report = sync(paths, config)
        if not built.exists():
            raise MemoryError_(f"no index for {name}: {report.get('error', 'build failed')}") from None
        age = 0
    if age > STALE_SECONDS:  # refresh behind this session; it is searched by the next one
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "sync"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    target = paths.scope(name)
    env = deja_env(paths, target / "home", target / "index", [])
    os.execve(paths.deja, [paths.deja, "mcp", "--context-search"], env)


def status(paths: Paths, config: dict) -> dict:
    try:
        report = json.loads((paths.state / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = {"ok": False, "error": "never synchronised"}
    report["deja"] = paths.deja if os.access(paths.deja, os.X_OK) else "not installed"
    report["configured_scopes"] = sorted(config["scopes"])
    report["age_seconds"] = round(time.time() - report["at"]) if "at" in report else None
    report["ok"] = bool(report.get("ok")) and report["deja"] != "not installed"
    return report


def projects(paths: Paths, config: dict) -> dict:
    """Names that can be put in a scope. Reads names only."""
    out = {"native": sorted({r.get("project", "") for r in native_records(paths, config["native_stores"])})}
    server = config.get("server")
    if server:
        api = omni.Api(server, token_for(server, paths))
        out["omnigent"] = sorted(p["name"] for p in api.call("GET", "/projects").get("data", []))
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sync", help="rebuild every scope's index")
    sub.add_parser("status", help="last synchronisation and index sizes")
    sub.add_parser("projects", help="project names available to scopes")
    sub.add_parser("serve", help="search-only MCP server for one scope").add_argument("scope")
    args = parser.parse_args(argv)
    os.umask(0o077)
    paths = Paths()
    try:
        if args.command == "serve":
            serve(paths, args.scope)
        config = load_config(paths)
        out = {"sync": sync, "status": status, "projects": projects}[args.command](paths, config)
    except (MemoryError_, omni.OmnigentError, OSError) as exc:
        print(f"agentworks-memory: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2))
    return 0 if out.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
