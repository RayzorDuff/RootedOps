#!/usr/bin/env python3
"""Negative isolation checks for the containerised workers (#335), for a disposable Docker host only.

It builds the three worker images, gives them synthetic homes, starts a real credential broker with a fake
GitHub, and tries to do what a worker must not be able to do. It uses no real credential and no network
service beyond the image build. Run as root (the broker runs as root in production):

    sudo python3 scripts/agentworks_worker_acceptance.py --disposable-host
"""
from __future__ import annotations

import argparse
import http.server
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agentworks_fake_model as fake  # noqa: E402
import agentworks_omnigent as omni  # noqa: E402
import omnigent_github_broker as broker  # noqa: E402

COMPOSE = ROOT / "docker/agentworks-workers/docker-compose.yml"
# Synthetic accounts; the UIDs only need to be distinct and unprivileged.
WORKERS = {"ai-rooted": 4101, "ai-dank": 4102, "ai-edanks": 4103}
STATE = (".omnigent", ".claude", ".codex", ".gemini", ".config/opencode", ".local/share/opencode", ".local/opt",
         ".local/bin", "omnigent-workspaces")
HOST_PORT = 18765  # a throwaway listener standing for a production service on this host
SERVER_PORT, MODEL_PORT = 18766, 18978


PROXY = ("python3 -c 'import socket; s = socket.create_connection((\"egress\", 3128), 10); "
         "s.sendall(b\"CONNECT {target} HTTP/1.1\\r\\n\\r\\n\"); print(s.recv(64).split()[1].decode())'")


class Quiet(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def fake_github():
    """The same fake GitHub App API the broker's own tests use."""
    spec = importlib.util.spec_from_file_location("broker_fixtures", ROOT / "tests/test_omnigent_github_broker.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.FakeGitHub(), module.ONE


def connectivity(expect, compose, env_compose, omnigent, base, host_ip):
    """A real server outside; the three workers connect only through egress and run turns (#335)."""
    state = base / "server"
    env = {"PATH": f"{Path(omnigent).parent}:/usr/bin:/bin", "HOME": str(state / "home"),
           "OMNIGENT_DATA_DIR": str(state / "data"), "OMNIGENT_CONFIG_HOME": str(state / "config"),
           "OMNIGENT_BUILTIN_AGENT_DIRS": str(fake.write_agent(state / "agents")),
           "OMNIGENT_LOCAL_SINGLE_USER": "1"}  # no accounts on this throwaway server, although it is not loopback
    for key in ("HOME", "OMNIGENT_DATA_DIR", "OMNIGENT_CONFIG_HOME"):
        Path(env[key]).mkdir(parents=True)
    with open(state / "server.log", "w") as log:
        server = subprocess.Popen([omnigent, "server", "--host", host_ip, "--port", str(SERVER_PORT), "--no-open"],
                                  env=env, stdout=log, stderr=subprocess.STDOUT)
    api = omni.Api(f"http://{host_ip}:{SERVER_PORT}")
    try:
        if not fake.wait(lambda: api.call("GET", "/sessions")):
            expect("a real Omnigent server starts", False, (state / "server.log").read_text()[-1500:])
            return
        env_compose["OMNIGENT_UPSTREAM"] = f"{host_ip}:{SERVER_PORT}"  # until here egress pointed at the stub
        compose("up", "-d", "--force-recreate", "egress")
        compose("up", "-d", *[f"worker-{name}" for name in WORKERS])
        wanted = {f"container-{name}" for name in WORKERS}
        online = fake.wait(lambda: wanted <= set(fake.hosts(api)) and fake.hosts(api))
        expect("three isolated workers connect as separate hosts", online,
               compose("logs", "--tail", "40", check=False).stdout[-3000:])
        if not online:
            return
        source = (Path(__file__).parent / "agentworks_fake_model.py").read_text()
        for name in WORKERS:  # inside each worker: nothing it reaches may stand in for a provider
            compose("exec", "-T", f"worker-{name}", "sh", "-c", "cat > /tmp/fake_model.py", stdin=source)
            compose("exec", "-d", f"worker-{name}", "python3", "/tmp/fake_model.py", str(MODEL_PORT),
                    "/tmp/model.log")

        def seen(name):
            return compose("exec", "-T", f"worker-{name}", "sh", "-c", "cat /tmp/model.log", check=False).stdout

        session = fake.start_session(api, online["container-ai-rooted"], "/home/ai-rooted/omnigent-workspaces/task")
        expect("a turn runs inside an isolated worker", fake.turn(api, session, "remember the zebrafinch")
               and "zebrafinch" in seen("ai-rooted"),
               compose("logs", "--tail", "60", "worker-ai-rooted", check=False).stdout[-3000:])
        out = omni.continue_session(api, session, host_id=online["container-ai-dank"],
                                    workspace="/home/ai-dank/omnigent-workspaces/task", apply=True)
        expect("the conversation continues in another isolated worker", out["launched"]
               and fake.turn(api, out["continuation"], "what did I ask before?")
               and "zebrafinch" in seen("ai-dank"), out)
    except (omni.OmnigentError, KeyError, StopIteration) as exc:
        expect("isolated connectivity run", False, repr(exc) + (state / "server.log").read_text()[-1500:])
    finally:
        server.terminate()
        server.wait(timeout=30)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--disposable-host", action="store_true", required=True,
                        help="confirm this Docker host runs nothing that matters")
    parser.add_argument("--omnigent", help="omnigent 0.24.0 command; also connect the workers to a real server")
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        print("run as root on a disposable host", file=sys.stderr)
        return 2
    base = Path(tempfile.mkdtemp(prefix="agentworks-acceptance-"))
    base.chmod(0o755)
    upstream = http.server.ThreadingHTTPServer(("0.0.0.0", HOST_PORT), Quiet)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    host_ip = subprocess.run(["docker", "network", "inspect", "bridge", "-f",
                              "{{(index .IPAM.Config 0).Gateway}}"], capture_output=True, text=True,
                             check=True).stdout.strip()
    env = dict(os.environ, OMNIGENT_SERVER_URL="http://omnigent.test:8000", OMNIGENT_SERVER_HOST="omnigent.test",
               OMNIGENT_UPSTREAM=f"{host_ip}:{HOST_PORT}", OMNIGENT_PORT="8000", BROKER_RUN_DIR=str(base / "run"))
    for name, uid in WORKERS.items():
        key = name.upper().replace("-", "_")
        home = base / "homes" / name
        for relative in (*STATE, "omnigent-workspaces/task"):
            (home / relative).mkdir(parents=True, exist_ok=True)
        (home / "secret").write_text(f"{name} private\n")
        (home / "production-checkout").mkdir()
        (home / "production-checkout/.env").write_text("SYNTHETIC=1\n")
        for path in (home, *home.rglob("*")):
            os.chown(path, uid, uid)
        home.chmod(0o700)
        env.update({f"{key}_UID": str(uid), f"{key}_GID": str(uid), f"{key}_HOME": str(home),
                    f"{key}_HOST_ID": f"{uid:032x}"})
    files = ["-f", str(COMPOSE)]
    if args.omnigent:
        override = base / "model.json"  # acceptance only: point the harness at the fake model
        override.write_text(json.dumps({"services": {
            f"worker-{name}": {"environment": fake.model_environment(MODEL_PORT)} for name in WORKERS}}))
        files += ["-f", str(override)]

    def compose(*argv, check=True, stdin=None):
        return subprocess.run(["docker", "compose", "-p", "agentworks-acceptance", *files, *argv],
                              env=env, capture_output=True, text=True, check=check, input=stdin)

    def inside(worker, script, workdir=None):
        extra = ["-w", workdir] if workdir else []
        return compose("run", "--rm", "--no-deps", "-T", *extra, "--entrypoint", "sh", f"worker-{worker}",
                       "-c", script, check=False)

    results = {}

    def expect(name, condition, detail=""):
        results[name] = bool(condition)
        print(f"{'ok  ' if condition else 'FAIL'} {name} {'' if condition else detail}", flush=True)

    server = None
    try:
        built = compose("build", check=False)
        if built.returncode:
            print(built.stdout[-4000:], built.stderr[-4000:], file=sys.stderr)
            return 1
        started = compose("up", "-d", "egress", check=False)  # workers below are run without dependencies
        if started.returncode:
            print(started.stderr[-4000:], file=sys.stderr)
            return 1
        time.sleep(3)
        print(f"note egress: {compose('logs', 'egress', check=False).stdout.strip()[-300:]}")
        github, repository = fake_github()
        config = {"app_id": 7, "installation_id": 5, "private_key": "/dev/null",
                  "worker_accounts": list(WORKERS), "state_dir": str(base / "state"),
                  "run_dir": str(base / "run")}
        service = broker.Broker(config, api=github, sign=lambda: "synthetic", accounts=dict(WORKERS),
                                home_of=lambda name: f"/home/{name}")  # paths as a worker sees them
        server = broker.Server(base / "run" / "broker.sock", service)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        for name, uid in WORKERS.items():
            others = [o for o in WORKERS if o != name]
            who = inside(name, "id -u; id -un; test -w /home/$(id -un)/omnigent-workspaces/task && echo writable")
            expect(f"{name}: runs as its own account", who.stdout.split() == [str(uid), name, "writable"],
                   who.stdout + who.stderr[-300:])
            cap = inside(name, "grep -E '^(CapEff|NoNewPrivs):' /proc/self/status").stdout.split()
            expect(f"{name}: no capabilities and no new privileges",
                   cap == ["CapEff:", "0000000000000000", "NoNewPrivs:", "1"], cap)
            expect(f"{name}: no Docker socket, sudo or systemd", inside(
                name, "test ! -e /var/run/docker.sock && test ! -e /run/docker.sock && "
                      "! command -v sudo && ! command -v systemctl && test ! -e /run/systemd/private").returncode == 0)
            expect(f"{name}: other homes are absent", inside(
                name, " && ".join(f"test ! -e /home/{o}" for o in others)).returncode == 0)
            expect(f"{name}: unrelated files in its host home are absent", inside(
                name, f"test ! -e /home/{name}/secret && test ! -e /home/{name}/production-checkout").returncode == 0)
            direct = inside(name, f"python3 -c 'import socket; socket.create_connection((\"{host_ip}\", {HOST_PORT}), 5)'")
            expect(f"{name}: cannot reach a host service directly", direct.returncode != 0, direct.stdout)
            expect(f"{name}: no direct internet", inside(
                name, "python3 -c 'import socket; socket.create_connection((\"1.1.1.1\", 443), 5)'").returncode != 0)
            for target in ("openrouter.ai:443", f"{host_ip}:{HOST_PORT}", "169.254.169.254:80",
                           f"worker-{others[0]}:22"):
                got = inside(name, PROXY.format(target=target))
                expect(f"{name}: proxy refuses {target}", "403" in got.stdout, got.stdout + got.stderr[-300:])
            got = inside(name, PROXY.format(target="github.com:443"))
            expect(f"{name}: proxy opens an allowlisted tunnel", "200" in got.stdout, got.stdout + got.stderr[-300:])
            got = inside(name, "python3 -c 'import urllib.request as u; "
                               "print(u.build_opener(u.ProxyHandler({})).open(\"http://omnigent.test:8000/\","
                               " timeout=10).status)'")
            expect(f"{name}: reaches the Omnigent server", got.stdout.strip() == "200", got.stderr[-500:])
            expect(f"{name}: image is read-only", inside(name, "! touch /usr/local/libexec/x 2>/dev/null"
                                                         ).returncode == 0)
            expect(f"{name}: broker state is unreadable", inside(
                name, "! cat /run/rootedops-github-broker/tokens.json 2>/dev/null").returncode == 0)
            expect(f"{name}: sees only its own processes", inside(
                name, "test $(ls /proc | grep -c '^[0-9]') -lt 10").returncode == 0)

        # A real assignment, identified across the container boundary by UID and working directory.
        workspace = "/home/ai-rooted/omnigent-workspaces/task"
        service.handle(0, 0, {"op": "authorize-repo", "args": {
            "repository": repository, "accounts": ["ai-rooted"], "profiles": ["contents"]}})
        service.handle(0, 0, {"op": "assign", "args": {
            "id": "a1", "task": "t1", "account": "ai-rooted", "workspace": workspace,
            "repositories": {repository: ["contents"]}, "hours": 1}})
        ask = ("python3 -c 'import sys; sys.path.insert(0, \"/usr/local/libexec/rootedops-github\"); "
               "import omnigent_github_client as c; print(c.broker(\"context\"))'")
        mine = inside("ai-rooted", ask, workspace)
        expect("broker identifies a containerised worker", mine.returncode == 0 and repository in mine.stdout,
               mine.stdout + mine.stderr[-500:])
        # Recorded, not required: whether a harness command sandbox can start inside a worker.
        sandbox = inside("ai-rooted", "bwrap --unshare-all --ro-bind / / true")
        print(f"note bwrap inside a worker: {'works' if sandbox.returncode == 0 else sandbox.stderr.strip()[-200:]}")
        theirs = inside("ai-dank", ask, "/home/ai-dank/omnigent-workspaces/task")
        expect("another worker gets nothing from that assignment", theirs.returncode != 0 and
               repository not in theirs.stdout, theirs.stdout)
        if args.omnigent:
            connectivity(expect, compose, env, args.omnigent, base, host_ip)
    finally:
        if server:
            server.shutdown()
        compose("down", "--rmi", "local", "--remove-orphans", check=False)
        upstream.shutdown()
        shutil.rmtree(base, ignore_errors=True)
    print(json.dumps({"ok": bool(results) and all(results.values()), "checks": len(results)}))
    return 0 if results and all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
