#!/usr/bin/env python3
"""Authenticated, read-only Omnigent v0.24.0 discovery and reconciliation client (#216).

Replaces operator-constructed capability files and session listings with
observations from the deployed server. Facts were read from the installed
upstream package (0.24.0, commit 0814a5599d516862ab6e1bfd5e5c09a31f76c559):

* Omnigent offers no read-only credential scope. Path-scoped tokens (device
  authorization grant, ``scope="sessions"``) reach only ``/health``,
  ``/v1/{agents,hosts,sessions,mcp,skills,runners,workflows}`` and the OAuth
  endpoints, with every HTTP method (server/auth.py). Read-only is therefore
  enforced here: this module can only issue ``GET`` to an allowlist of paths.
* The credential is an operator-approved device-grant access token stored in a
  private file. Omnigent's own token stores (``~/.omnigent``) are never read.
* ``/api/version`` is unauthenticated and is sent without a token.
* ``/v1/projects`` and ``/v1/harnesses`` are outside the scoped-token paths;
  ``/v1/sessions/projects`` is the scoped equivalent for projects. The harness
  capability catalog is not needed: per-host readiness comes from the host.
* ``GET /v1/hosts/{id}/harnesses/{h}/model-options`` supports only codex,
  pi, devin and claude harnesses (host/connect.py); OpenCode and Antigravity
  return an error, so their model catalog is recorded as unavailable.
* Hosts carry no Linux execution identity; the binding of host to account
  comes from the RootedOps routing policy and is verified against the host ID.
* ``GET /v1/sessions`` has no label, host or status filter; sessions are paged
  (``last_id``/``has_more``) and filtered on RootedOps labels here. A listing
  is complete only when every page was read; otherwise ``None`` is returned
  so reconciliation never infers that a dispatch did not happen.
"""

import argparse
import datetime as dt
import json
import os
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_HERE = Path(__file__).resolve().parent


def _load(name, filename):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, _HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


adapter = _load("ai_worker_omnigent_adapter", "ai_worker_omnigent_adapter.py")

DISCOVERY_KIND = "rootedops.omnigent_discovery"
SUPPORTED_VERSION = adapter.OMNIGENT_VERSION
PAGE_LIMIT = 100
MAX_PAGES = 50
MAX_RESPONSE = 8 * 1024 * 1024
TIMEOUT = 20
# Every request this client can make. Templates use {name} placeholders that
# are percent-encoded single path segments.
READ_ENDPOINTS = {
    "version": ("/api/version", False),
    "hosts": ("/v1/hosts", True),
    "host": ("/v1/hosts/{host_id}", True),
    "model_options": ("/v1/hosts/{host_id}/harnesses/{harness}/model-options", True),
    "runners": ("/v1/runners", True),
    "agents": ("/v1/agents", True),
    "sessions": ("/v1/sessions", True),
    "session": ("/v1/sessions/{session_id}", True),
    "session_projects": ("/v1/sessions/projects", True),
}
MODEL_OPTIONS_HARNESSES = ("codex-native", "claude-native", "pi-native", "devin-native")
OMNIGENT_PRIVATE_DIR = ".omnigent"


class ClientError(RuntimeError):
    def __init__(self, code, detail, **facts):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.facts = code, detail, facts

    def as_dict(self):
        out = {"error": self.code, "detail": self.detail}
        if self.facts:
            out["facts"] = self.facts
        return out


def utc_now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def load_token(path, *, home=None):
    """Read an operator-issued token from a private file; never an app's own store."""
    home = Path(home or Path.home()).resolve()
    raw = Path(path)
    if raw.is_symlink():
        raise ClientError("token_file_unsafe", "the token file must not be a symlink")
    real = raw.resolve()
    private = home / OMNIGENT_PRIVATE_DIR
    if real == private or private in real.parents:
        raise ClientError("token_source_refused", "Omnigent's own credential stores are never read; "
                          "use a token issued to this client through the device authorization grant")
    try:
        info = os.stat(real)
    except OSError:
        raise ClientError("token_file_missing", "the token file is not readable") from None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ClientError("token_file_unsafe", "the token file must be a regular 0600 file owned by this account")
    token = real.read_text(encoding="utf-8").strip()
    if not token or any(c.isspace() for c in token) or len(token) > 8192:
        raise ClientError("token_file_invalid", "the token file must hold one bearer token")
    return token


class ReadOnlyClient:
    """GET-only access to an allowlist of Omnigent read endpoints."""

    def __init__(self, base_url, token=None, *, opener=None, timeout=TIMEOUT):
        parts = urllib.parse.urlsplit(base_url or "")
        if parts.scheme not in ("https", "http") or not parts.netloc:
            raise ClientError("server_url_invalid", "an http(s) Omnigent server URL is required")
        if parts.scheme == "http" and parts.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ClientError("server_url_insecure", "a bearer token is sent only over https or loopback")
        self.base = f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"
        self._token = token
        self._open = opener or urllib.request.urlopen
        self.timeout = timeout
        self.requests = []  # (endpoint, path) audit trail; never contains the token

    def get(self, endpoint, query=None, **segments):
        if endpoint not in READ_ENDPOINTS:
            raise ClientError("endpoint_not_allowed", "the client only reads allowlisted endpoints",
                              endpoint=endpoint)
        template, authenticated = READ_ENDPOINTS[endpoint]
        path = template.format(**{k: urllib.parse.quote(str(v), safe="") for k, v in segments.items()})
        if query:
            path += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        headers = {"Accept": "application/json", "User-Agent": "rootedops-omnigent-discovery"}
        if authenticated:
            if not self._token:
                raise ClientError("token_required", "this endpoint needs the operator-issued token",
                                  endpoint=endpoint)
            headers["Authorization"] = "Bearer " + self._token
        request = urllib.request.Request(self.base + path, headers=headers, method="GET")
        self.requests.append((endpoint, path))
        try:
            with self._open(request, timeout=self.timeout) as response:
                body = response.read(MAX_RESPONSE + 1)
        except urllib.error.HTTPError as exc:
            code = {401: "unauthorized", 403: "forbidden", 404: "not_found", 409: "conflict"}.get(
                exc.code, "http_error")
            raise ClientError(code, f"GET {endpoint} returned HTTP {exc.code}", endpoint=endpoint,
                              status=exc.code) from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ClientError("server_unreachable", f"GET {endpoint} failed", endpoint=endpoint,
                              reason=type(exc).__name__) from None
        if len(body) > MAX_RESPONSE:
            raise ClientError("response_too_large", "oversized response", endpoint=endpoint)
        try:
            return json.loads(body.decode("utf-8"))
        except ValueError:
            raise ClientError("response_invalid", "response is not JSON", endpoint=endpoint) from None

    def paged(self, endpoint, query=None):
        """Follow ``last_id``/``has_more``; raise if the listing cannot be completed."""
        items, after = [], None
        for _ in range(MAX_PAGES):
            page = self.get(endpoint, dict(query or {}, limit=PAGE_LIMIT, after=after))
            data = page.get("data") if isinstance(page, dict) else None
            if not isinstance(data, list):
                raise ClientError("response_invalid", "paged response lacks data", endpoint=endpoint)
            items.extend(data)
            if not page.get("has_more"):
                return items
            after = page.get("last_id")
            if not after:
                raise ClientError("listing_incomplete", "has_more without a cursor", endpoint=endpoint)
        raise ClientError("listing_incomplete", "page limit reached", endpoint=endpoint, pages=MAX_PAGES)


# ------------------------------------------------------------- discovery

def verify_version(client):
    found = (client.get("version") or {}).get("version")
    if found != SUPPORTED_VERSION:
        raise ClientError("omnigent_version_unsupported", "the adapter is verified against Omnigent "
                          + SUPPORTED_VERSION, found=found)
    return found


PINNED_AGENT_PREFIX = "ro-"  # operator-listed pinned agents (scripts/ai_omnigent_agents.py)
NATIVE_WRAPPER_SUFFIX = "-native-ui"


def native_agents(agents):
    """Map harness -> the unique native wrapper agent ID, or None when ambiguous/absent.

    RootedOps pinned agents are also server built-ins with a native harness;
    they are excluded, and packaged ``*-native-ui`` wrappers are preferred, so
    registering pinned agents never makes the wrapper ambiguous.
    """
    by_harness = {}
    for agent in agents:
        if isinstance(agent, dict) and isinstance(agent.get("harness"), str) and agent.get("builtin"):
            name = agent.get("name") if isinstance(agent.get("name"), str) else ""
            if name.startswith(PINNED_AGENT_PREFIX):
                continue
            by_harness.setdefault(agent["harness"], []).append((agent.get("id"), name))
    out = {}
    for harness, rows in by_harness.items():
        wrappers = [r for r in rows if r[1].endswith(NATIVE_WRAPPER_SUFFIX)]
        rows = wrappers or rows
        out[harness] = rows[0][0] if len(rows) == 1 else None
    return out


def pinned_agents(agents):
    """Name -> {id, harness} for RootedOps pinned agents present on the server."""
    return {a["name"]: {"id": a.get("id"), "harness": a.get("harness")} for a in agents
            if isinstance(a, dict) and isinstance(a.get("name"), str) and a["name"].startswith(PINNED_AGENT_PREFIX)
            and a.get("builtin")}


def rootedops_sessions(client):
    """Complete RootedOps-labelled session snapshots, or ``None`` if any page failed."""
    try:
        listing = client.paged("sessions", {"include_archived": "true", "kind": "any", "visibility": "all",
                                            "order": "desc", "sort_by": "created_at"})
        out = []
        for item in listing:
            labels = (item or {}).get("labels") or {}
            if not labels.get(adapter.LABEL_DISPATCH):
                continue
            # List items omit pending_elicitations and last_task_error.
            snap = client.get("session", {"include_items": "false", "include_live_status": "false"},
                              session_id=item["id"])
            snap.setdefault("labels", labels)
            out.append(snap)
        return out
    except ClientError:
        return None


def discover(client, *, host_ids=None, now=None):
    """Read-only discovery snapshot of runners, hosts, agents, models, projects and sessions."""
    now = now or utc_now()
    snapshot = {"kind": DISCOVERY_KIND, "observed_at": now.isoformat(), "server": client.base,
                "omnigent_version": verify_version(client), "limitations": []}
    hosts = (client.get("hosts") or {}).get("hosts") or []
    if host_ids is not None:
        hosts = [h for h in hosts if h.get("host_id") in host_ids]
    snapshot["hosts"] = [{k: h.get(k) for k in ("host_id", "name", "status", "configured_harnesses",
                                                "harness_accounts", "gateway_inference")} for h in hosts]
    try:
        snapshot["runners"] = (client.get("runners") or {}).get("data") or []
    except ClientError as exc:
        snapshot["runners"] = None
        snapshot["limitations"].append({"code": "runners_unavailable", "detail": exc.code})
    agents = client.paged("agents")
    snapshot["agents"] = [{k: a.get(k) for k in ("id", "name", "harness", "builtin", "version")} for a in agents]
    snapshot["native_agents"] = native_agents(agents)
    snapshot["pinned_agents"] = pinned_agents(agents)
    snapshot["model_options"] = {}
    for host in hosts:
        options = snapshot["model_options"].setdefault(host["host_id"], {})
        for harness, ready in sorted((host.get("configured_harnesses") or {}).items()):
            if ready is not True:
                continue
            if harness not in MODEL_OPTIONS_HARNESSES:
                options[harness] = {"error": "unsupported_upstream", "models": None}
                continue
            if host.get("status") != "online":
                options[harness] = {"error": "host_offline", "models": None}
                continue
            try:
                options[harness] = client.get("model_options", host_id=host["host_id"], harness=harness)
            except ClientError as exc:
                options[harness] = {"error": exc.code, "models": None}
    try:
        snapshot["projects"] = client.get("session_projects")
    except ClientError as exc:
        snapshot["projects"] = None
        snapshot["limitations"].append({"code": "projects_unavailable", "detail": exc.code})
    sessions = rootedops_sessions(client)
    snapshot["sessions"] = sessions
    snapshot["sessions_complete"] = sessions is not None
    if sessions is None:
        snapshot["limitations"].append({"code": "session_listing_incomplete",
                                        "detail": "dispatch state cannot be confirmed from this snapshot"})
    return snapshot


def host_capabilities(snapshot, host_id, *, prerequisites=None, agent_pins=None):
    """Adapter capability view for one host, derived from a discovery snapshot."""
    host = next((h for h in snapshot["hosts"] if h.get("host_id") == host_id), None)
    if host is None:
        raise ClientError("host_not_registered", "the pinned Omnigent host is not registered for this account",
                          host_id=host_id)
    agents = dict(snapshot.get("native_agents") or {})
    known = {a["id"]: a for a in snapshot.get("agents") or []}
    for harness, agent_id in (agent_pins or {}).items():
        agent = known.get(agent_id)
        agents[harness] = agent_id if agent and agent.get("harness") == harness else None
    return adapter.capabilities_from_discovery(
        version=snapshot["omnigent_version"], host=host, harnesses=[], agents=agents,
        model_options=snapshot["model_options"].get(host_id, {}), discovered_at=snapshot["observed_at"],
        prerequisites=prerequisites)


def verify_host_bindings(snapshot, policy):
    """Compare RootedOps' host->account bindings with the registered hosts."""
    registered = {h["host_id"]: h for h in snapshot["hosts"]}
    out = []
    for host in policy.get("hosts", []):
        pinned = host.get("omnigent_host_id")
        entry = {"host_name": host["host_name"], "linux_account": host.get("linux_account"),
                 "omnigent_host_id": pinned, "execution_identity_source": "rootedops_policy"}
        found = registered.get(pinned)
        if not pinned:
            entry["status"] = "unpinned"
        elif found is None:
            entry["status"] = "not_registered"
        elif found.get("name") != host["host_name"]:
            entry.update(status="name_mismatch", registered_name=found.get("name"))
        else:
            entry["status"] = "online" if found.get("status") == "online" else "offline"
        out.append(entry)
    return out


def server_from_config(home=None):
    """Read only ``server`` from the runner config (no tokens)."""
    path = Path(home or Path.home()) / OMNIGENT_PRIVATE_DIR / "config.yaml"
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("server:"):
                return line.partition(":")[2].strip().strip("'\"") or None
    except OSError:
        return None
    return None


def build_parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--server", help="Omnigent server URL (default: server in ~/.omnigent/config.yaml)")
    p.add_argument("--token-file", help="private file holding the operator-issued device-grant access token")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("version", help="verify the server version (no token)")
    d = sub.add_parser("discover", help="emit a read-only discovery snapshot")
    d.add_argument("--host-id", action="append", help="limit to these host IDs")
    c = sub.add_parser("capabilities", help="emit adapter capabilities for one host")
    c.add_argument("--host-id", required=True)
    c.add_argument("--prerequisite", action="append", default=[], metavar="NAME=qualified",
                   help="operator-recorded host prerequisite (never inferred)")
    sub.add_parser("sessions", help="emit the complete RootedOps-labelled session listing for reconcile")
    one = sub.add_parser("session", help="emit one session snapshot (for ai_omnigent_agents.py check-session)")
    one.add_argument("--session-id", required=True)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        server = args.server or server_from_config()
        token = load_token(args.token_file) if args.token_file else None
        client = ReadOnlyClient(server, token)
        if args.command == "version":
            out = {"omnigent_version": verify_version(client)}
        elif args.command == "discover":
            out = discover(client, host_ids=set(args.host_id) if args.host_id else None)
        elif args.command == "capabilities":
            prereq = dict(item.split("=", 1) for item in args.prerequisite)
            out = host_capabilities(discover(client, host_ids={args.host_id}), args.host_id, prerequisites=prereq)
        elif args.command == "session":
            verify_version(client)
            out = client.get("session", {"include_items": "false", "include_live_status": "false"},
                             session_id=args.session_id)
        else:
            verify_version(client)
            out = rootedops_sessions(client)
            if out is None:
                raise ClientError("session_listing_incomplete", "not every page could be read; reconcile "
                                  "must run without a listing rather than on a partial one")
    except ClientError as exc:
        print(json.dumps(exc.as_dict(), sort_keys=True))
        return 2
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
