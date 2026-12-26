#!/usr/bin/env python3
"""An isolated Omnigent server and host daemon for local-model qualification sessions (#286).

Real Omnigent sessions, separate from every other installation: own HOME, database, loopback port and enforcement in
``enforce`` mode. All three processes send other traffic to a proxy that refuses and logs everything, so a hosted
model or catalog cannot be reached by accident (cooperative proxy settings, not a network sandbox). Used by
``ai_dell_campaign.py``; ``deny-proxy`` is the refusing proxy itself.
"""

import http.client
import http.server
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import socketserver
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

_HERE = Path(__file__).resolve().parent
ENFORCEMENT = _HERE.parent / "docker" / "omnigent" / "enforcement"
STATE = "stack.json"
PROVIDER = "ollama-dell"


class StackError(RuntimeError):
    def __init__(self, code, detail):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


class Api:
    def __init__(self, url, timeout=60):
        self.url, self.timeout = url, timeout
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, method, path, body=None):
        request = urllib.request.Request(self.url + path, method=method, headers={"Content-Type": "application/json"},
                                         data=None if body is None else json.dumps(body).encode())
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw.strip().startswith((b"{", b"[")) else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            return exc.code, json.loads(raw) if raw.strip().startswith(b"{") else {"raw": raw[:300].decode("utf-8", "replace")}
        except OSError:
            return 0, {}


class _Deny(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline(2000).decode("latin-1").strip()
        with open(self.server.log_path, "a") as fh:
            fh.write(f"{int(time.time())} {line}\n")
        self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")


def deny_proxy(port, log_path):
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    server = socketserver.ThreadingTCPServer(("127.0.0.1", port), _Deny)
    server.log_path = log_path
    server.serve_forever()


# What a sandboxed session may ask of the inference server: chat and listings. Never pull, create, copy or delete.
INFERENCE_ALLOWED = {("GET", "/api/version"), ("GET", "/api/status"), ("GET", "/api/tags"), ("GET", "/api/ps"),
                     ("POST", "/v1/chat/completions")}
MASKED = ("/home", "/tmp", "/var/tmp", "/run", "/srv", "/mnt", "/media", "/root")


def _pump(source, sink):
    try:
        while True:
            data = source.recv(65536)
            if not data:
                break
            sink.sendall(data)
    except OSError:
        pass
    finally:
        try:
            sink.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class _Relay(socketserver.BaseRequestHandler):
    def handle(self):
        family, address = self.server.target
        with socket.socket(family, socket.SOCK_STREAM) as upstream:
            upstream.connect(address)
            back = threading.Thread(target=_pump, args=(upstream, self.request), daemon=True)
            back.start()
            _pump(self.request, upstream)
            back.join()


class _TcpRelay(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True


class _UnixRelay(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


class _InferenceFilter(http.server.BaseHTTPRequestHandler):
    """Unix-socket side of the inference relay: one allow-listed request per connection."""

    def log_message(self, *args):
        pass

    def address_string(self):
        return "sandbox"

    def _forward(self):
        self.close_connection = True
        if (self.command, self.path) not in INFERENCE_ALLOWED:
            with open(self.server.log_path, "a") as fh:
                fh.write(f"{int(time.time())} REFUSED {self.command} {self.path[:200]}\n")
            self.send_error(403, "not an inference or listing request")
            return
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        upstream = http.client.HTTPConnection(*self.server.endpoint, timeout=6 * 3600)
        try:
            upstream.request(self.command, self.path, body=body or None,
                             headers={"Content-Type": self.headers.get("Content-Type") or "application/json"})
            response = upstream.getresponse()
            self.send_response(response.status)
            self.send_header("Content-Type", response.getheader("Content-Type") or "application/json")
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                data = response.read1(65536)
                if not data:
                    break
                self.wfile.write(data)
                self.wfile.flush()
        except OSError:
            pass                          # either side went away; closing the upstream cancels the inference
        finally:
            upstream.close()

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_PATCH = _forward


def serve_outside(server_port, proxy_port, endpoint, directory):
    """Host side of the sandbox: unix sockets for the Omnigent server, the deny log and filtered inference."""
    directory = Path(directory)
    host, port = endpoint.split("//", 1)[1].rsplit(":", 1)
    servers = []
    for name, target in (("server", server_port), ("proxy", proxy_port)):
        path = directory / f"{name}.sock"
        path.unlink(missing_ok=True)
        relay = _UnixRelay(str(path), _Relay)
        relay.target = (socket.AF_INET, ("127.0.0.1", target))
        servers.append(relay)
    path = directory / "inference.sock"
    path.unlink(missing_ok=True)
    filtered = _UnixRelay(str(path), _InferenceFilter)
    filtered.endpoint, filtered.log_path = (host, int(port)), directory.parent / "log" / "egress.log"
    servers.append(filtered)
    for server in servers[:-1]:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    servers[-1].serve_forever()


def sandbox_entry(socket_dir, ports, command):
    """First process inside the sandbox: loopback listeners for exactly the relayed ports, then the daemon."""
    if os.fork() == 0:
        servers = []
        for port, name in ports:
            relay = _TcpRelay(("127.0.0.1", int(port)), _Relay)
            relay.target = (socket.AF_UNIX, str(Path(socket_dir) / f"{name}.sock"))
            servers.append(relay)
        for server in servers[:-1]:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        servers[-1].serve_forever()
        os._exit(0)
    for port, _ in ports:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", int(port)), timeout=1).close()
                break
            except OSError:
                time.sleep(0.05)
    os.execv(command[0], command)


def sandbox_argv(readable, writable):
    """bubblewrap: the system read-only, every user and runtime directory hidden, its own network and processes."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise StackError("sandbox_unavailable", "bubblewrap (bwrap) is required to run model-driven tools")
    argv = [bwrap, "--unshare-net", "--unshare-pid", "--unshare-ipc", "--ro-bind", "/", "/",
            "--proc", "/proc", "--dev", "/dev"]
    for path in MASKED:
        if os.path.isdir(path) and not os.path.islink(path):
            argv += ["--tmpfs", path]
    for flag, paths in (("--ro-bind", readable), ("--bind", writable)):
        for path in paths:
            argv += [flag, str(path), str(path)]
    return argv


def daemon_pid(url):
    """The host daemon itself (inside the sandbox it is not the process that was spawned)."""
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if url.encode() in argv and b"host" in argv and b"--server" in argv and argv[0].endswith((b"python", b"omnigent")) \
                and b"sandbox-entry" not in argv and not argv[0].endswith(b"bwrap"):
            return int(entry.name)
    return None


def opencode_config(endpoint, models):
    """The account-level config of the isolated HOME: the local provider only, every other provider denied."""
    return {"$schema": "https://opencode.ai/config.json",
            "providers": {PROVIDER: {"name": "Dell (local)", "package": "@opencode/ai/providers/openai-compatible",
                                     "settings": {"baseURL": endpoint + "/v1", "apiKey": "local-only"},
                                     "models": {m: {"name": m} for m in models}}},
            "policies": [{"action": "provider.use", "resource": "*", "effect": "deny"},
                         {"action": "provider.use", "resource": PROVIDER, "effect": "allow"}]}


def _cmdline(pid):
    try:
        return (Path("/proc") / str(pid) / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


def _start_time(pid):
    try:
        return (Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def alive(entry):
    """True only for the very process that was started (a reused PID has another start time)."""
    return bool(entry) and _start_time(entry["pid"]) == entry["started"]


def load(directory):
    try:
        return json.loads((Path(directory) / STATE).read_text())
    except (OSError, ValueError):
        return None


def down(directory):
    state = load(directory)
    if not state:
        return []
    stopped = []
    for name in ("host", "relay", "server", "proxy"):
        entry = state["processes"].get(name)
        if not alive(entry):
            continue
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(entry["pid"], sig)
            except ProcessLookupError:
                break
            deadline = time.monotonic() + 10
            while alive(entry) and time.monotonic() < deadline:
                try:
                    os.waitpid(entry["pid"], os.WNOHANG)
                except ChildProcessError:
                    pass
                if _cmdline(entry["pid"]) == "":
                    break
                time.sleep(0.2)
            if _cmdline(entry["pid"]) == "":
                break
        stopped.append(name)
    return stopped


def sandbox_issuer_uids(registry, issuer_uids):
    """The issuer uids as the sandboxed host gate will see them.

    The sandbox's user namespace shows every other account's files as the overflow uid, root's included. Ownership is
    therefore checked here, outside, where it is real; the registry is then mounted read-only and only its owner can
    add entries to it.
    """
    trusted = {int(x) for x in issuer_uids.split(",") if x.strip()}
    try:
        info = os.lstat(registry)
    except OSError:
        raise StackError("registry_unusable", f"{registry} is missing or unreadable") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid not in trusted or info.st_mode & 0o022:
        raise StackError("registry_unusable", f"{registry} is not exclusively writable by the issuer")
    if info.st_uid == os.getuid():
        return issuer_uids
    return str(int(Path("/proc/sys/kernel/overflowuid").read_text()))


def up(directory, *, endpoint, models, omnigent_prefix, opencode_bin, registry, issuer_uids, port=6799,
       proxy_port=6798, enforcement=None, sandbox=True, shared=()):
    directory = Path(directory).resolve()
    state = load(directory)
    if state and any(alive(p) for p in state["processes"].values()):
        raise StackError("stack_running", "stop it first with 'stack down'")
    omnigent = Path(omnigent_prefix).expanduser() / "bin" / "omnigent"
    opencode_bin = Path(opencode_bin).expanduser().resolve()
    for required in (omnigent, opencode_bin / "opencode"):
        if not required.exists():
            raise StackError("runtime_missing", f"{required} is not installed")
    enforcement = Path(enforcement or ENFORCEMENT)
    host_uids = sandbox_issuer_uids(registry, issuer_uids) if sandbox else issuer_uids
    for taken in (port, proxy_port):       # never adopt somebody else's server as this stack's
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", taken))
            except OSError:
                raise StackError("port_in_use", f"127.0.0.1:{taken} is taken; choose another port") from None
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in ("home/.config/opencode", "srvhome", "authz-state", "log", "sockets", "work"):
        (directory / name).mkdir(parents=True, exist_ok=True, mode=0o700)
    (directory / "home/.config/opencode/opencode.json").write_text(json.dumps(opencode_config(endpoint, models), indent=1))
    url, proxy = f"http://127.0.0.1:{port}", f"http://127.0.0.1:{proxy_port}"
    base = {"PATH": f"{opencode_bin}:/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "TERM": "xterm-256color",
            "USER": os.environ.get("USER", ""), "LOGNAME": os.environ.get("LOGNAME", ""),
            "PYTHONPATH": str(enforcement), "ROOTEDOPS_AUTHZ_REGISTRY": str(registry),
            "ROOTEDOPS_AUTHZ_ISSUER_UIDS": issuer_uids, "ROOTEDOPS_ALLOW_QUALIFICATION": "1",
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost", "HTTP_PROXY": proxy, "HTTPS_PROXY": proxy, "http_proxy": proxy,
            "https_proxy": proxy, "OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OMNIGENT_TELEMETRY_DISABLED": "1", "DO_NOT_TRACK": "1", "GIT_AUTHOR_NAME": "qualification-worker",
            "GIT_AUTHOR_EMAIL": "worker@invalid", "GIT_COMMITTER_NAME": "qualification-worker",
            "GIT_COMMITTER_EMAIL": "worker@invalid"}
    processes = {}

    def spawn(name, argv, env):
        with open(directory / "log" / f"{name}.log", "a") as log:
            proc = subprocess.Popen(argv, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                                    cwd=directory)
        processes[name] = {"pid": proc.pid, "started": _start_time(proc.pid)}
        (directory / STATE).write_text(json.dumps({"url": url, "endpoint": endpoint, "proxy_port": proxy_port,
                                                   "registry": str(registry), "issuer_uids": issuer_uids,
                                                   "home": str(directory / "home"), "processes": processes}, indent=1))

    api = Api(url, timeout=10)

    def wait(probe, what):
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            value = probe()
            if value:
                return value
            time.sleep(0.5)
        down(directory)
        raise StackError("stack_failed", f"timed out waiting for {what}; see {directory / 'log'}")

    spawn("proxy", [sys.executable, str(Path(__file__).resolve()), "deny-proxy", str(proxy_port),
                    str(directory / "log" / "egress.log")], {"PATH": "/usr/bin:/bin"})
    spawn("server", [str(omnigent), "server", "--host", "127.0.0.1", "-p", str(port), "--database-uri",
                     f"sqlite:///{directory}/chat.db", "--artifact-location", str(directory / "artifacts")],
          {**base, "HOME": str(directory / "srvhome"), "ROOTEDOPS_ENFORCEMENT": "enforce",
           "ROOTEDOPS_AUTHZ_STATE": str(directory / "authz-state")})
    wait(lambda: api.call("GET", "/health")[0] == 200, "server")
    daemon = [str(omnigent), "host", "--server", url, "--no-open", "--non-interactive"]
    if sandbox:
        inference_port = int(endpoint.rsplit(":", 1)[1])
        sockets = directory / "sockets"
        spawn("relay", [sys.executable, str(Path(__file__).resolve()), "relay", str(port), str(proxy_port), endpoint,
                        str(sockets)], {"PATH": "/usr/bin:/bin"})
        wait(lambda: (sockets / "inference.sock").exists(), "sandbox relay")
        script = Path(__file__).resolve()
        # Only this file from scripts/: the graders beside it hold the reference answers.
        readable = [omnigent.parent.parent, opencode_bin.parent, enforcement, script, sockets]
        readable.append(Path(registry))
        daemon = sandbox_argv(readable, [directory / "home", directory / "work", *shared]) + [
            "--chdir", str(directory / "work"), sys.executable, str(script), "sandbox-entry", str(sockets),
            f"{port}:server,{proxy_port}:proxy,{inference_port}:inference", *daemon]
    spawn("host", daemon,
          {**base, "HOME": str(directory / "home"), "ROOTEDOPS_HOST_ENFORCEMENT": "enforce",
           "ROOTEDOPS_EGRESS_PROXY": proxy, "TMPDIR": "/tmp", "ROOTEDOPS_AUTHZ_ISSUER_UIDS": host_uids})
    hosts = wait(lambda: [h for h in api.call("GET", "/v1/hosts")[1].get("hosts", []) if h["status"] == "online"],
                 "host daemon")
    state = load(directory)
    state.update(host_id=hosts[0]["host_id"], host_name=hosts[0].get("name"), daemon_pid=daemon_pid(url),
                 sandboxed=bool(sandbox))
    if not state["daemon_pid"]:
        down(directory)
        raise StackError("stack_failed", "the host daemon process cannot be identified")
    agents = api.call("GET", "/v1/agents")[1]
    state["agent_id"] = next((a["id"] for a in agents.get("data", agents) if a["name"] == "opencode-native-ui"), None)
    (directory / STATE).write_text(json.dumps(state, indent=1))
    if not state["agent_id"]:
        down(directory)
        raise StackError("stack_failed", "the server offers no native OpenCode agent")
    return state


if __name__ == "__main__":
    mode, rest = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else (None, [])
    if mode == "deny-proxy":
        deny_proxy(int(rest[0]), rest[1])
    elif mode == "relay":
        serve_outside(int(rest[0]), int(rest[1]), rest[2], rest[3])
    elif mode == "sandbox-entry":
        sandbox_entry(rest[0], [tuple(x.split(":")) for x in rest[1].split(",")], rest[2:])
    else:
        sys.exit("internal helper; the stack is managed by ai_dell_campaign.py")
