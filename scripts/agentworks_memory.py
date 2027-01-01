#!/usr/bin/env python3
"""Scoped, read-only history recall for Omnigent chat agents and workers, through Dejavu (#368, #208).

Omnigent and each harness stay the only authoritative stores. For every configured scope this builds a
separate, disposable Dejavu index that holds that scope's records and nothing else: Omnigent conversations of
the named projects (read through the server API with this account's own token) and native transcripts of the
named native projects. ``serve SCOPE`` exposes one index through Dejavu's search-only MCP server.

The boundary between scopes is what each index contains. Dejavu's client policy is self-declared and is not
relied on. A scope is served only to a consumer its ``disclose_to`` names. Archived conversations stay
searchable; before every search, a conversation that was deleted or left the scope forces a rebuild first. Sessions of one Linux account can still read each other's files; separate accounts for that.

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
OMNIGENT_PYTHON = ".local/opt/omnigent-v0.24.0/bin/python"
# Omnigent's own refresh: it rotates the stored grant under the same file lock the host service and CLI use.
REFRESH = "import sys; from omnigent.cli_auth import refresh_stored_token as r; sys.stdout.write(r(sys.argv[1]) or '')"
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
        unknown = set(scope) - {"omnigent_projects", "native_projects", "data_class", "disclose_to"}
        if unknown:
            raise MemoryError_(f"scope {name}: unknown keys {sorted(unknown)}")
        for key in ("omnigent_projects", "native_projects", "disclose_to"):
            values = scope.get(key, [])
            if not isinstance(values, list) or not all(isinstance(v, str) and v and v != "*" for v in values):
                raise MemoryError_(f"scope {name}: {key} lists exact names")
    stores = data.get("native_stores", list(STORES))
    if not isinstance(stores, list) or set(stores) - set(STORES):
        raise MemoryError_(f"native_stores may name only {', '.join(STORES)}")
    data["native_stores"] = stores
    return data


def refresh_token(server: str, paths: Paths) -> str | None:
    """A new access token from this account's stored login grant, or None when the server will not give one."""
    python = os.environ.get("AGENTWORKS_MEMORY_OMNIGENT_PYTHON") or str(paths.home / OMNIGENT_PYTHON)
    env = {"HOME": str(paths.home), "PATH": "/usr/local/bin:/usr/bin:/bin"}
    if os.environ.get("OMNIGENT_DATA_DIR"):
        env["OMNIGENT_DATA_DIR"] = os.environ["OMNIGENT_DATA_DIR"]
    try:
        done = subprocess.run([python, "-I", "-c", REFRESH, server.rstrip("/")], env=env, capture_output=True,
                              text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() or None if done.returncode == 0 else None


def token_for(server: str, paths: Paths) -> str | None:
    """This account's stored Omnigent login for ``server``; None on a single-user loopback server.

    An expired login is renewed with its refresh grant when the server issued one. Otherwise a person has to sign
    in again, and nothing is searched until they have.
    """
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
        renewed = refresh_token(server, paths) if record.get("refresh_token") else None
        if renewed:
            return renewed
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
        for session in pages(api, "/sessions", {"project": project, "include_archived": "true", "visibility": "mine"}):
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


def native_files(paths: Paths, stores: list[str]) -> set[str]:
    """Transcript files whose disappearance means history was deleted. OpenCode's database is rebuilt on age."""
    found = set()
    for store, pattern in (("claude", ".claude/projects/*/*.jsonl"), ("codex", ".codex/sessions/**/*.jsonl")):
        if store in stores:
            found.update(str(p) for p in paths.home.glob(pattern))
    return found


def membership(api, projects: list[str]) -> dict[tuple[str, str], list]:
    """Each conversation in these projects with what changes when its content or name does."""
    return {(project, session["id"]): [session.get("updated_at"), session.get("title")] for project in projects
            for session in pages(api, "/sessions", {"project": project, "include_archived": "true", "visibility": "mine"})}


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
    # Built fresh: Dejavu keeps history whose transcript was removed, and deleted history must not return.
    shutil.rmtree(paths.state / "native-index", ignore_errors=True)
    env = deja_env(paths, paths.home, paths.state / "native-index", stores)
    run_deja(paths, env, "index")
    with tempfile.TemporaryDirectory(dir=private_dir(paths.state), prefix=".export-") as out:
        run_deja(paths, env, "sync", "export", out, "--full", "--defer-watermark")
        records = []
        for batch in sorted(Path(out).glob("*.jsonl")):
            with open(batch, encoding="utf-8") as handle:
                records += [json.loads(line) for line in handle if line.strip()]
    return records


def build_scope(paths: Paths, name: str, records: list[dict], sources: dict) -> None:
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
        write_private(work / "built.json", json.dumps({"built_at": time.time(), "records": len(records), **sources}))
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
            by_project, members = {}, {}
            if projects:
                server = config.get("server")
                if not server:
                    raise MemoryError_("name the Omnigent server in the configuration")
                api = omni.Api(server, token_for(server, paths))
                members = membership(api, projects)  # read first: a later change then shows as a change
                by_project, report["conversations_fetched"] = omnigent_records(api, projects, paths.state / "cache")
            wants_native = any(s.get("native_projects") for s in config["scopes"].values())
            files = native_files(paths, config["native_stores"] if wants_native else [])
            native = native_records(paths, config["native_stores"] if wants_native else [])
            for name, scope in config["scopes"].items():
                allowed = set(scope.get("native_projects", []))
                records = [r for p in scope.get("omnigent_projects", []) for r in by_project.get(p, [])]
                records += [r for r in native if r.get("project") in allowed]
                sources = {"omnigent": [[project, session, *stamp] for (project, session), stamp
                                        in sorted(members.items())
                                        if project in scope.get("omnigent_projects", [])],
                           "files": sorted(files) if allowed else []}
                build_scope(paths, name, records, sources)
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


def built(paths: Paths, name: str) -> dict | None:
    try:
        return json.loads((paths.scope(name) / "built.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def refresh(paths: Paths, config: dict, name: str) -> float:
    """Make the scope safe to search and return its build time. Raises rather than search unverified history."""
    scope = config["scopes"][name]
    info = built(paths, name)
    removed = info is None
    changed = False
    if info is not None:
        removed = any(not os.path.exists(f) for f in info.get("files", []))
        if scope.get("omnigent_projects") and not removed:
            indexed = {(row[0], row[1]): row[2:] for row in info.get("omnigent", [])}
            server = config.get("server") or ""
            api = omni.Api(server, token_for(server, paths))
            current = membership(api, scope["omnigent_projects"])
            removed = bool(set(indexed) - set(current))
            changed = any(indexed.get(key) != stamp for key, stamp in current.items())
    if removed:
        report = sync(paths, config)
        if not report["ok"]:
            # The old index may hold deleted history: it is removed, never searched.
            shutil.rmtree(paths.scope(name), ignore_errors=True)
            raise MemoryError_(f"the history could not be rebuilt: {report.get('error', 'unknown error')}")
        info = built(paths, name)
    elif changed:
        # Something said moments ago should be found. Nothing was deleted, so the old index stays usable if
        # this fails.
        sync(paths, config)
        info = built(paths, name) or info
    elif time.time() - info["built_at"] > STALE_SECONDS:  # harness transcripts: rebuild behind this search
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "sync"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return info["built_at"]


class Search:
    """One ``deja mcp --context-search`` child over the current index of a scope."""

    def __init__(self, paths: Paths, name: str):
        self.paths, self.name, self.child, self.built_at, self.hello = paths, name, None, None, []

    def close(self) -> None:
        if self.child:
            self.child.stdin.close()
            try:
                self.child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.child.kill()
            self.child = None

    def send(self, message: dict) -> dict | None:
        """Forward one JSON-RPC message; the reply for a request, None for a notification."""
        self.child.stdin.write(json.dumps(message) + "\n")
        self.child.stdin.flush()
        if "id" not in message:
            return None
        for line in self.child.stdout:
            reply = json.loads(line)
            if reply.get("id") == message["id"]:
                return reply
        raise MemoryError_("the search process ended")

    def start(self, built_at) -> None:
        self.close()
        target = self.paths.scope(self.name)
        env = deja_env(self.paths, target / "home", target / "index", [])
        self.child = subprocess.Popen([self.paths.deja, "mcp", "--context-search"], env=env, text=True,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.built_at = built_at
        for message in self.hello:  # a restarted child needs the handshake the client already made
            self.send(message)


def serve(paths: Paths, name: str, consumer: str, source=None, sink=None) -> None:
    """The search-only MCP server of one configured scope, for one permitted consumer."""
    source, sink = source or sys.stdin, sink or sys.stdout
    config = load_config(paths)
    if name not in config["scopes"]:
        raise MemoryError_(f"scope {name!r} is not configured for this account")
    if consumer not in config["scopes"][name].get("disclose_to", []):
        raise MemoryError_(f"scope {name!r} may not be given to {consumer!r}; add it to the scope's disclose_to")
    search = Search(paths, name)
    search.start(refresh(paths, config, name))
    try:
        for line in source:
            if not line.strip():
                continue
            message = json.loads(line)
            method = message.get("method")
            try:
                if method == "tools/call":
                    config = load_config(paths)  # a withdrawn permission or scope applies to open conversations
                    if consumer not in config["scopes"].get(name, {}).get("disclose_to", []):
                        raise MemoryError_("this history is no longer permitted here")
                    built_at = refresh(paths, config, name)
                    if built_at != search.built_at:
                        search.start(built_at)
                reply = search.send(message)
                if method in ("initialize", "notifications/initialized"):
                    search.hello.append(message)
            except (MemoryError_, omni.OmnigentError, OSError, ValueError) as exc:
                reply = {"jsonrpc": "2.0", "id": message.get("id"), "result": {
                    "isError": True, "content": [{"type": "text", "text": f"History search unavailable: {exc}"}]}}
            if reply is not None:
                sink.write(json.dumps(reply) + "\n")
                sink.flush()
    finally:
        search.close()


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
    v = sub.add_parser("serve", help="search-only MCP server for one scope")
    v.add_argument("scope")
    v.add_argument("--for", dest="consumer", required=True, help="who receives results, as listed in disclose_to")
    args = parser.parse_args(argv)
    os.umask(0o077)
    paths = Paths()
    try:
        if args.command == "serve":
            serve(paths, args.scope, args.consumer)
            return 0
        config = load_config(paths)
        out = {"sync": sync, "status": status, "projects": projects}[args.command](paths, config)
    except (MemoryError_, omni.OmnigentError, OSError) as exc:
        print(f"agentworks-memory: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2))
    return 0 if out.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
