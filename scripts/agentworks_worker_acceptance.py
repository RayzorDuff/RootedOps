#!/usr/bin/env python3
"""Negative isolation checks for the containerised workers (#335), for a disposable Docker host only.

It builds the three worker images, gives them synthetic homes, starts a real credential broker with a fake
GitHub, and tries to do what a worker must not be able to do. It uses no real credential and no network
service beyond the image build. Run as root (the broker runs as root in production):

    sudo python3 scripts/agentworks_worker_acceptance.py --disposable-host
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import omnigent_github_broker as broker  # noqa: E402

COMPOSE = ROOT / "docker/agentworks-workers/docker-compose.yml"
# Synthetic accounts; the UIDs only need to be distinct and unprivileged.
WORKERS = {"ai-rooted": 4101, "ai-dank": 4102, "ai-edanks": 4103}


def fake_github():
    """The same fake GitHub App API the broker's own tests use."""
    spec = importlib.util.spec_from_file_location("broker_fixtures", ROOT / "tests/test_omnigent_github_broker.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.FakeGitHub(), module.ONE


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--disposable-host", action="store_true", required=True,
                        help="confirm this Docker host runs nothing that matters")
    parser.parse_args(argv)
    if os.geteuid() != 0:
        print("run as root on a disposable host", file=sys.stderr)
        return 2
    base = Path(tempfile.mkdtemp(prefix="agentworks-acceptance-"))
    base.chmod(0o755)
    env = dict(os.environ, OMNIGENT_SERVER_URL="http://invalid.invalid", BROKER_RUN_DIR=str(base / "run"))
    for name, uid in WORKERS.items():
        key = name.upper().replace("-", "_")
        home = base / "homes" / name
        (home / "workspace").mkdir(parents=True)
        (home / "secret").write_text(f"{name} private\n")
        for path in (home, home / "workspace", home / "secret"):
            os.chown(path, uid, uid)
        home.chmod(0o700)
        env.update({f"{key}_UID": str(uid), f"{key}_GID": str(uid), f"{key}_HOME": str(home)})

    def compose(*args, check=True):
        return subprocess.run(["docker", "compose", "-p", "agentworks-acceptance", "-f", str(COMPOSE), *args],
                              env=env, capture_output=True, text=True, check=check)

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
            who = inside(name, "id -u; id -un; test -w /home/$(id -un)/workspace && echo writable")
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
            expect(f"{name}: image is read-only", inside(name, "! touch /usr/local/libexec/x 2>/dev/null"
                                                         ).returncode == 0)
            expect(f"{name}: broker state is unreadable", inside(
                name, "! cat /run/rootedops-github-broker/tokens.json 2>/dev/null").returncode == 0)
            expect(f"{name}: sees only its own processes", inside(
                name, "test $(ls /proc | grep -c '^[0-9]') -lt 10").returncode == 0)

        # A real assignment, identified across the container boundary by UID and working directory.
        workspace = "/home/ai-rooted/workspace"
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
        theirs = inside("ai-dank", ask, "/home/ai-dank/workspace")
        expect("another worker gets nothing from that assignment", theirs.returncode != 0 and
               repository not in theirs.stdout, theirs.stdout)
    finally:
        if server:
            server.shutdown()
        compose("down", "--rmi", "local", "--remove-orphans", check=False)
        shutil.rmtree(base, ignore_errors=True)
    print(json.dumps({"ok": bool(results) and all(results.values()), "checks": len(results)}))
    return 0 if results and all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
